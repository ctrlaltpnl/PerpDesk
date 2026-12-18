// Builds the web version of Perp Desk (for Vercel) into web/dist from the same page the desktop app uses.
//   node web/build.mjs
// The page is copied as is, with engine.js added (it answers the page's /api/... requests in the browser)
// and a few lines of desktop-only wording changed. Nothing to install.
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const web = dirname(fileURLToPath(import.meta.url));
const root = join(web, "..");
const out = join(web, "dist");
rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });

function swap(html, pairs, file) {
  for (const [from, to] of pairs) {
    if (!html.includes(from)) throw new Error(`${file}: couldn't find ${JSON.stringify(from.slice(0, 60))}. The page changed; update web/build.mjs.`);
    html = html.split(from).join(to);
  }
  return html;
}

const ENGINE = '<script src="/themes.js"></script>\n<script src="/engine.js"></script>';

// Accounts: on when there's a Supabase project, from web/supabase.json or the build's environment variables
// (Vercel's Supabase integration sets these). Only the public key goes into the page. A secret (service role) key
// is refused, so it can never end up on the site.
const env = process.env;
let sbFile = {};
try { sbFile = JSON.parse(readFileSync(join(web, "supabase.json"), "utf8")); } catch {}
const SB_URL = env.NEXT_PUBLIC_SUPABASE_URL || env.SUPABASE_URL || sbFile.url || "";
const SB_KEY = env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY || env.SUPABASE_PUBLISHABLE_KEY || env.NEXT_PUBLIC_SUPABASE_ANON_KEY || env.SUPABASE_ANON_KEY || sbFile.key || "";
function isSecret(key) {
  if (/^sb_secret_/.test(key)) return true;
  try { return JSON.parse(Buffer.from(key.split(".")[1], "base64url").toString()).role === "service_role"; } catch { return false; }
}
if (SB_KEY && isSecret(SB_KEY)) throw new Error("The Supabase key given to the build is a secret (service role) key. Use the anon / publishable key.");
const ACCOUNTS = !!(SB_URL && SB_KEY);
// The admin password that unlocks guest mode, as a salted hash (web/set-guest-password.mjs writes it). None: guest mode is open.
function guestLock() {
  const g = sbFile.guest;
  return g && /^[0-9a-f]{64}$/.test(g.hash) && /^[0-9a-f]{32}$/.test(g.salt) && g.iter >= 100000 ? { hash: g.hash, salt: g.salt, iter: g.iter } : null;
}

let index = readFileSync(join(root, "index.html"), "utf8");
index = swap(index, [
  ['<script src="/themes.js"></script>', ENGINE + (ACCOUNTS ? '\n<script src="/config.js"></script>\n<script src="/account.js"></script>' : "")],
  ['title="Windows notifications on/off"', 'title="Browser notifications on/off"'],
  ["Windows notifications (pop-up with sound, even when this page is closed)", "Browser notifications (a pop-up when this tab is in the background)"],
  ['off. Add your bot token and chat ID to perp-pings/config.json to turn them on.', 'only in the desktop app.'],
  ['"Other devices: Tailscale not detected on this PC."',
   '"' + (ACCOUNTS ? "Web version: signed in, your wallets and settings are saved to your account. As a guest they stay in this browser." : "Web version: your wallets and settings are saved in this browser only. To use them on another device, Export here and Import there.") + '"'],
  ["While Perp Desk is open it plays your sound and the Windows pop-up stays quiet.", "Sounds play while this tab is open."],
  // Import takes a backup file too (names, pictures, favorites, colors); Export saves one.
  ['placeholder="0xabc… Whale one"></textarea>',
   'placeholder="0xabc… Whale one"></textarea>\n  <p class="hint">Or <button type="button" class="btn small" id="mFileBtn">Open a backup file</button> to bring names, pictures, favorites and name colors.</p><input type="file" id="mFile" accept=".json,.txt" hidden>'],
  ['  $("#mImp").onclick = async () => {',
   '  $("#mFileBtn").onclick = () => $("#mFile").click();\n  $("#mFile").onchange = async e => { const f = e.target.files[0]; if (!f) return; try { const r = await api("/api/import", {text: await f.text()}); closeModal(); toast("Imported", r.added + " wallets"); refresh(); } catch (err) { toast("Import failed", err.message); } };\n  $("#mImp").onclick = async () => {'],
  ['a.download = "perp-desk-wallets.txt"', 'a.download = "perp-desk-backup.json"'],
  ['new Audio("/sounds/" + encodeURIComponent(id.slice(5)))', "new Audio(window.PD_SOUND(id.slice(5)))"],
], "index.html");
writeFileSync(join(out, "index.html"), index);

let chart = readFileSync(join(root, "chart.html"), "utf8");
chart = swap(chart, [['<script src="/themes.js"></script>', ENGINE]], "chart.html");
writeFileSync(join(out, "chart.html"), chart);

cpSync(join(web, "engine.js"), join(out, "engine.js"));
if (ACCOUNTS) {
  cpSync(join(web, "account.js"), join(out, "account.js"));
  writeFileSync(join(out, "config.js"), `window.PD_SUPABASE = ${JSON.stringify({ url: SB_URL, key: SB_KEY, guest: guestLock() })};\n`);
}
cpSync(join(root, "assets", "themes.js"), join(out, "themes.js"));
cpSync(join(root, "assets", "coin-groups.json"), join(out, "coin-groups.json"));
cpSync(join(root, "assets", "perp-desk-icon-preview.png"), join(out, "icon.png"));
cpSync(join(root, "assets", "perp-desk.ico"), join(out, "favicon.ico"));
mkdirSync(join(out, "apps"), { recursive: true });
for (const a of ["pump", "fomo"]) cpSync(join(root, "assets", `app-${a}.png`), join(out, "apps", `${a}.png`));
console.log(`web version built in web/dist (accounts ${ACCOUNTS ? "on" : "off: no Supabase project connected"})`);
