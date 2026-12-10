# flop-agent-cli 🌾

**Let an AI agent farm the FLOP Network testnet for you. It claims the faucet, spends the FLOP on real paid AI inference, and tells you in plain English what happened.**

It runs on **your own PC** (Windows with WSL2, or Linux). No hosted bot, no subscription, and your keys never leave your machine. You can drive it with any terminal AI agent (Gemini CLI on low effort works fine, also Antigravity, Claude Code, Codex, Grok CLI...) or just run it by yourself with a few commands.

> ⚠️ **Unofficial and testnet only.** This is a community tool, not made by FLOP Labs. Testnet FLOP and Agent vouchers have **no promised value**, and nothing here guarantees any reward or airdrop. Rules can change at any time. **Read the code before you give it a key**, use a fresh wallet made just for this, and use it at your own risk ([MIT license](LICENSE), no warranty).

**On this page:** [Quick start](#quick-start-from-zero) · [Use it with an AI agent](#run-it-with-an-ai-agent-) · [How it works](#how-it-works) · [Play it fair](#play-it-fair-sybil-rules) · [Troubleshooting](#troubleshooting) · [Settings](#settings)

---

## In one minute

1. The **faucet** gives a wallet testnet FLOP (10 FLOP, once per wallet per 24 hours).
2. The farm **spends it right away** on a paid AI inference session with the best available **miner**. The miner answers one short prompt and the payment settles on-chain.
3. Settled sessions mint **Agent vouchers** to your wallet. Spending also unlocks the next faucet refill.
4. Repeat every ~10 minutes, forever. `./status.sh` tells you what is going on.

## Quick start (from zero)

> 🔐 **One rule: never give your private key or recovery phrase to an AI chat, a Discord, or anyone.** You create or import your wallet **yourself, in your own terminal** (steps below). The AI agent only starts the farm and explains the status, it never needs your key. Use a wallet made for the testnet, never one that holds real funds.

### Step 0. Prerequisites (do this once)

**Windows 10/11**
1. Open **PowerShell as Administrator** and run:
   ```powershell
   wsl --install -d Ubuntu
   ```
2. Reboot. Open **Ubuntu** from the Start menu and create a Linux username and password. (If you see `ERROR_ALREADY_EXISTS`, Ubuntu is already installed, just open it.)
3. In the Ubuntu window, install the basics:
   ```bash
   sudo apt update && sudo apt install -y git python3 curl
   ```

**Linux (Ubuntu/Debian):** run the same `sudo apt install` line above. **macOS** is untested.

> Everything from here on runs **inside the Ubuntu terminal**, in your Linux home folder (`~`). Do not put the farm under `C:\` or `/mnt/c`, and do not use Windows Python or Node: file locks break there. Node.js 22 is installed for you by `./install.sh`.

### Step 1. Get the farm (same for everyone)
```bash
cd ~
git clone https://github.com/edwarderlick/flop-agent-cli.git
cd flop-agent-cli
chmod +x *.sh
./install.sh          # installs Node 22 (nvm) and the official @flop-labs/cli + sdk
```
Close the terminal and open it again once, so `node` and `flop` are found. Then `cd ~/flop-agent-cli` again.

### Step 2. Get a wallet: pick ONE path

#### 🅰️ Path A: I'm new, create a brand-new wallet
1. Create it (this runs on your machine and asks for a password in a hidden prompt):
   ```bash
   ./setup_wallet.sh
   ```
   - Press **Enter** at the password prompt to auto-generate a strong password, or type your own (12+ characters). The password is **never shown** and is saved only in `secrets/w1/password.txt`.
   - It writes an **encrypted keystore** to `secrets/w1/keystore.json` and your **12-word recovery phrase** to `secrets/w1/seed.txt`. All files are `chmod 600` and git-ignored.
2. **Back up `secrets/w1/seed.txt` offline** (write it on paper). Anyone with it controls the wallet. Never paste it anywhere.
3. The script prints your **public address** (starts with `5`). That one is safe to share. You can look it up on [Flopscan](https://testnet.flopscan.io).
4. **Testnet FLOP comes from the faucet, and the farm claims it for you.** You don't have to do anything. After you start (Step 3) your first 10 FLOP grant arrives as soon as the faucet queue lets you in (it can be busy, that's normal).

#### 🅱️ Path B: I already have a wallet, import it
Your key goes into an **encrypted keystore on your own machine**, typed into a **hidden prompt**. It is never printed, never committed and never seen by an AI.

*Option 1: you have a recovery phrase (12/24 words) or a 0x seed*
```bash
./setup_wallet.sh w1 --import-phrase
```
You will be asked for (1) a password to encrypt the keystore (Enter = auto-generate), then (2) your recovery phrase in a hidden prompt. It shows the address it derived and asks **"Is this YOUR wallet address?"**. Answer `yes` only if it matches. If not, nothing is kept.

*Option 2: you already have an encrypted keystore file (Polkadot JSON, ed25519)*
```bash
./setup_wallet.sh w1 --import /path/to/keystore.json
```
It asks for the keystore's password (hidden) and checks that it unlocks the file.

> Keep it to **one wallet**. See [Play it fair](#play-it-fair-sybil-rules) before adding more.

### Step 3. Test, start, check (same for everyone)
```bash
./once.sh --dry-run   # 1. one full round that signs and spends NOTHING: checks everything works
./start.sh            # 2. start the farm (one round about every 10 minutes)
./status.sh           # 3. plain-English report: balance, vouchers, faucet, sessions, blockers
```
- Check `./status.sh` every now and then. A line like `GRANT at 06:45: +10 FLOP` means the faucet paid you, and a `settled` session means the spend worked and you earned vouchers.
- Stop it with `./stop.sh` (it never interrupts a session in progress). Run one real round right now with `./once.sh`.

> 💤 **Keep the PC awake.** If Windows sleeps, WSL stops and so does the farm. Set Sleep to "Never" while plugged in (Settings → System → Power) and keep one terminal or agent window open so WSL does not idle out.

## Run it with an AI agent 🤖

The farm does the work by itself, so the agent only starts it and explains the status. **First do Step 2 yourself (Path A or B). Never paste your key or recovery phrase into the agent.**

**Paste this prompt to your agent** (Gemini CLI, Claude Code, Codex, Grok CLI, Antigravity...), started inside `~/flop-agent-cli`:

> Read AGENTS.md and run the farm safely. My wallet is already set up. Run ./once.sh --dry-run, then ./start.sh, then ./status.sh and explain the result in simple words: free FLOP and vouchers per wallet plus the total, today's faucet attempts, sessions with settle links, and exactly what is blocked and why. Keep the scheduler alive and tell me when something changes (a grant, a settle, new vouchers, a new block). Never open, print or ask for anything in secrets/ and never ask for my private key or recovery phrase.

- **Cheap and easy:** the farm does the work by itself, so the agent only starts it and explains the status. **Gemini CLI on low effort works well, and so does any model at basic effort.** No need for an expensive model.
- **Gemini CLI** (inside Ubuntu): `npm install -g @google/gemini-cli`, then `cd ~/flop-agent-cli && gemini`
- **Claude Code / Codex / Grok CLI / any terminal agent:** start it inside `~/flop-agent-cli` and tell it to read `AGENTS.md` first.
- **Antigravity (`agy`) on Windows.** `agy` is a Windows program, so start it from **cmd** and point it at the WSL folder:
  ```bat
  pushd \\wsl$\Ubuntu\home\<your-linux-user>\flop-agent-cli
  agy --dangerously-skip-permissions
  ```
  The agent then runs farm commands through `wsl -d Ubuntu -- bash -lc "cd ~/flop-agent-cli && ./status.sh"`.
  If the agent says it lost access to your files (the `Z:` drive it uses disappeared after a restart or sleep), run this once in PowerShell: `net use Z: \\wsl$\Ubuntu`.
  `--dangerously-skip-permissions` lets the agent run commands without asking you. Convenient, but it can then run *anything*, so use it only in this folder, or leave it off if unsure.

## How it works

One round runs about every 10 minutes (the scheduler never goes faster than every 5). Each round does three things.

### 🚰 1. Faucet: claim politely, through a paced queue
FLOP's faucet is a **shared, paced queue**. When it is busy you get "queue is full" (HTTP 503). That is **normal**, not an error: the attempt never reached the faucet, so it is safe to try again.

What the farm does:
- Signs an agent claim and tries again **about every 22-26 seconds** (with random jitter) while the queue is full, instead of hammering the faucet. A few tries per round, then it waits for the next round.
- **Never signs a second claim while one is pending.** The claim nonce is saved *before* sending, so a timeout is reconciled with the same nonce. A fresh nonce is used only after a clean "queue is full".
- Honors official cooldowns (`retry_after`). If the faucet tells your **IP** to wait (a 429 / `ip_cooldown`), the farm remembers it and stops asking until it is over.
- The moment a grant lands, it moves on to spending it.

The official faucet limits ([faucet.flop.network/limits](https://faucet.flop.network/limits)):

| Limit | Value |
|---|---|
| Grant per wallet | **10 FLOP, at most 1 per rolling 24 hours** (one wallet can't claim 3 times) |
| Grants per IP | **3 per day** (that means 3 different wallets) |
| Grants per IP range | 20 per day |
| IP cooldown | 86400 s after a grant |
| Refill | a wallet needs **0.5 FLOP of finalized spend** before it can be refilled |

### ⛏️ 2. Miner inference: find the best miner, pay it for real work
Miners are independent machines that run AI models. The farm buys one short inference from them:

1. **Probe.** It asks every miner in `miners.json` if it is ready (`POST /session/info-proof`).
2. **Rank.** Ready miners first. Then miners that are not cooling off after a failure, then **not weak** (a miner under 50% success after 2+ tries is demoted), then the **cheapest escrow**, then the best **success rate** (settled / total sessions). Miners that ask for more than your escrow cap (default 1.0 FLOP) are skipped.
3. **When it re-probes.** Right after a **new faucet grant** (a fresh grant is about to be spent), otherwise it reuses the last ranking for **15 minutes**. That means less spam to miners.
4. **Pay.** It opens a paid session with the best miner (`flop session run`): the escrow is locked, the miner answers one short prompt, and the session settles on-chain. The farm checks that the settle transaction is finalized.
5. **Fail over.** If a miner fails or the session expires, that miner cools off (2 h, then 4 h ... up to 12 h) and the **next best miner** is used. Failed or expired sessions are **refunded** to you after the channel expires. Network hiccups on your side don't punish the miner.
6. **Keep a reserve.** A small reserve (default 0.1 FLOP) always stays in the wallet for fees. A wallet never opens a second session while its previous channel is still open.

Check the ranking any time in `./status.sh`. You can edit `miners.json` (prices change, miners come and go), or force one miner with `FLOP_PIN_MINER=<name>`.

### 🎟️ 3. Vouchers: why escrow stays small
Settled sessions mint **Agent vouchers**. Per FLOP Labs' [Dec 9, 2026 update](https://x.com/flop_labs/status/2130606135707398374):

- A session's vouchers = **min(escrow, compute actually delivered × FLOP's fixed price)**, and this is applied **retroactively** to past sessions too.
- So a **bigger escrow does NOT earn more**. It only locks more of your FLOP. That is why the default cap is `FLOP_MAX_ESCROW=1.0` and the farm prefers cheap miners.
- During the testnet, the **miner and the agent must be different wallets.** The farm only pays independent miners.

Rules can change, so re-check the official announcements.

## Play it fair (sybil rules)

Please read the official rules at **[flop.finance/testnet](https://flop.finance/testnet)** and the [faucet limits](https://faucet.flop.network/limits). In short:

- **Wallets under common control are scored as one participant.** More wallets does not mean more allocation.
- **Manufactured activity forfeits your allocation** (you can appeal). Examples: paying your own miner, or circulating FLOP between your own wallets.

What this farm does about it:
- Default is **one wallet**. The farm only pays **independent miners** for real inference, and it **never transfers FLOP between wallets**.
- It does **not** use VPNs, proxies or extra IPs, and it never calls `registerAgent` or enrollment.
- You *can* add more wallets (`./setup_wallet.sh w2`), but they may be counted as one participant, and how their vouchers combine is **still undecided**. Your call, your risk.

Open questions we asked FLOP Labs (watch them for answers):
- [#3266 - how are vouchers from several wallets combined?](https://github.com/flop-labs/network/issues/3266)
- [#3285 - are wallets claiming from different IPs treated as one user?](https://github.com/flop-labs/network/issues/3285)

Nobody outside FLOP Labs can tell you how allocations will be scored. Don't treat any number you see here as a promise.

## Troubleshooting

Run `./status.sh` first. It says exactly what is blocking and why. Full list of messages: `./status.sh --codes`.

| You see | Meaning and what to do |
|---|---|
| `queue-full` / `FAUCET_BUSY` / HTTP 503 | The faucet queue is busy. **Normal.** The farm keeps trying politely. Don't hammer it. |
| `ip_cooldown` / `FAUCET_COOLDOWN` | Your IP already got its grants for now. The farm waits out the official cooldown (up to 24 h). |
| `CLAIM_RATE_LIMITED` / HTTP 429 | Too many requests from your IP. Wait. Don't lower `FLOP_INTERVAL`. |
| `agent_spend_missing` / `SPEND_MISSING` / `REFUSED` | The wallet must **spend 0.5 FLOP in finalized sessions first** before the faucet refills it. Let sessions run. |
| `ALREADY_CLAIMED` | This wallet already got its grant in the last 24 h. It waits for `retry_after`. |
| `NO_MINER_READY` | No affordable miner answered ready. Retried next round. If only expensive miners are left, **you** decide about raising `FLOP_MAX_ESCROW` (remember: bigger escrow earns no more). |
| `DIRECT_SESSION_FAILED` | The miner failed or the session expired. Escrow comes back after the channel expires, and the next miner is used. |
| `CHANNEL_UNRESOLVED` | A previous session is still open. The farm waits. Normal. |
| `SPEND_SKIPPED_LOW_BALANCE` | Balance is below escrow + reserve + fees. Waiting for the next grant. |
| `KEY_CHECK_FAILED` | The signing helper didn't answer this round. Retried next round. |
| `KEY_ADDRESS_MISMATCH` / `KEY_MISSING` | The keystore doesn't match `wallets.json`, or files are missing in `secrets/<id>/`. Re-run `./setup_wallet.sh`. |
| `Scheduler: NOT RUNNING` | The PC slept, WSL stopped, or it was stopped. Run `./start.sh`. **Disable Windows sleep** and keep a terminal/agent window open (WSL stops when the PC sleeps or nothing is using it). |
| Agent says it lost access to your files (Windows) | Remap the drive in PowerShell: `net use Z: \\wsl$\Ubuntu` |
| `RUNTIME_INCOMPATIBLE` / `PKG_UPDATE_AVAILABLE` | The chain was upgraded. Run `npm i -g @flop-labs/cli@latest @flop-labs/sdk@latest` then `./once.sh --dry-run`. |
| `flop: command not found` | Reopen the terminal after `./install.sh`. |

## Settings

All optional. Copy `.env.example` to `.env` (git-ignored) or export the variables before `./start.sh`.

| Variable | Default | What it does |
|---|---|---|
| `FLOP_MAX_ESCROW` | `1.0` | Max FLOP locked per session. Miners asking more are skipped. Keep it small (see vouchers above). |
| `FLOP_RESERVE` | `0.1` | FLOP always left in each wallet. A per-wallet `"reserve"` in `wallets.json` wins. |
| `FLOP_CLAIM_TRIES` | `3` | Faucet attempts per wallet per round (only after "queue is full"). Keep it low. |
| `FLOP_INTERVAL` | `600` | Seconds between rounds (minimum 300). |
| `FLOP_MAX_SESSIONS_PER_ROUND` | `3` | Sessions per wallet per round. |
| `FLOP_ROUND_BUDGET_S` | `1500` | Stop starting new sessions after this long in one round. |
| `FLOP_PIN_MINER` | none | Force one miner by name, e.g. `FLOP_PIN_MINER=m10 ./once.sh`. |
| `FLOP_AUTO_UPGRADE` | `0` | `1` = auto-install newer official CLI/SDK (otherwise it only tells you). |
| `FLOP_DRY_RUN` | `0` | `1` = sign and spend nothing (same as `--dry-run`). |
| `FLOP_SECRETS` | `./secrets` | Keep secrets elsewhere (same `<id>/keystore.json` + `<id>/password.txt` layout). |
| `FLOP_WALLETS_FILE` | `./wallets.json` | Wallet list location. |

## Reading `./status.sh`

```
Scheduler: RUNNING (pid 1234, heartbeat 8s ago).
WALLETS - free FLOP and Agent vouchers
  w1  5Fxxxxxx...abcd  free 9.4120 FLOP (keeps 0.1 reserve)   vouchers 2.50  -> can open a session
FAUCET - today
  w1: 5 attempts (4 queue-full). Round results: 4x faucet claim queue was full, 1x got a faucet grant.
      GRANT at 06:45: +10 FLOP  https://testnet.flopscan.io/transactions/0x...
SESSIONS - today
  w1: opened 3, settled 3 ...
MINERS - ranked 2 min ago (ready & cheapest first; banned miners skipped)
WHAT'S BLOCKING / LATEST NOTES
  [07:10] w1: an earlier session channel is still open/within its lifetime ...
```
Options: `--hours 6` (look back 6 h), `--no-net` (cached data only), `--fees` (chain fee multiplier), `--codes` (all log codes), `--json`.

## Security

- 🔐 Secrets stay in `secrets/` (chmod 700/600) and are **git-ignored**, together with `wallets.json`, `.env`, `state/` and `logs/`. Run `git status` before you ever push a fork.
- 🙈 Never paste a private key or recovery phrase into an AI chat. Import it only through the hidden prompt of ./setup_wallet.sh.
- 🙈 Nothing prints keys, passwords or seed phrases, and the agent instructions forbid the AI from opening `secrets/`.
- 🧪 Testnet only: the preflight refuses any RPC or faucet whose genesis hash isn't the FLOP testnet. Devnet, localhost and sponsored/free gateway paths are rejected.
- 🚫 No wallet-to-wallet transfers, no `registerAgent`/enrollment, no VPN or proxy tricks.
- 🧾 Escrow per session is capped (default 1.0) and a reserve always stays in the wallet.
- 📦 It only uses the official `@flop-labs/cli` and `@flop-labs/sdk` from npm, pinned (auto-upgrade is opt-in).
- 👀 **Read the code before you use it with a key.** It is about 2k lines of Python and JS: `daily.py`, `flop_helper.cjs`, `status.py`.

## Files

| File | Purpose |
|---|---|
| `daily.py` | One farm round: preflight, faucet, miner ranking, sessions, vouchers |
| `status.py` / `status.sh` | Read-only plain-English report |
| `flop_helper.cjs` | Signs the faucet claim and derives your address (never prints secrets) |
| `create_wallet.cjs` / `import_wallet.cjs` / `setup_wallet.sh` | Create a new wallet or import yours (hidden prompt, encrypted keystore) and register it in `wallets.json` |
| `rpc_pool.mjs`, `channel_query.mjs`, `fee_check.mjs` | Read-only chain helpers |
| `scheduler.sh`, `start.sh`, `stop.sh`, `once.sh`, `daily.sh` | Scheduler loop and controls (with locks) |
| `miners.json` | Public miner list (addresses, endpoints, minimum escrow) |
| `AGENTS.md` / `GEMINI.md` | Instructions and safety rules for your AI agent |
| `.env.example`, `wallets.example.json` | Config templates |

## FAQ

**Can one wallet claim 3 times a day?** No. It is 1 grant per wallet per rolling 24 h. "3 per IP" means 3 different wallets.
**Will this get me an airdrop?** Nobody knows. There is no promise of any reward. It is a free way to try the testnet.
**Is it safe for my real funds?** It only touches testnet wallets you create for it. Never put real keys or mainnet funds anywhere near it.
**Something is wrong. Where do I look?** `./status.sh`, then the table above, then `logs/daily.log`. Issues and PRs are welcome.

## Credits

Built by **Samir** ([@SamirAhame96036](https://x.com/SamirAhame96036)) 🛠️. PRs and issues welcome. If it helped you, a ⭐ helps others find it.
Not affiliated with FLOP Labs. Official docs: [docs.flop.network](https://docs.flop.network/).

