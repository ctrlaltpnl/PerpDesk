# Perp Desk <img width="139" height="47" alt="image" src="https://github.com/user-attachments/assets/8d35f75b-3b65-4cc2-a87d-fac3c8479fc5" />


A local Hyperliquid perps tracker for Windows: watch any wallets, get pinged when they open, close, add to, cut or
flip positions, and dig into how they trade. It runs on your own PC, uses only Hyperliquid's public API and needs no
account or API key.
<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/5e494b07-024f-451e-8214-0ece06caeaf5" />

## What's in it

- **Wallets:** account value, open PnL, long/short totals, biggest and latest opened position for every wallet you
  watch. Rename wallets, give them a profile picture (upload one or pick from a Pinterest board) and a name color or
  an animated rainbow name.
- **Live Trades:** every open / close / add / cut / flip as it happens, with Windows notifications, an in-page alert
  and optional Telegram pings. **Tail ?** works out the same trade with your own margin (size, liquidation, PnL now,
  fees, what-if moves) and links to the coin on Jupiter Perps, Axiom and Ourbit. Nothing is ever traded for you.
- **Monitor:** every open position grouped by coin, with coin logos, Longs / Shorts / Both, and sorting by size or
  latest opened, plus **★ Favorites only** and an **Opened** window (last hour to last 90 days).
- **Leaderboard:** search Hyperliquid's leaderboard by account size, starting money, PnL and **trading style**
  (scalper, day, swing or position trader, worked out from each trader's real trades).
- **Heatmap:** what time of day and week your traders usually trade, in your local time.
- **Order Flow:** pick coins and watch live buys vs sells, delta and CVD, big trades, order book balance and a trade
  tape that names your tracked wallets, straight from Hyperliquid's trade feed.
- **Profiles:** a page for any wallet (`#/wallet/0x…`): account value, leverage, margin and liquidation risk, PnL chart and calendar,
  positions, balances, orders, fills, transfers. Open one from the Leaderboard, a hover card, or by pasting an address into the search box.
  On the website anyone with the link can see it, no account needed.
- **Matrix:** the perps positioning matrix: price, open interest, CVD and funding read together to spot healthy trends,
  squeezes, absorption, crowded longs, aggressive shorts and capitulation, plus a liquidation map and whale long/short lean.
- **See trade:** a candle chart of the coin centered on when a trade was made, with the wallet's fills marked.
- **Profile card:** hover any picture for PnL today, a 30-day PnL graph, open positions and trading hours.
- **Themes:** 11 color themes (Crimson Terminal, Tokyo Night, Dracula, Nord, Gruvbox, Paper Light and more) with a
  hard-edged, retro look.
- **Desktop app:** its own window with a custom title bar, tray icon, starts with Windows if you want, and remembers
  its size. Other devices on your [Tailscale](https://tailscale.com) network can open the same page.
<img width="1232" height="1032" alt="image" src="https://github.com/user-attachments/assets/61ec3231-0e05-493d-90e4-590427cc5f80" />

## Install (Windows 10/11)

Download **PerpDesk-Setup.exe** from [Releases](https://github.com/ctrlaltpnl/PerpDesk/releases/latest) and run it. It installs
for your Windows user only (no admin needed), brings its own Python, and adds Start menu and desktop shortcuts. Your wallets
and settings are kept in `%LOCALAPPDATA%\PerpDesk`, so updating or uninstalling never deletes them. The setup program isn't
code-signed, so the first time Windows may say "Windows protected your PC": click **More info**, then **Run anyway**.

To build the setup program yourself: install [Inno Setup](https://jrsoftware.org/isdl.php), then

```powershell
powershell -ExecutionPolicy Bypass -File build-installer.ps1 -Version 1.0.0
```

## Trade tab

Place your own Hyperliquid orders from Perp Desk: market or limit, long or short, leverage and cross or isolated
margin, take profit and stop loss, reduce only, plus your positions (with Close), open orders (with Cancel) and
fills. Every order asks you to confirm it first.

Perp Desk trades through an **API wallet**: make one at [app.hyperliquid.xyz/API](https://app.hyperliquid.xyz/API),
authorize it, then paste your account address and the API wallet's private key into the Trade tab. An API wallet
can place and cancel orders but can't withdraw. Its key is saved in `trade.json` next to `wallets.txt`. On Windows
it's encrypted for your Windows user (DPAPI); on a Mac only you can read the file. The key never goes to the page,
and Perp Desk only uses it to sign orders it sends to Hyperliquid. Orders are signed on your computer with Python's
standard library, and the signatures match Hyperliquid's official SDK. Trading doesn't work on the website.

**Testnet:** the **MAINNET / TESTNET** switch in the Trade tab sends orders to Hyperliquid's practice exchange
instead ([app.hyperliquid-testnet.xyz](https://app.hyperliquid-testnet.xyz)), with test USDC from its faucet. Testnet
needs its own API wallet, made on the testnet site; it's kept in `trade-testnet.json`, apart from your mainnet one.
Orders are signed with Hyperliquid's testnet marker, so they can't count on mainnet. While it's on, the Trade tab shows
a striped TESTNET banner and every order button says [TESTNET]. The chart still shows mainnet prices; prices on the
ticket are testnet's. Only the computer Perp Desk runs on can switch.

**Trading from your other devices** (phone, laptop) through Tailscale is off until you turn it on in the Trade tab on
the PC (🔑 API wallet, then *Trading from other devices*). The key never leaves the PC: other devices send the order and
the PC signs it. Safeguards:

- Only devices signed in to the **same Tailscale account** as the PC can trade. Tagged devices and Funnel visitors
  carry no Tailscale login, so they never can.
- An optional **limit per order** from other devices (size × price). Closing and reduce-only orders are always allowed.
- Every trade action from another device is **logged** on the PC (`data/trade-log.jsonl`, shown under the API wallet),
  shows a Windows notification there, and goes to Telegram if you've set it up. Refused attempts are logged too.
- **Any device can turn it off; only the PC can turn it back on** or change the limit.
- Every trade request, local or remote, must come from Perp Desk's own page (a custom header plus Host and Origin
  checks), so another website open in your browser can't send orders to Perp Desk.

## Updates

**Settings → Updates → Check for updates** (or the green **⬆ Update** button that appears in the header) brings an
installed copy up to date with the `main` branch here. It downloads only the files that changed and backs up the
old ones in `data/update-backup/`. Then Perp Desk restarts by itself. Your wallets, settings and data are never
touched, and neither is your `assets/coin-groups.json`. If the desktop window's code changed, Windows rebuilds
`Perp Desk.exe` too, and the new window opens the next time you start Perp Desk. Perp Desk checks every 6 hours.
A copy that runs from a git checkout says to use `git pull` instead.

If this repository is private, GitHub only answers with a token. Make a fine-grained token with read-only
**Contents** access to this one repository and paste it under **Settings → Updates**. It's kept in your
`config.json` and only sent to GitHub. Everyone you share Perp Desk with needs a token of their own, or a public copy.

## Mac

Copy the project to the Mac and run `bash mac/install.sh` (it needs Python 3.9+). The installer puts Perp Desk in
`~/PerpDesk`, keeps the tracker running in the background and at login, and adds **Perp Desk** to `~/Applications`.
Notifications are Windows-only. To uninstall, run `bash ~/PerpDesk/uninstall.sh`.

## Run it from the code

Needs Windows 10/11 (or a Mac, without notifications) and Python 3.10+ (nothing to `pip install`).

```powershell
python -X utf8 server.py
```

Then open http://localhost:8787. Or build the desktop app (downloads Microsoft's WebView2 SDK the first time):

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

and run `Perp Desk.exe`, which starts the tracker for you.

## Settings and your data

- Your wallet list (`wallets.txt`, one `address name` per line) and settings (`config.json`) are kept **outside**
  this folder, in `../perp-pings/`, so they never end up in git. Set `PERP_DESK_CONFIG_DIR` to keep them elsewhere.
- `config.json` options: `poll_seconds`, `min_position_usd`, `min_change_pct`, `toast`, `telegram_bot_token`,
  `telegram_chat_id`, and `pinterest_board` (`"username/board-name"`, for the profile picture catalog).
- Everything the app saves while running (trade history, pictures, caches) goes in `data/`, which git ignores.
- Never commit your Telegram bot token.

## Sharing to your phone

With Tailscale on the PC, `tailscale serve --bg --https=8787 http://127.0.0.1:8787` makes the page reachable from
your other Tailscale devices only (not the public internet). Remote devices can't shut the tracker down.
