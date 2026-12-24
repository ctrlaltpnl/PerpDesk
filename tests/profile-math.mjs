// Checks the profile page's math (wpRead in index.html).   node tests/profile-math.mjs
// Expected values are worked out by hand from Hyperliquid's own numbers, never copied from wpRead's output.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const html = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "index.html"), "utf8");
const from = html.indexOf("const wpNum ="), to = html.indexOf("function wpCurve(");
if (from < 0 || to < 0) throw new Error("wpRead moved: update tests/profile-math.mjs");
const wpRead = new Function(html.slice(from, to) + "\nreturn wpRead;")();

const pos = (coin, szi, value, margin, more = {}) => ({ position: { coin, szi: String(szi), positionValue: String(value), entryPx: "1", unrealizedPnl: "0",
  returnOnEquity: "0", liquidationPx: null, marginUsed: String(margin), leverage: { type: more.iso ? "isolated" : "cross", value: 5 }, cumFunding: { sinceOpen: "0" }, ...more } });
const dex = (equity, used, maint, positions = [], cross = equity) => ({ marginSummary: { accountValue: String(equity), totalMarginUsed: String(used) },
  crossMarginSummary: { accountValue: String(cross) }, crossMaintenanceMarginUsed: String(maint), assetPositions: positions });
const wallet = o => ({ mode: "disabled", dexs: {}, settles: {}, prices: { 0: 1, 150: 50 }, errors: [], spot: { balances: [] },
  staking: { delegated: "0", undelegated: "0", totalPendingWithdrawal: "0" }, vaults: [], lending: { tokenToState: [] }, ...o });
const usdc = (total, hold = 0) => ({ coin: "USDC", token: 0, total: String(total), hold: String(hold) });

let bad = 0, n = 0;
function eq(name, got, want, within = 0.0005) {
  n++;
  const ok = typeof want === "number" && typeof got === "number" ? Math.abs(got - want) <= within * Math.max(1, Math.abs(want)) : JSON.stringify(got) === JSON.stringify(want);
  if (!ok) { bad++; console.log(`FAIL ${name}: got ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`); }
}

// 1. standard account on two markets (0xecb63c, figures from the group chat): 79.65M / 43.5M = 1.831x; main is tightest: 9.08 / 28.9 and 2.85 / 28.9
let r = wpRead(wallet({ dexs: { "": dex(28.9e6, 9.08e6, 2.85e6, [pos("BTC", 1, 50e6, 6e6), pos("ETH", -1, 21.6e6, 3.08e6)]), xyz: dex(14.6e6, 3.43e6, 115e3, [pos("xyz:GOLD", 1, 8.05e6, 3.43e6)]) } }));
eq("two markets: leverage", r.leverage, 1.8310);
eq("two markets: margin", [r.usage.toFixed(4), r.usageOf], ["0.3142", "main"]);
eq("two markets: risk", [r.risk.toFixed(4), r.riskOf], ["0.0986", "main"]);
eq("two markets: net", r.net, (58.05 - 21.6) / 79.65);

// 2. unified account, one isolated position (0x34568c): 397721 / 100901, 39871 / 100901; no cross positions, so no pooled liquidation risk
r = wpRead(wallet({ mode: "unifiedAccount", spot: { balances: [usdc(100901.18, 39871.4)] }, dexs: { "": dex(0, 0, 0), xyz: dex(39871.4, 39871.4, 0, [pos("xyz:A", 1, 397721.03, 39871.4, { iso: true })], 0) } }));
eq("unified: leverage is on the whole balance, not 9.98x", r.leverage, 3.9417);
eq("unified: margin", r.usage, 0.3952);
eq("unified: risk", r.risk, 0);
eq("unified: perps margin isn't counted twice", r.total, 100901.18);
eq("unified: spot row", r.spot, 61029.78);

// 3. unified on two markets (0x914378): maintenance 14999.96 + 2839.68 = 17839.64 over 148270.39 (Hyperliquid's own "available" is 130430)
r = wpRead(wallet({ mode: "unifiedAccount", spot: { balances: [usdc(148270.39)] }, dexs: { "": dex(33464.85, 33166.88, 14999.96, [pos("BTC", 1, 318104.51, 33166.88)]), xyz: dex(6153.72, 5679.36, 2839.68, [pos("xyz:B", 1, 56793.6, 5679.36)]) } }));
eq("unified x2: risk", r.risk, 0.12032);
eq("unified x2: leverage", r.leverage, 2.5285);

// 4. unified with a market that settles in another token: each token is its own pool, and the tighter one is shown (300 / 1000 beats 100 / 10000)
r = wpRead(wallet({ mode: "unifiedAccount", settles: { "": 0, flx: 360 }, prices: { 0: 1, 150: 50, 360: 1 }, spot: { balances: [usdc(10000), { coin: "USDH", token: 360, total: "1000", hold: "0" }] },
  dexs: { "": dex(500, 500, 100, [pos("BTC", 1, 5000, 500)]), flx: dex(600, 600, 300, [pos("flx:C", 1, 6000, 600)]) } }));
eq("two settling tokens: risk", r.risk, 0.3);
eq("two settling tokens: leverage", r.leverage, 1);

// 5. portfolio margin: HYPE counts (100k USDC + 1000 HYPE at $50 = 150k), a memecoin doesn't; the ratio is Hyperliquid's own
r = wpRead(wallet({ mode: "portfolioMargin", prices: { 0: 1, 150: 50, 999: 1 }, dexs: { "": dex(30000, 30000, 9000, [pos("ETH", -1, 300000, 30000)]) },
  spot: { portfolioMarginRatio: "0.42", tokenToAvailableAfterMaintenance: [[0, "1"], [150, "1"]], balances: [usdc(100000), { coin: "HYPE", token: 150, total: "1000", hold: "0" }, { coin: "MEME", token: 999, total: "70000", hold: "0" }] } }));
eq("portfolio margin: leverage", r.leverage, 2);
eq("portfolio margin: risk", r.risk, 0.42);
eq("portfolio margin: worth", r.total, 220000);
eq("portfolio margin: all short", r.net, -1);

// 6. no liquidation price is "unknown", never "safe" and never zero
r = wpRead(wallet({ dexs: { "": dex(1000, 100, 50, [pos("BTC", 1, 500, 50), pos("ETH", 1, 500, 50, { liquidationPx: "400" })]) } }));
eq("null liq skipped", r.nearest, { coin: "ETH", dist: 0.2 });
r = wpRead(wallet({ dexs: { "": dex(1000, 100, 50, [pos("BTC", 1, 500, 50)]) } }));
eq("all liq null", r.nearest, null);

// 7. empty wallet
r = wpRead(wallet({ dexs: { "": dex(0, 0, 0) } }));
eq("empty", [r.leverage, r.usage, r.risk, r.net, r.total, r.positions.length], [null, null, null, null, 0, 0]);

// 8. positions but no equity left on one market: named, not dropped
r = wpRead(wallet({ dexs: { "": dex(1000, 100, 50, [pos("BTC", 1, 500, 100)]), xyz: dex(0, 0, 0, [pos("xyz:A", 1, 900, 0)]) } }));
eq("no equity: named", r.broke, ["xyz"]);
eq("no equity: still counts as exposure", r.leverage, 1.4);

// 9. a market didn't answer: named, and no total is claimed
r = wpRead(wallet({ dexs: { "": dex(1000, 100, 50, [pos("BTC", 1, 500, 100)]), xyz: null } }));
eq("partial: named", r.missing, ["xyz"]);
eq("partial: no total", [r.total, r.perps], [null, null]);
eq("builder list missing: named", wpRead(wallet({ dexs: { "": dex(1, 0, 0) }, errors: ["dexs"] })).missing, ["builder markets"]);

// 10. account type or balances didn't load: no guess at leverage
r = wpRead(wallet({ mode: null, dexs: { "": dex(1000, 100, 50, [pos("BTC", 1, 500, 100)]) } }));
eq("type unknown", [r.leverage, r.usage, r.total], [null, null, null]);
r = wpRead(wallet({ mode: "unifiedAccount", spot: null, dexs: { "": dex(1000, 1000, 50, [pos("BTC", 1, 5000, 1000)]) } }));
eq("unified, no balances", [r.leverage, r.usage, r.total], [null, null, null]);

// 11. staking and vaults count towards what it's worth: 1000 + (3 + 1) x $50 + 25
r = wpRead(wallet({ dexs: { "": dex(1000, 0, 0) }, staking: { delegated: "3", undelegated: "1", totalPendingWithdrawal: "0" }, vaults: [{ equity: "25" }] }));
eq("staking and vaults", r.total, 1225);

// 12. lending: added on a unified account (0x6cd68e: 1266329 lent), already inside the spot balance on portfolio margin
const loans = { tokenToState: [[0, { supply: { value: "1266329" }, borrow: { value: "0" } }], [150, { supply: { value: "0" }, borrow: { value: "2" } }]] };
r = wpRead(wallet({ mode: "unifiedAccount", lending: loans, spot: { balances: [usdc(1000)] }, dexs: { "": dex(0, 0, 0) } }));
eq("unified: lent minus borrowed", [r.lent, r.total], [1266229, 1267229]);
r = wpRead(wallet({ mode: "portfolioMargin", lending: loans, spot: { balances: [usdc(1000)] }, dexs: { "": dex(0, 0, 0) } }));
eq("portfolio margin: loans aren't counted twice", [r.lent, r.total], [0, 1000]);
r = wpRead(wallet({ mode: "unifiedAccount", lending: null, spot: { balances: [usdc(1000)] }, dexs: { "": dex(0, 0, 0) } }));
eq("lending didn't load: no total claimed", r.total, null);

console.log(`${n - bad}/${n} passed`);
process.exit(bad ? 1 : 0);
