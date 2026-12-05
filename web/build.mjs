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

let index = readFileSync(join(root, "index.html"), "utf8");
index = swap(index, [
  ['<script src="/themes.js"></script>', ENGINE],
  ['title="Windows notifications on/off"', 'title="Browser notifications on/off"'],
  ["Windows notifications (pop-up with sound, even when this page is closed)", "Browser notifications (a pop-up when this tab is in the background)"],
  ['off. Add your bot token and chat ID to perp-pings/config.json to turn them on.', 'only in the desktop app.'],
  ['"Other devices: Tailscale not detected on this PC."',
   '"Web version: your wallets and settings are saved in this browser only. To use them on another device, Export here and Import there."'],
  ["While Perp Desk is open it plays your sound and the Windows pop-up stays quiet.", "Sounds play while this tab is open."],
  ['new Audio("/sounds/" + encodeURIComponent(id.slice(5)))', "new Audio(window.PD_SOUND(id.slice(5)))"],
], "index.html");
writeFileSync(join(out, "index.html"), index);

let chart = readFileSync(join(root, "chart.html"), "utf8");
chart = swap(chart, [['<script src="/themes.js"></script>', ENGINE]], "chart.html");
writeFileSync(join(out, "chart.html"), chart);

cpSync(join(web, "engine.js"), join(out, "engine.js"));
cpSync(join(root, "assets", "themes.js"), join(out, "themes.js"));
cpSync(join(root, "assets", "coin-groups.json"), join(out, "coin-groups.json"));
cpSync(join(root, "assets", "perp-desk-icon-preview.png"), join(out, "icon.png"));
cpSync(join(root, "assets", "perp-desk.ico"), join(out, "favicon.ico"));
console.log("web version built in web/dist");
