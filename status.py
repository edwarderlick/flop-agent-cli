#!/usr/bin/env python3
"""FLOP farm status in plain English. Read-only: never signs, never spends, never prints secrets.
  ./status.sh              today's report (your local time zone)
  ./status.sh --hours 6    look back 6 hours instead of 'today'
  ./status.sh --no-net     skip Flopscan (use cached balances only)
  ./status.sh --fees       also read the fee multiplier / transfer fee from the chain
  ./status.sh --codes      print the full log-code -> sentence table
  ./status.sh --json       machine-readable summary
Sources: logs/daily.log, state/*.json, Flopscan /api/accounts/<addr> (balance/1e18) and /vouchers (totalUnits/1e18)."""
import json, os, re, sys, time, subprocess, urllib.request
from datetime import datetime, timedelta, timezone
from collections import defaultdict, OrderedDict

HOME = os.environ.get("FLOP_HOME") or os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HOME, "state"); LOG = os.path.join(HOME, "logs", "daily.log")
SCAN = "https://testnet.flopscan.io"
LOCAL_TZ = datetime.now().astimezone().tzinfo
TZN = datetime.now().astimezone().strftime("%Z") or "local"
WALLETS_FILE = os.environ.get("FLOP_WALLETS_FILE") or os.path.join(HOME, "wallets.json")
RESERVE_DEFAULT = float(os.environ.get("FLOP_RESERVE", "0.1"))
def _load_wallets():
    try: ws = json.load(open(WALLETS_FILE)).get("wallets") or []
    except Exception: ws = []
    ws = [w for w in ws if isinstance(w, dict) and w.get("id") and w.get("address") and not w.get("disabled")]
    wal = OrderedDict((w["id"], w["address"]) for w in ws)
    res = {w["id"]: float(w["reserve"]) if w.get("reserve") is not None else RESERVE_DEFAULT for w in ws}
    return wal, res
WALLETS, RESERVE = _load_wallets()
FEE_MARGIN = 0.03

# ---------------------------------------------------------------- log code -> plain English
# kind: ok (good news) | block (something is stopping us) | info | warn
CODES = {
 "FAUCET_BUSY": ("block", "faucet claim queue is full, the attempt never reached the faucet, will retry with a fresh nonce"),
 "FAUCET_COOLDOWN": ("block", "faucet asked this wallet or this internet connection (IP) to wait ({reason}); next try after {remaining_s}s"),
 "FAUCET_DAILY_CAP_REACHED": ("block", "wallet already hit the faucet's rolling 24-hour cap; waiting for the window to roll"),
 "FAUCET_UNREACHABLE": ("block", "faucet website did not answer; claims skipped this round, sessions still run"),
 "FAUCET_CHAIN_MISMATCH": ("block", "faucet reports a different chain than testnet, so claims are refused for safety"),
 "FAUCET_CLOSED": ("block", "faucet says it is closed right now; will retry next round"),
 "REFUSED": ("block", "wallet needs 0.5 FLOP of qualifying finalized spend before a refill"),
 "SPEND_MISSING": ("block", "wallet needs 0.5 FLOP of qualifying finalized spend before a refill (previous grant must be spent in a finalized channel first)"),
 "agent_spend_missing": ("block", "wallet needs 0.5 FLOP of qualifying finalized spend before a refill"),
 "ip_cooldown": ("block", "faucet refused: this internet connection (IP) is in cooldown"),
 "indexer_unavailable": ("block", "faucet refused: its indexer was unavailable; will retry"),
 "DONE_TODAY_JST": ("block", "already claimed in this faucet day"),
 "signing_held": ("block", "faucet is holding signing for a moment (retry in about a minute)"),
 "faucet_busy": ("block", "faucet claim queue is full, the attempt never reached the faucet, will retry"),
 "address_cooldown": ("block", "this wallet address is in a faucet cooldown"),
 "FAUCET_ROUND": ("info", "faucet round for this wallet: {tries} attempts, {busy} said queue-full, result {result}"),
 "CLAIMED": ("ok", "FAUCET GRANT landed: +{claim_flop} FLOP (tx {claim_tx})"),
 "CLAIM_PENDING": ("warn", "a faucet claim is in flight (nonce {nonce}); it will be re-checked with the same nonce, no second claim is signed"),
 "CLAIM_TIMEOUT": ("warn", "faucet did not answer in time; the same nonce is reused so there is never a double claim"),
 "CLAIM_THREAD": ("warn", "a claim thread crashed ({err}); it will retry next round"),
 "CLI_FAUCET_FAILED": ("block", "fallback CLI faucet request failed ({err})"),
 "CLAIM_DRYRUN": ("info", "dry run: no claim signed"),
 "CLAIM_RATE_LIMITED": ("block", "faucet said HTTP 429 (too many requests from this internet connection); the same nonce is kept and retried next round"),
 "PKG_UPDATE_AVAILABLE": ("info", "a newer {field} is available ({installed} -> {latest}); run ./install.sh or set FLOP_AUTO_UPGRADE=1"),
 "MULTI_WALLET_WARNING": ("warn", "you run {count} wallets; several wallets from one person may be treated as sybil farming"),
 "WALLETS_FILE_INVALID": ("block", "wallets.json could not be read ({err}); fix it or re-run ./setup_wallet.sh"),
 "KEY_ADDRESS_MISMATCH": ("block", "safety check skipped the run because the signing key didn't match the wallet address"),
 "KEY_CHECK_FAILED": ("warn", "safety check could not read the signing key address (helper timed out); wallet skipped this round and will retry"),
 "KEY_MISSING": ("block", "keystore.json/password.txt for this wallet is missing in the secrets folder, wallet skipped"),
 "SETTLED": ("ok", "session SETTLED: {spent_flop} FLOP escrow, miner paid {miner_paid} via {miner_name} (tx {settle_tx})"),
 "SPEND_NOT_FINAL": ("warn", "session ran but the settle tx is not finalized yet; it will be re-checked"),
 "DIRECT_SESSION_FAILED": ("block", "session FAILED on miner {miner_name} ({fault}): the channel may expire and refund; that miner is cooled off and the next one is used"),
 "SESSION_START": ("info", "opening a session on {miner} with {escrow} FLOP escrow (balance {balance}, reserve {reserve})"),
 "SESSION_DRYRUN": ("info", "dry run: would open a session on {miner} with {escrow} FLOP escrow"),
 "SPEND_SKIPPED_LOW_BALANCE": ("block", "balance {balance} FLOP is too low for a session (needs about {need}: escrow + reserve + fees)"),
 "INSUFFICIENT_BALANCE_TO_SPEND": ("block", "balance {balance} FLOP is below the miner's escrow {need}"),
 "SPEND_BACKOFF": ("block", "short pause after a failed session, {remaining_s}s left (channel {last_channel})"),
 "CHANNEL_UNRESOLVED": ("block", "an earlier session channel is still open/within its lifetime, so no new one is opened until it closes or expires"),
 "CHANNEL_LIST_FAILED": ("block", "could not read the wallet's open channels (RPC slow), so no session was opened this round"),
 "CHANNEL_EXPIRED_UNRESOLVED": ("warn", "an old session channel expired without closing; its escrow comes back after the expiry refund"),
 "CHANNEL_FINALIZED": ("ok", "a settlement-posted channel was finalized"),
 "CHANNEL_FINALIZE_NOT_YET": ("info", "channel finalize not possible yet"),
 "CHANNEL_INSPECT": ("info", "channel inspected"),
 "MINER_NOT_READY": ("block", "miner {miner} said not ready (info-proof ready=false); nothing was locked; another miner is used if one is ready, else it retries next round"),
 "NO_MINER_READY": ("block", "no miner answered ready right now (tried {tried}); will retry next round"),
 "MINER_PICK": ("info", "miner order this round: {order}"),
 "MINER_REJECTED": ("block", "miner rejected by the safety rule (dev account or the wallet itself)"),
 "ENDPOINT_REJECTED": ("block", "miner endpoint rejected (localhost/devnet) by the safety rule"),
 "NO_TESTNET_INFERENCE": ("block", "no testnet inference provider found"),
 "NO_TESTNET_MINER_ENDPOINT": ("block", "no testnet miner endpoint found"),
 "GATEWAY_DEST_IS_DEV_ACCOUNT": ("block", "old gateway path refused: its pay-to address is a dev account"),
 "GATEWAY_FREE_PATH_REFUSED": ("block", "gateway offered free/sponsored inference; refused, it does not count"),
 "WALLET_PAY_FAILED": ("block", "old wallet-pay path failed ({err})"),
 "REFUND_TIMEOUT": ("warn", "an expired session's refund call timed out"),
 "CHEAP_SESSION_START": ("info", "manual cheap session started on {miner}"),
 "CHEAP_SESSION_DONE": ("info", "manual cheap session finished (tx {settle_tx})"),
 "LOW_ESCROW_SESSION_START": ("info", "low-escrow test session started"),
 "LOW_ESCROW_SESSION_CLI_OK": ("info", "low-escrow test session OK"),
 "MINER_ESCROW": ("info", "miner escrow setting changed"), "MINER_CONF_SET": ("info", "miner setting changed"),
 "RUNTIME_INCOMPATIBLE": ("block", "the chain runtime changed and the installed CLI/SDK is incompatible; upgrade @flop-labs/cli and sdk"),
 "GENESIS_MISMATCH": ("block", "RPC genesis hash is not testnet; everything stopped for safety"),
 "CLI_GENESIS_MISMATCH": ("block", "CLI genesis hash is not testnet; everything stopped for safety"),
 "RPC_UNREACHABLE": ("warn", "chain RPC not confirmed this round; claims still tried"),
 "VERSION_CHECK_FAILED": ("warn", "could not check npm for CLI/SDK updates"), "VERSION_BELOW_FLOOR": ("block", "CLI/SDK older than the required floor"),
 "PKG_UPGRADED": ("info", "CLI/SDK package upgraded"), "PKG_UPGRADE_FAILED": ("warn", "CLI/SDK upgrade failed (npm permission?)"),
 "VERSIONS": ("info", "installed versions: {cli} / {sdk}"),
 "FIELD_CHANGED": ("warn", "faucet/chain setting changed: {field} {old} -> {new}"), "SNAPSHOT_INIT": ("info", "baseline snapshot saved"),
 "SCORING_TEXT_CHANGED": ("warn", "official scoring/docs text changed"), "SCORING_BASELINE": ("info", "scoring text baseline saved"),
 "SCORING_FIELD_IN_FAUCET_JSON": ("warn", "faucet JSON mentions scoring fields"), "SCORING_FALSE_POSITIVE": ("info", "scoring alert dismissed"),
 "FARM_POLICY": ("info", "farm policy line"), "WALLETS_ADDED": ("info", "wallet list loaded"), "WALLETS_MISSING": ("block", "no wallets configured; run ./setup_wallet.sh"),
 "UNHANDLED": ("block", "the runner crashed with an unexpected error ({err})"), "RUN_INTERRUPTED": ("warn", "a round was interrupted"),
 "RUN_SUMMARY": ("info", "round finished in {duration_s}s: {results}"), "HEARTBEAT": ("info", "wallet heartbeat, balance {balance}"),
 "INFERENCE_LIVE": ("info", "inference is live"), "INFERENCE_GONE": ("block", "inference providers disappeared"),
 "VOUCHERS": ("info", "vouchers {units} ({mints} mints)"), "VOUCHERS_FLEET": ("info", "fleet vouchers {units}"),
 "VOUCHER_GAIN": ("ok", "NEW VOUCHERS +{gained} (total {total})"),
 "ROOM_NO_BOT_REPLY": ("info", "room faucet path got no reply (unused)"), "ROOM_POST_FAILED": ("info", "room faucet path failed (unused)"), "ROOM_BOT_REPLY": ("info", "room bot replied"),
 "CODE_FIX": ("info", "code fix note"), "SCHEDULER_TUNED": ("info", "scheduler setting changed"), "ROUND_SPEED": ("info", "round speed setting changed"),
}
RESULT_WORDS = {
 "NEW": "got a faucet grant", "BUSY": "faucet claim queue was full (never reached the faucet)",
 "ALREADY": "faucet said already claimed / cooling down", "COOLDOWN": "waiting out an official faucet cooldown", "SKIP": "faucet not open or dry run, skipped",
 "REFUSED": "refused: needs 0.5 FLOP of qualifying finalized spend before a refill", "PENDING": "a claim is in flight (same nonce reused)",
 "RATE_LIMIT": "faucet rate-limited this IP (HTTP 429), retried next round", "KEY_MISSING": "key files missing", "ADDR_MISMATCH": "signing key did not match the wallet address", "KEY_CHECK_FAILED": "key check helper failed this round", "ERROR": "error",
}

_NAMES = None
def name_of(addr):
    global _NAMES
    if _NAMES is None:
        try: _NAMES = {m["address"]: m["name"] for m in json.load(open(os.path.join(HOME, "miners.json")))["miners"]}
        except Exception: _NAMES = {}
    return _NAMES.get(addr, (addr[:6] + "..") if addr and addr != "?" else "?")

def explain(code, kv, status=""):
    kv = dict(kv)
    for _k in ("balance", "need", "spent_flop", "claim_flop"):
        try: kv[_k] = f"{float(kv[_k]):.4g}"
        except Exception: pass
    if kv.get("miner", "").startswith("5") and len(kv["miner"]) > 30:
        kv.setdefault("miner_name", name_of(kv["miner"])); kv["miner"] = name_of(kv["miner"])
    kv.setdefault("miner_name", kv.get("miner", "?"))
    if status == "ALREADY_CLAIMED" and code in CODES: pass
    k = code
    if code.startswith("CLAIM_") and code not in CODES:
        return ("block", f"faucet claim failed: {code[6:]} {kv.get('err','')}".strip())
    if code.startswith("FAUCET_") and code not in CODES:
        return ("block", f"faucet status is {code[7:].lower()}; will retry next round")
    kind, tmpl = CODES.get(k, ("info", f"{code}"))
    class D(dict):
        def __missing__(self, key): return "?"
    try: return kind, tmpl.replace(" ({fault})", "" if "fault" not in kv else " ({fault})").format_map(D({a: b.replace("_", " ") if a in ("err", "reason", "order") and False else b for a, b in kv.items()}))
    except Exception: return kind, tmpl

LINE = re.compile(r"^ts_(?:local|ist)=(\S+) .*?status=(\S+) code=(\S+) jst_date=\S+ wallet=(\S+)(.*)$")
def parse_log(since):
    rows = []
    try: f = open(LOG, errors="replace")
    except Exception: return rows
    for ln in f:
        m = LINE.match(ln)
        if not m: continue
        try: ts = datetime.fromisoformat(m.group(1))
        except Exception: continue
        if ts < since: continue
        kv = dict(t.split("=", 1) for t in m.group(5).split() if "=" in t)
        rows.append({"ts": ts, "status": m.group(2), "code": m.group(3), "wallet": m.group(4), "kv": kv})
    return rows

def get(url, timeout=20):
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={"user-agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode())
        except Exception: time.sleep(1)
    return None

def jload(p, d):
    try: return json.load(open(p))
    except Exception: return d

def ago(sec):
    sec = int(sec)
    return f"{sec}s" if sec < 90 else f"{sec//60} min" if sec < 5400 else f"{sec/3600:.1f} h"

def main():
    a = sys.argv[1:]
    if "--codes" in a:
        for c, (k, t) in sorted(CODES.items()): print(f"{c:34s} [{k}] {t}")
        return
    net = "--no-net" not in a
    now = datetime.now(LOCAL_TZ)
    if "--hours" in a:
        h = float(a[a.index("--hours") + 1]); since = now - timedelta(hours=h); label = f"last {h:g} h"
    else:
        since = now.replace(hour=0, minute=0, second=0, microsecond=0); label = f"today ({TZN})"
    rows = parse_log(since)
    allrows = parse_log(now - timedelta(days=3))
    out = {}
    L = []
    P = L.append
    # ---------------------------------------------------------- scheduler
    hb = None
    try: hb = os.path.getmtime(os.path.join(STATE, "scheduler.heartbeat"))
    except Exception: pass
    pid = None
    try: pid = int(open(os.path.join(STATE, "scheduler.pid")).read().strip()); os.kill(pid, 0)
    except Exception: pid = None
    rs = [r for r in allrows if r["code"] == "RUN_SUMMARY"]
    last_round = rs[-1] if rs else None
    P(f"FLOP farm status - {now.strftime('%a %d %b %Y, %H:%M')} {TZN}   (report window: {label})")
    P("=" * 78)
    if pid and hb and time.time() - hb < 120:
        P(f"Scheduler: RUNNING (pid {pid}, heartbeat {ago(time.time()-hb)} ago).")
    elif pid:
        P(f"Scheduler: process {pid} exists but its heartbeat is {ago(time.time()-hb) if hb else 'missing'} old - it may be stuck or the PC slept.")
    else:
        P("Scheduler: NOT RUNNING. Start it with ./start.sh (or run one round with ./once.sh).")
    if last_round:
        P(f"Last finished round: {ago((now - last_round['ts']).total_seconds())} ago, took {last_round['kv'].get('duration_s','?')}s.")
    else:
        P("No finished round in the log yet.")
    # ---------------------------------------------------------- wallets
    P(""); P("WALLETS - free FLOP and Agent vouchers")
    if not WALLETS:
        P(f"  No wallets found in {WALLETS_FILE}. Create one with ./setup_wallet.sh (see README.md).")
    bal = {}; vch = {}; vrec = {}
    cache = {w: jload(os.path.join(STATE, f"{w}/last_balance.json"), {}).get("free") for w in WALLETS}
    for w, addr in WALLETS.items():
        j = get(f"{SCAN}/api/accounts/{addr}") if net else None
        bal[w] = int(j["balance"]) / 1e18 if j and "balance" in j else cache.get(w)
        v = get(f"{SCAN}/api/accounts/{addr}/vouchers") if net else None
        if v and "streams" in v:
            vch[w] = sum(int(s.get("totalUnits") or 0) for s in v["streams"]) / 1e18
            vrec[w] = v.get("recent") or []
        else: vch[w] = None
    fleet = sum(x for x in vch.values() if x is not None)
    vstate = jload(os.path.join(STATE, "vouchers.json"), {})
    if not net or all(v is None for v in vch.values()):
        for w in WALLETS: vch[w] = (vstate.get("wallets") or {}).get(w)
        fleet = sum(x for x in vch.values() if x is not None)
    day0 = since.timestamp() * 1000
    for w in WALLETS:
        b = bal[w]; res = RESERVE[w]; addr = WALLETS[w]
        mints_today = [r for r in vrec.get(w, []) if r.get("timestamp", 0) >= day0]
        bs = "unknown" if b is None else f"{b:.4f}"
        vs = "unknown" if vch[w] is None else f"{vch[w]:.2f}"
        extra = f", +{sum(int(r['units']) for r in mints_today)/1e18:.2f} minted in window" if mints_today else ""
        cheapest = None
        mr = jload(os.path.join(STATE, "miner_rank.json"), {}).get("order") or []
        costs = [m["escrow"] for m in mr if m.get("ready") and not m.get("over_cap")] or [0.5]
        need = min(costs) + res + FEE_MARGIN
        can = "" if b is None else ("  -> can open a session" if b >= need else f"  -> too low for a session (needs ~{need:.2f})")
        P(f"  {w}  {addr[:8]}...{addr[-4:]}  free {bs} FLOP (keeps {res:g} reserve)   vouchers {vs}{extra}{can}")
    P(f"  FLEET vouchers: {fleet:.2f}   |   FLEET free FLOP: {sum(x for x in bal.values() if x is not None):.2f}")
    out["balances"] = bal; out["vouchers"] = vch; out["fleet_vouchers"] = fleet
    # ---------------------------------------------------------- faucet
    P(""); P(f"FAUCET - {label}")
    for w in WALLETS:
        wr = [r for r in rows if r["wallet"] == w]
        fr = [r for r in wr if r["code"] == "FAUCET_ROUND"]
        tries = sum(int(r["kv"].get("tries", 0) or 0) for r in fr)
        busy = sum(int(r["kv"].get("busy", 0) or 0) for r in fr)
        res_count = defaultdict(int)
        for r in rows:
            if r["code"] != "RUN_SUMMARY": continue
            for part in r["kv"].get("results", "").split(";"):
                p = part.split(":")
                if len(p) >= 2 and p[0] == w:
                    res_count[p[1]] += 1
                    # old-format rounds (no FAUCET_ROUND line) count as one attempt each
                    win = float(r["kv"].get("duration_s", 0) or 0) + 120
                    if not any(0 <= (r["ts"] - f["ts"]).total_seconds() <= win for f in fr) and p[1] in ("BUSY", "NEW", "ALREADY", "COOLDOWN", "REFUSED", "PENDING"):
                        tries += 1; busy += 1 if p[1] == "BUSY" else 0
        grants = [r for r in wr if r["code"] == "CLAIMED"]
        refusals = [r for r in wr if r["status"] in ("ALREADY_CLAIMED",) or r["code"] in ("SPEND_MISSING", "FAUCET_DAILY_CAP_REACHED")]
        words = ", ".join(f"{n}x {RESULT_WORDS.get(k, k)}" for k, n in sorted(res_count.items(), key=lambda x: -x[1])) or "no rounds in this window"
        P(f"  {w}: {tries} attempts ({busy} queue-full). Round results: {words}.")
        for g in grants:
            P(f"      GRANT at {g['ts'].strftime('%H:%M')} {TZN}: +{g['kv'].get('claim_flop','?')} FLOP  {g['kv'].get('link','')}")
        if refusals:
            k, s = explain(refusals[-1]["code"], refusals[-1]["kv"], refusals[-1]["status"])
            P(f"      last refusal ({refusals[-1]['ts'].strftime('%H:%M')} {TZN}): {s}")
        # last grant ever (claim files)
        cl = sorted(f for f in os.listdir(os.path.join(STATE, w)) if f.startswith("claim-2") and f.endswith(".json")) if os.path.isdir(os.path.join(STATE, w)) else []
        lastg = None
        for f in cl:
            d = jload(os.path.join(os.path.join(STATE, w), f), {})
            if d.get("tx"): lastg = f[6:16]
        if lastg: P(f"      last grant on file: faucet day {lastg}")
    out["faucet_note"] = "attempts counted from FAUCET_ROUND / RUN_SUMMARY lines"
    # ---------------------------------------------------------- sessions
    P(""); P(f"SESSIONS - {label}")
    tot = {"opened": 0, "settled": 0, "failed": 0}
    for w in WALLETS:
        wr = [r for r in rows if r["wallet"] == w]
        ok = [r for r in wr if r["code"] == "SETTLED" or (r["code"] == "CHEAP_SESSION_DONE" and "settle_tx=0x" in " ".join(f"{k}={v}" for k, v in r["kv"].items()))]
        bad = [r for r in wr if r["code"] == "DIRECT_SESSION_FAILED" or (r["code"] == "CHEAP_SESSION_DONE" and r not in ok)]
        nf = [r for r in wr if r["code"] == "SPEND_NOT_FINAL"]
        starts = [r for r in wr if r["code"] == "SESSION_START"]
        opened = max(len(ok) + len(bad) + len(nf), len(starts))
        tot["opened"] += opened; tot["settled"] += len(ok); tot["failed"] += len(bad)
        mt = len([r for r in vrec.get(w, []) if r.get("timestamp", 0) >= day0])
        P(f"  {w}: opened {opened}, settled {len(ok)}, failed/expired->refund {len(bad)}, settle not final yet {len(nf)}   (on-chain voucher mints in window: {mt})")
        for r in ok:
            tx = r["kv"].get("settle_tx", "")
            P(f"      settled {r['ts'].strftime('%H:%M')} {TZN}  {r['kv'].get('miner_name') or r['kv'].get('miner','?')[:10]}  {r['kv'].get('spent_flop','')} FLOP   {SCAN}/transactions/{tx}")
        for r in bad:
            k, s = explain(r["code"], r["kv"]); P(f"      failed {r['ts'].strftime('%H:%M')} {TZN}  {s}")
    P(f"  TOTAL: opened {tot['opened']}, settled {tot['settled']}, failed {tot['failed']}")
    out["sessions"] = tot
    # ---------------------------------------------------------- miners
    mr = jload(os.path.join(STATE, "miner_rank.json"), {})
    if mr.get("order"):
        P(""); P(f"MINERS - ranked {ago(time.time()-mr.get('at',0))} ago (ready & cheapest first; banned miners skipped)")
        for i, m in enumerate(mr["order"], 1):
            n = m["settled"] + m["failed"]
            P(f"  {i}. {m['name']:8s} {'READY' if m['ready'] else 'down '}{' cooling-off' if m['cooling'] else ''}{' weak-rate' if m.get('weak') else ''}{' OVER-ESCROW-CAP (skipped)' if m.get('over_cap') else ''}  escrow {m['escrow']:g} FLOP   settled {m['settled']}/{n}")
    # ---------------------------------------------------------- blocking reason
    P(""); P("WHAT'S BLOCKING / LATEST NOTES")
    recent = [r for r in allrows if r["ts"] >= now - timedelta(hours=3)]
    block_rows = [r for r in recent if CODES.get(r["code"], ("info",))[0] == "block" or r["status"] == "ALREADY_CLAIMED" or (r["code"].startswith(("CLAIM_", "FAUCET_")) and r["code"] not in CODES)]
    shown = 0
    seen = set()
    for r in reversed(block_rows):
        key = (r["wallet"], r["code"])
        if key in seen: continue
        seen.add(key)
        kind, s = explain(r["code"], r["kv"], r["status"])
        P(f"  [{r['ts'].strftime('%H:%M')} {TZN}] {r['wallet']}: {s}")
        shown += 1
        if shown >= 8: break
    if not shown: P("  Nothing blocked in the last 3 hours.")
    if block_rows:
        r = block_rows[-1]; kind, s = explain(r["code"], r["kv"], r["status"])
        P(f"  Latest block reason: {r['wallet']} at {r['ts'].strftime('%H:%M')} {TZN} - {s}.")
    oks = [r for r in allrows if CODES.get(r["code"], ("info",))[0] == "ok" and r["ts"] >= since]
    if oks:
        P("  Good news this window:")
        for r in oks[-5:]:
            k, s = explain(r["code"], r["kv"]); P(f"    [{r['ts'].strftime('%H:%M')} {TZN}] {r['wallet']}: {s}")
    if "--fees" in a:
        try:
            env = dict(os.environ)
            p = subprocess.run(["node", os.path.join(HOME, "fee_check.mjs")], capture_output=True, text=True, timeout=60, env=env)
            j = json.loads(p.stdout.strip().splitlines()[-1])
            P(""); P(f"CHAIN FEES: multiplier {j.get('mult')} (1 = normal), transfer fee about {j.get('transferFee')} FLOP")
        except Exception as e:
            P(f"\nCHAIN FEES: could not read ({type(e).__name__})")
    if "--json" in a:
        print(json.dumps(out, indent=1, default=str)); return
    print("\n".join(L))

if __name__ == "__main__":
    main()
