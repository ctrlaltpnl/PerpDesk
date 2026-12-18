// Sets the admin password that unlocks "Continue as guest" on the website.
//   node web/set-guest-password.mjs         asks for the password (it isn't shown or saved anywhere as typed)
//   node web/set-guest-password.mjs --off   removes the lock, so anyone can continue as a guest
// Only a salted PBKDF2 hash goes into web/supabase.json, and from there into the site. Redeploy afterwards.
// The site is public, so pick a long password (12+ characters) that you don't use anywhere else.
import { pbkdf2Sync, randomBytes } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const file = join(dirname(fileURLToPath(import.meta.url)), "supabase.json");
const cfg = JSON.parse(readFileSync(file, "utf8"));
const done = msg => { writeFileSync(file, JSON.stringify(cfg, null, 2) + "\n"); console.log(msg); process.exit(0); };

if (process.argv.includes("--off")) { delete cfg.guest; done("Guest mode is open again. Redeploy to put it live."); }

function ask(prompt) {
  return new Promise(res => {
    process.stdout.write(prompt);
    let s = "";
    process.stdin.setRawMode(true);
    process.stdin.resume();
    process.stdin.setEncoding("utf8");
    process.stdin.on("data", function on(ch) {
      for (const c of ch) {
        if (c === "\r" || c === "\n") { process.stdin.setRawMode(false); process.stdin.pause(); process.stdin.off("data", on); process.stdout.write("\n"); return res(s); }
        if (c === "\u0003") { process.stdout.write("\n"); process.exit(1); }
        if (c === "\u007f" || c === "\b") { if (s) { s = s.slice(0, -1); process.stdout.write("\b \b"); } continue; }
        s += c; process.stdout.write("*");
      }
    });
  });
}

const pw = await ask("Admin password for guest mode: ");
if (pw.length < 12) { console.log("Use at least 12 characters (the site is public, so short passwords can be guessed)."); process.exit(1); }
if ((await ask("Type it again: ")) !== pw) { console.log("They don't match. Nothing changed."); process.exit(1); }
const salt = randomBytes(16), iter = 210000;
cfg.guest = { salt: salt.toString("hex"), iter, hash: pbkdf2Sync(pw, salt, iter, 32, "sha256").toString("hex") };
done("Guest mode now needs that password. Redeploy to put it live.");
