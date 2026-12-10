#!/usr/bin/env python3
import fcntl as _fc, sys as _sy, os as _os
_HOME=_os.environ.get("FLOP_HOME") or _os.path.dirname(_os.path.abspath(__file__))
_os.makedirs(_os.path.join(_HOME,"state"),exist_ok=True)
_LOCKF=open(_os.path.join(_HOME,"state","run.lock"),"w")
try:
    _fc.flock(_LOCKF,_fc.LOCK_EX|_fc.LOCK_NB)
except OSError:
    _sy.exit(0)
"""flop-agent-cli - one FLOP testnet farm round (faucet claim -> paid inference session -> vouchers).
Wallets come from wallets.json (see wallets.example.json / ./setup_wallet.sh). No AI. Never prints secrets.
Testnet only. Never transfers FLOP between wallets. Never refunds or closes channels by hand.
Log: $FLOP_HOME/logs/daily.log, one line per event:
  ts_local=<iso> ts_jst=<iso> status=... code=... wallet=<id> key=value ...
"""
import json, os, re, random, subprocess, sys, time, hashlib, urllib.request, urllib.error, threading, signal, select
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = _HOME; SEC = os.environ.get("FLOP_SECRETS") or os.path.join(BASE, "secrets")
os.environ.setdefault("FLOP_INDEXER_URL", "https://mailbox.testnet.flop.network")
os.environ.setdefault("FLOP_RPC_TIMEOUT_MS", "45000")
DRY = ("--dry-run" in sys.argv) or os.environ.get("FLOP_DRY_RUN") == "1"
WALLETS_FILE = os.environ.get("FLOP_WALLETS_FILE") or os.path.join(BASE, "wallets.json")
KS = ""; PWF = ""
ADDR = ""
WALLET_ID = "fleet"
STATE_SUB = ""  # every wallet keeps its own state in state/<id>/
LOG = f"{BASE}/logs/daily.log"; STATE = f"{BASE}/state"
GLOBAL_STATE_FILES = {
    "policy.json", "wallets.json", "version_check.json", "inference.json",
    "scoring.json", "log_throttle.json", "miner_health.json", "miner_rank.json", "vouchers.json",
}
GENESIS = "0x918abd58fb16306b30ef3886514cfaebffecb4de43e82b6f8ec4795c43cfd800"
RPC_HTTP = "https://testnet.flop.network"; FAUCET = "https://faucet.flop.network"
SCAN = "https://testnet.flopscan.io"; TECHNO = "https://technocore.chat"
LOCAL_TZ = datetime.now().astimezone().tzinfo; JST = timezone(timedelta(hours=9))  # faucet day boundary is JST
# Per-wallet reserve that must stay in the wallet after a session (+ small fee margin).
# Set "reserve" per wallet in wallets.json, or FLOP_RESERVE for all wallets.
RESERVE = {}
RESERVE_DEFAULT = float(os.environ.get("FLOP_RESERVE", "0.1"))
FEE_MARGIN = 0.03
CLAIM_TRIES = int(os.environ.get("FLOP_CLAIM_TRIES", "3"))            # faucet attempts per wallet per round (fresh nonce on busy). Be polite.
MAX_SESSIONS_PER_ROUND = int(os.environ.get("FLOP_MAX_SESSIONS_PER_ROUND", "3"))
ROUND_BUDGET_S = int(os.environ.get("FLOP_ROUND_BUDGET_S", "1500"))   # stop starting new sessions after this
MIN_FREE_TO_SPEND = 0.6  # only used by the stale-balance-cache heuristic below; real spend gate is escrow+reserve+margin
MAX_ESCROW = float(os.environ.get("FLOP_MAX_ESCROW", "1.0"))  # never lock more than this per session
def reserve_for(wid=None): return RESERVE.get(wid or _wid(), RESERVE_DEFAULT)
POLICY_VERSION = 6
CALL_TIMEOUT = 60  # hard cap for RPC/CLI/helper/HTTP except a live session run
FLOORS = {"@flop-labs/cli": "0.9.0", "@flop-labs/sdk": "0.12.0"}
DEV_ACCOUNTS = {"5GrwvaEF5zXb26Fz9rcQpDWS57CtErHp8eh18Mv6oz2Z5N8F", "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"}  # Alice/Bob
RT_SEEN = []
def ver(v): return tuple(int(x) for x in re.findall(r"\d+", v or "0")[:3])
NOISE = re.compile(r"polkadot|ensure that|Either remove|conflicting|esm \d")
_tls = threading.local()
_log_lock = threading.Lock()
_state_lock = threading.Lock()
_pool_lock = threading.Lock()
_NPM_G = None
_pool = None
_pool_id = 0
_addr_ok = {}

def now(): return datetime.now(timezone.utc)
def jst_date(): return now().astimezone(JST).strftime("%Y-%m-%d")

def clean(v):
    s = str(v); s = re.sub(r"\s+", "_", s); return s[:300] if s else "-"

def _wid():
    return getattr(_tls, "WALLET_ID", WALLET_ID)
def _addr():
    return getattr(_tls, "ADDR", ADDR)
def _ks():
    return getattr(_tls, "KS", KS)
def _pwf():
    return getattr(_tls, "PWF", PWF)

def log(status, code="-", **kv):
    t = now()
    parts = [f"ts_local={t.astimezone(LOCAL_TZ).isoformat(timespec='seconds')}",
             f"ts_jst={t.astimezone(JST).isoformat(timespec='seconds')}",
             f"status={status}", f"code={code}", f"jst_date={jst_date()}",
             f"wallet={_wid()}"]
    parts += [f"{k}={clean(v)}" for k, v in kv.items() if k != "wallet"]
    line = " ".join(parts)
    with _log_lock:
        with open(LOG, "a") as f: f.write(line + "\n")
        print(line, flush=True)

def log_fleet(status, code, **kv):
    """Log a line that belongs to no single wallet (wallet=fleet)."""
    old = getattr(_tls, "WALLET_ID", None); _tls.WALLET_ID = "fleet"
    try: log(status, code, **kv)
    finally:
        if old is None: del _tls.WALLET_ID
        else: _tls.WALLET_ID = old

def log_throttled(status, code, every=3600, **kv):
    """Write at most once per `every` seconds for the same code, unless the
    payload changed (so a claim, spend, or balance move still logs immediately).
    remaining_s/cooldown_s are excluded so a countdown does not un-throttle."""
    st = sload("log_throttle.json", {})
    key = f"{_wid()}:{code}"
    rec = st.get(key) or {}
    payload = {k: clean(v) for k, v in kv.items() if k not in ("remaining_s", "cooldown_s", "wallet")}
    last_t = float(rec.get("at") or 0)
    if time.time() - last_t < every and rec.get("payload") == payload:
        return False
    st[key] = {"at": time.time(), "payload": payload}
    ssave("log_throttle.json", st)
    log(status, code, **kv)
    return True

def http(url, data=None, timeout=20, tries=1):
    last = None
    timeout = min(timeout, CALL_TIMEOUT)
    for i in range(max(1, tries)):
        try:
            req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                         headers={"content-type": "application/json", "user-agent": "flop-agent-cli/1"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")
        except Exception as e:
            last = e
            if i + 1 < tries:
                time.sleep(1)
    return 0, f"NETERR {type(last).__name__}"

def jget(url, **k):
    c, b = http(url, **k)
    try: return c, json.loads(b)
    except Exception: return c, None

def rpc(method, params=None):
    c, j = jget(RPC_HTTP, data={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []})
    return (j or {}).get("result")

def env_pw():
    e = dict(os.environ); e["FLOP_PW"] = open(_pwf()).read().strip(); return e

def npm_global():
    global _NPM_G
    if not _NPM_G:
        _NPM_G = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=15).stdout.strip()
    return _NPM_G

def _killpg(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try: proc.kill()
        except Exception: pass

def _run(cmd, timeout=CALL_TIMEOUT, env=None):
    """Run a subprocess with a hard timeout and process-group kill (CLI node trees often outlive a plain kill)."""
    timeout = min(timeout, 1800)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=env, start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except subprocess.TimeoutExpired:
        _killpg(p)
        try: p.communicate(timeout=3)
        except Exception: pass
        return 124, "", "TIMEOUT"

def flop(args, timeout=CALL_TIMEOUT, keystore=False):
    cmd = ["flop", "--network", "testnet"]
    if keystore: cmd += ["--keystore", _ks(), "--password-env", "FLOP_PW"]
    rc, out, errb = _run(cmd + args, timeout=timeout, env=env_pw() if keystore else None)
    err = "\n".join(l for l in errb.splitlines() if not NOISE.search(l))
    if "RUNTIME_INCOMPATIBLE" in (err + out) and not RT_SEEN:
        RT_SEEN.append(1); log("ERROR", "RUNTIME_INCOMPATIBLE", cmd=args[0], err=err[-160:])
    return rc, out, err

def start_rpc_pool():
    global _pool, _pool_id
    stop_rpc_pool()
    env = {**os.environ, "FLOP_GLOBAL": npm_global()}
    _pool = subprocess.Popen(["node", f"{BASE}/rpc_pool.mjs"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, env=env, start_new_session=True, bufsize=1)
    _pool_id = 0
    got = rpc_pool_ask({"op": "ping"}, timeout=CALL_TIMEOUT)
    return bool(got and got.get("ok"))

def stop_rpc_pool():
    global _pool
    if not _pool:
        return
    try:
        if _pool.poll() is None:
            try:
                _pool.stdin.write(json.dumps({"op": "quit", "id": 0}) + "\n")
                _pool.stdin.flush()
            except Exception:
                pass
            try:
                _pool.wait(timeout=3)
            except Exception:
                _killpg(_pool)
    except Exception:
        try: _killpg(_pool)
        except Exception: pass
    _pool = None

def rpc_pool_ask(obj, timeout=CALL_TIMEOUT):
    """Send one JSON-line request on the reused WS connection. Returns parsed dict or None."""
    global _pool, _pool_id
    with _pool_lock:
        if not _pool or _pool.poll() is not None:
            # avoid recursion loops on ping during start
            if obj.get("op") != "ping":
                if not start_rpc_pool():
                    return None
            elif not _pool or _pool.poll() is not None:
                return None
        try:
            _pool_id += 1
            req = dict(obj); req["id"] = _pool_id
            _pool.stdin.write(json.dumps(req) + "\n")
            _pool.stdin.flush()
            fd = _pool.stdout.fileno()
            r, _, _ = select.select([fd], [], [], min(timeout, CALL_TIMEOUT))
            if not r:
                return {"ok": False, "code": "TIMEOUT"}
            line = _pool.stdout.readline()
            return parse_json(line) if line else None
        except Exception:
            return None

def parse_json(s):
    try: return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        try: return json.loads(m.group(0)) if m else None
        except Exception: return None

def helper(*args, timeout=CALL_TIMEOUT):
    nodepath = npm_global() + "/@flop-labs/cli/node_modules"
    e = dict(os.environ); e["NODE_PATH"] = nodepath
    e["FLOP_KEYSTORE"] = _ks()
    e["FLOP_PASSWORD_FILE"] = _pwf()
    rc, out, err = _run(["node", f"{BASE}/flop_helper.cjs", *args], timeout=min(timeout, CALL_TIMEOUT), env=e)
    if rc == 124:
        return {"error": "HELPER_TIMEOUT"}
    return parse_json((out or "").strip().splitlines()[-1] if (out or "").strip() else "") or {"error": "HELPER_NO_OUTPUT"}

def remember_balance(free):
    if free is None:
        return
    ssave("last_balance.json", {"free": free, "at": time.time()})

def last_free():
    b = sload("last_balance.json", {})
    try:
        return float(b["free"]), float(b.get("at") or 0)
    except Exception:
        return None, 0.0

def skip_cli_balance(claim_result=None):
    """Skip only the hanging CLI `flop balance` fallback. Never skip the chain RPC pool.
    After faucet BUSY/COOLDOWN the cached last_balance can be hours stale."""
    free, _ = last_free()
    if free is None:
        return False
    if free >= MIN_FREE_TO_SPEND:
        return False
    if claim_result in ("BUSY", "ALREADY", "COOLDOWN", "SKIP", "REFUSED"):
        return True
    return False

def pool_balance(addr):
    j = rpc_pool_ask({"op": "balance", "address": addr}, timeout=CALL_TIMEOUT)
    if j and j.get("ok") and "free" in j:
        try:
            return int(j["free"]) / 1e18
        except Exception:
            return None
    return None

def balance(force=False, claim_result=None):
    """Always refresh from the reused WS pool (chain RPC) first, even after faucet
    BUSY/COOLDOWN. Skip only the hanging CLI `flop balance` fallback when the
    last known free is below MIN_FREE_TO_SPEND and the faucet was BUSY/COOLDOWN."""
    b = pool_balance(_addr())
    if b is not None:
        remember_balance(b)
        return b
    if not force and skip_cli_balance(claim_result):
        free, _ = last_free()
        return free
    if not force:
        free, _ = last_free()
        if free is not None and free < MIN_FREE_TO_SPEND:
            # Pool failed; do not treat a stale-low cache as final if we can still try CLI
            pass
    rc, out, _ = flop(["balance", _addr(), "--json"], timeout=CALL_TIMEOUT)
    j = parse_json(out)
    cli = int(j["free"]) / 1e18 if j and "free" in j else None
    if cli is not None:
        remember_balance(cli)
        return cli
    c, sj = jget(f"{SCAN}/api/accounts/{_addr()}", timeout=15, tries=1)
    scan = int(sj["balance"]) / 1e18 if sj and "balance" in sj else None
    if scan is not None and not (scan == 0 and (last_free()[0] or 0) > 0):
        remember_balance(scan)
        return scan
    free, _ = last_free()
    return cli if cli is not None else free

def _spath(name):
    sub = getattr(_tls, "STATE_SUB", STATE_SUB)
    if name in GLOBAL_STATE_FILES or not sub:
        return f"{STATE}/{name}"
    return f"{STATE}/{sub}/{name}"

def sload(name, default):
    p = _spath(name)
    try:
        with _state_lock:
            return json.load(open(p))
    except Exception:
        return default

def ssave(name, obj):
    p = _spath(name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with _state_lock:
        json.dump(obj, open(tmp, "w"), indent=1); os.replace(tmp, p)

def load_wallets():
    """wallets.json (repo root, git-ignored): {"wallets": [{"id","address","keystore","password_file","reserve"?}]}.
    keystore/password_file paths are relative to $FLOP_SECRETS. No file -> no wallets -> the round refuses to run."""
    try: reg = json.load(open(WALLETS_FILE))
    except FileNotFoundError: reg = sload("wallets.json", {})  # legacy location state/wallets.json
    except Exception as e:
        log("ERROR", "WALLETS_FILE_INVALID", file=WALLETS_FILE, err=type(e).__name__); return []
    ws = [w for w in (reg.get("wallets") or []) if isinstance(w, dict) and w.get("id") and not w.get("disabled")]
    out = []
    for w in ws:
        w = dict(w)
        if w.get("reserve") is not None:
            try: RESERVE[w["id"]] = float(w["reserve"])
            except Exception: pass
        for k in ("keystore", "password_file"):
            v = w.get(k) or ""
            if v and not os.path.isabs(v): w[k] = os.path.join(SEC, v)
        out.append(w)
    return out

def activate_wallet(w):
    """Switch ADDR/KS/PWF and per-wallet state. Does not print secrets."""
    global ADDR, KS, PWF, WALLET_ID, STATE_SUB
    WALLET_ID = w.get("id") or "w?"
    ADDR = w.get("address") or ""
    KS = w.get("keystore") or ""
    PWF = w.get("password_file") or w.get("password") or ""
    STATE_SUB = WALLET_ID
    _tls.WALLET_ID = WALLET_ID
    _tls.ADDR = ADDR
    _tls.KS = KS
    _tls.PWF = PWF
    _tls.STATE_SUB = STATE_SUB
    if STATE_SUB:
        os.makedirs(f"{STATE}/{STATE_SUB}", exist_ok=True)
    return bool(os.path.isfile(KS) and os.path.isfile(PWF) and ADDR)

def wallet_addr_ok():
    key = _wid()
    if key in _addr_ok:
        return _addr_ok[key]
    nodepath = npm_global() + "/@flop-labs/cli/node_modules"
    out = ""
    for _try in range(3):  # a helper timeout/crash is NOT a mismatch: retry, only a real different address counts
        rc, out, _ = _run(["node", f"{BASE}/flop_helper.cjs", "addr"], timeout=30,
                          env={**os.environ, "NODE_PATH": nodepath, "FLOP_KEYSTORE": _ks(), "FLOP_PASSWORD_FILE": _pwf()})
        out = (out or "").strip().splitlines()[-1].strip() if (out or "").strip() else ""
        if out.startswith("5"): break
        time.sleep(2)
    if not out.startswith("5"):
        _tls.addr_check_failed = True
        return False
    _tls.addr_check_failed = False
    ok = out == _addr()
    if ok:
        _addr_ok[key] = True
    return ok

def scan_link(tx): return f"{SCAN}/transactions/{tx}" if tx and tx != "-" else "-"

# ---------------------------------------------------------------- steps
def check_versions():
    got = {}
    for pkg in ("@flop-labs/cli", "@flop-labs/sdk"):
        try:
            latest = subprocess.run(["npm", "view", pkg, "version"], capture_output=True, text=True, timeout=90).stdout.strip()
            ls = subprocess.run(["npm", "ls", "-g", pkg, "--json", "--depth=0"], capture_output=True, text=True, timeout=90).stdout
            cur = (json.loads(ls).get("dependencies", {}).get(pkg, {}) or {}).get("version")
        except Exception as e:
            log("ERROR", "VERSION_CHECK_FAILED", pkg=pkg, err=type(e).__name__); continue
        if latest and ver(latest) > ver(cur) and os.environ.get("FLOP_AUTO_UPGRADE") != "1":
            log_throttled("INFO", "PKG_UPDATE_AVAILABLE", every=86400, field=pkg, installed=cur, latest=latest)
        elif latest and ver(latest) > ver(cur):  # FLOP_AUTO_UPGRADE=1: upgrade only, never downgrade
            p = subprocess.run(["npm", "i", "-g", f"{pkg}@{latest}"], capture_output=True, text=True, timeout=600)
            log("CHANGE" if p.returncode == 0 else "ERROR", "PKG_UPGRADED" if p.returncode == 0 else "PKG_UPGRADE_FAILED",
                field=pkg, old=cur, new=latest)
            if p.returncode == 0: cur = latest
        if ver(cur) < ver(FLOORS[pkg]): log("ERROR", "VERSION_BELOW_FLOOR", pkg=pkg, installed=cur, floor=FLOORS[pkg])
        got[pkg.split("/")[1]] = cur
    log_throttled("INFO", "VERSIONS", **got)

def preflight():
    """Returns (ok, faucet_status, chain_json, limits_json).
    Fast-fail (~60s): reused WS pool for genesis; do not abort the whole farm when
    the HTTP RPC is unreachable.
    Never name a local `rpc` (shadows rpc() and caused UnboundLocalError)."""
    g0 = None
    pj = rpc_pool_ask({"op": "genesis"}, timeout=CALL_TIMEOUT) or {}
    if pj.get("ok") and pj.get("genesis"):
        g0 = pj["genesis"]
    if not g0:
        g0 = rpc("chain_getBlockHash", [0])
    if g0 and g0 != GENESIS:
        log("ERROR", "GENESIS_MISMATCH", rpc_genesis=g0); return False, None, None, None
    if not g0:
        log_throttled("INFO", "RPC_UNREACHABLE", err="genesis_unconfirmed", note="not_aborting;claims_still_tried")
    chain = limits = None
    _, chain = jget(f"{FAUCET}/chain", timeout=15, tries=1)
    _, limits = jget(f"{FAUCET}/limits", timeout=15, tries=1)
    if not isinstance(chain, dict) or not chain:
        log("ERROR", "FAUCET_UNREACHABLE", note="faucet_/chain_empty;claim_skipped;spend_path_continues")
        return True, "unreachable", {}, limits or {}
    sub = chain.get("chain") if isinstance(chain.get("chain"), dict) else {}
    fg = chain.get("genesisHash") or chain.get("genesis_hash") or chain.get("genesis") or sub.get("genesisHash") or sub.get("genesis_hash")
    fnet = chain.get("network") or chain.get("networkName")
    if fnet != "testnet" or fg != GENESIS:  # strict: a faucet for another chain is never used
        log("ERROR", "FAUCET_CHAIN_MISMATCH", network=fnet, genesis=fg, keys=",".join(sorted(chain))[:120])
        return False, None, chain, limits
    chain["genesisHash"] = fg
    fs = ((limits or {}).get("faucet") or {}).get("status", "unknown")
    # Speed-fix preflight no longer runs `flop network status`, so there is no profile/rpc ns.
    # Snapshot still records faucet/chain fields; missing profile keys stay unset.
    track_changes({}, chain, limits or {})
    return True, fs, chain, limits

def track_changes(ns, chain, limits):
    fa = (limits.get("faucet") or {}); ag = fa.get("agent") or {}
    snap = {
        "chain.network": chain.get("network"), "chain.genesis": chain.get("genesisHash"), "chain.rpc": chain.get("rpc"),
        "chain.bot_did": (chain.get("technocoreBot") or {}).get("did"), "chain.room": (chain.get("technocoreBot") or {}).get("room"),
        "faucet.status": fa.get("status"), "agent.grantFlop": ag.get("grantFlop"), "agent.claimPath": ag.get("claimPath"),
        "agent.rolling24HourCapFlop": ag.get("rolling24HourCapFlop"), "agent.cooldownSeconds": ag.get("cooldownSeconds"),
        "agent.rolloverRequiresSpend": ag.get("rolloverRequiresSpend"), "anonymous.grantFlop": (fa.get("anonymous") or {}).get("grantFlop"),
    }
    # Only record profile/rpc fields when preflight actually collected them (empty ns must not zero old values).
    if ns:
        snap["profile.gateway"] = ns.get("gateway")
        snap["profile.status"] = ns.get("profile_status")
        snap["rpc.spec_version"] = (ns.get("rpc") or {}).get("spec_version")
    old = sload("snapshot.json", None)
    if old is None:
        log("INFO", "SNAPSHOT_INIT", **{k.replace(".", "_"): v for k, v in snap.items()})
    else:
        for k, v in snap.items():
            if old.get(k) != v: log("CHANGE", "FIELD_CHANGED", field=k, old=old.get(k), new=v)
        snap = {**old, **snap}
    ssave("snapshot.json", snap)
    # scoring indicators in live JSON
    blob = json.dumps([chain, limits])
    hits = sorted(set(re.findall(r'"([^"]*(?:scor|phase|activation|points|epoch_reward)[^"]*)"', blob, re.I)))
    # scoring indicators in official pages
    for name, url in (("llms", "https://flop.network/llms.txt"), ("testnet_page", "https://flop.finance/testnet/"), ("docs", "https://docs.flop.network/")):
        c, body = http(url, timeout=30, tries=2)
        if c != 200: continue
        text = re.sub(r"<[^>]+>", " ", body)
        lines = sorted(set(l.strip() for l in re.split(r"[\n.]", text) if re.search(r"scor|activation|points|airdrop|voucher|start.?block", l, re.I)))
        h = hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]
        key = f"scoring_hash.{name}"; prev = sload("scoring.json", {})
        if prev.get(key) != h:
            log("SCORING" if key in prev else "INFO", "SCORING_TEXT_CHANGED" if key in prev else "SCORING_BASELINE",
                source=url, hash=h, snippet=" | ".join(lines)[:280])
            prev[key] = h; ssave("scoring.json", prev)
    if hits:
        prev = sload("scoring.json", {}); hk = ",".join(hits)
        if prev.get("json_keys") != hk:
            log("SCORING", "SCORING_FIELD_IN_FAUCET_JSON", keys=hk); prev["json_keys"] = hk; ssave("scoring.json", prev)

def interpret_claim(resp):
    """-> (state, info) state in OK|PENDING|INCLUDED|ALREADY|BUSY|RATE_LIMIT|SPEND_MISSING|ERROR|NET"""
    if "error" in resp and "http" not in resp: return "ERROR", {"reason": resp["error"]}
    if resp.get("http", 0) == 0: return "NET", {"reason": resp.get("body", "")[:60]}
    if resp.get("http") == 429:
        ra = resp.get("retryAfter"); raw = str(resp.get("body", "") or "")
        b = None
        try: b = json.loads(raw)
        except Exception: pass
        if isinstance(b, dict) and (b.get("reason") or b.get("action")):
            ra = b.get("retryAfterSeconds") or ra   # a structured faucet answer: handled below like any other reply
        else:
            err = (str(b.get("error", "")) if isinstance(b, dict) else raw).strip().replace("\n", " ")[:120]
            el = err.lower()
            if "spend" in el:
                return "SPEND_MISSING", {"reason": "agent_spend_missing", "err": err}
            if "funded recently" in el or "address" in el or "daily" in el or "rolling" in el:
                return "ALREADY", {"reason": "address_cooldown", "retry_after": ra, "err": err}
            return "RATE_LIMIT", {"reason": "HTTP429_NONJSON", "retry_after": ra, "err": err}
    try: b = json.loads(resp["body"])
    except Exception: return "ERROR", {"reason": f"HTTP{resp['http']}_NONJSON"}
    if b.get("success"):
        st = b.get("status", "")
        return ("OK" if st == "finalized" else "INCLUDED"), {"tx": b.get("txHash"), "amount": b.get("amount"), "tier": b.get("tier"), "fstatus": st}
    reason = b.get("reason", "unknown"); act = b.get("action", "")
    err = str(b.get("error", "") or "")
    info = {"reason": reason, "action": act, "retry_after": b.get("retryAfterSeconds"), "err": err[:120]}
    if reason == "grant_pending": return "PENDING", info
    if reason == "agent_spend_missing": return "SPEND_MISSING", info
    if reason in ("faucet_busy", "busy") or re.search(r"\bbusy\b", reason + " " + err, re.I):
        return "BUSY", info
    if act == "retry_later" or reason in ("cooldown", "daily_cap_reached", "agent_cooldown", "rolling_cap"):
        return "ALREADY", info
    return "ERROR", info

def room_claim(chain, day):
    room = (chain.get("technocoreBot") or {}).get("room"); bot = (chain.get("technocoreBot") or {}).get("did")
    if not room or not bot: return None
    _, j0 = jget(f"{TECHNO}/r/{room}?limit=1&format=json"); since = (j0 or {}).get("last_seq", 0)
    nonce = str(int(time.time() * 1000))
    r = helper("room-claim", room, nonce)
    if r.get("http") != 200:
        log("INFO", "ROOM_POST_FAILED", room=room, http=r.get("http"), err=r.get("error")); return None
    deadline = time.time() + 90
    while time.time() < deadline:
        _, j = jget(f"{TECHNO}/r/{room}?since={since}&wait=10&format=json", timeout=20, tries=1)
        for m in (j or {}).get("messages", []):
            since = max(since, m.get("seq", since))
            if m.get("from") == bot and _addr() in m.get("text", ""):
                tx = re.search(r"0x[0-9a-fA-F]{64}", m["text"])
                log("INFO", "ROOM_BOT_REPLY", room=room, text=m["text"][:200])
                if tx: return tx.group(0)
                return "REFUSED"
    log("INFO", "ROOM_NO_BOT_REPLY", room=room, room_nonce=nonce)
    return None

def cooldown_until():
    return float(sload("faucet_cooldown.json", {}).get("until") or 0)

def set_cooldown(retry_after, reason):
    if retry_after is None: return
    try: ra = int(retry_after)
    except Exception: return
    if ra < 0: return
    ssave("faucet_cooldown.json", {"until": time.time() + ra, "reason": reason, "retry_after": ra, "set_at": time.time()})

def ip_cooldown_load():
    try: return json.load(open(os.path.join(STATE, "faucet_ip_cooldown.json")))
    except Exception: return {}

def set_ip_cooldown(retry_after, reason):
    """The faucet (or Cloudflare) asked this IP to wait: remember it for every wallet and stop asking until then."""
    if retry_after is None: return
    try: ra = int(retry_after)
    except Exception: return
    if ra <= 0: return
    tmp = os.path.join(STATE, "faucet_ip_cooldown.json.tmp")
    with open(tmp, "w") as f: json.dump({"until": time.time() + ra, "reason": reason, "retry_after": ra, "set_at": time.time()}, f, indent=1)
    os.replace(tmp, os.path.join(STATE, "faucet_ip_cooldown.json"))

def cooldown_ip_active():
    return time.time() < float(ip_cooldown_load().get("until") or 0)

def record_claim(st, tx, via, amount):
    rec = {"tx": tx, "via": via, "amount": amount, "at": time.time()}
    st.setdefault("claims", []).append(rec)
    st.update(status="OK", tx=tx, via=via, amount=amount)
    st.pop("nonce", None)
    return st

def claim(chain, faucet_status, tries=None):
    """Try a faucet claim every run. No once-per-JST-day gate. Reuses an in-flight nonce
    (timeout reconcile); uses a fresh nonce after busy/refusal. Respects official retry_after."""
    day = jst_date(); st = sload(f"claim-{day}.json", {})
    until = cooldown_until()
    if time.time() < until and not st.get("nonce"):
        log_throttled("INFO", "FAUCET_COOLDOWN", remaining_s=int(until - time.time()),
            reason=sload("faucet_cooldown.json", {}).get("reason")); return "COOLDOWN", st
    ipc = ip_cooldown_load(); ip_until = float(ipc.get("until") or 0)
    if time.time() < ip_until and not st.get("nonce"):
        log_throttled("INFO", "FAUCET_COOLDOWN", remaining_s=int(ip_until - time.time()),
            reason=ipc.get("reason") or "ip_cooldown"); return "COOLDOWN", st
    if not st.get("nonce") and faucet_status not in ("open", "unknown", None):
        log_throttled("INFO", f"FAUCET_{str(faucet_status).upper()}", note="faucet_not_open_will_retry_next_heartbeat"); return "SKIP", st
    if DRY:
        log("INFO", "CLAIM_DRYRUN", note="dry_run_no_claim_signed"); return "SKIP", st
    # (b) direct signed agent claim; nonce persisted BEFORE sending so a timeout can be reconciled
    if not st.get("nonce"):
        st["nonce"] = str(int(time.time() * 1000)); ssave(f"claim-{day}.json", st)
    tries = tries or CLAIM_TRIES
    _tls.claim_tries = 0; _tls.claim_busy = 0
    rl_hits = 0
    attempt = 0
    while attempt < tries:  # busy -> fresh nonce + short jitter; 429 -> reuse nonce + backoff; official cooldown respected above
        _tls.claim_tries += 1
        resp = helper("agent-claim", GENESIS, st["nonce"], timeout=CALL_TIMEOUT)
        state, info = interpret_claim(resp)
        if state in ("OK", "INCLUDED"):
            st.update(tx=info["tx"], amount=info.get("amount"), via="agent-claims", fstatus=info.get("fstatus"))
            if state == "OK":
                record_claim(st, info["tx"], "agent-claims", info.get("amount"))
                ssave(f"claim-{day}.json", st); ssave("faucet_cooldown.json", {}); return "NEW", st
            ssave(f"claim-{day}.json", st); time.sleep(5); attempt += 1; continue  # reconcile same nonce until finalized
        if state == "PENDING" or state == "NET":
            if state == "NET":
                log_throttled("INFO", "CLAIM_TIMEOUT", nonce=st["nonce"])
            time.sleep(min(int(info.get("retry_after") or 2), 5)); attempt += 1; continue
        if state == "RATE_LIMIT":  # HTTP 429: too many requests from this IP. Keep the SAME nonce (no second claim is ever signed).
            rl_hits += 1
            try: ra = int(info.get("retry_after")) if info.get("retry_after") is not None else None
            except Exception: ra = None
            if ra and ra > 60:  # a long official wait (e.g. Cloudflare 1015): remember it for this whole IP and stop asking
                set_ip_cooldown(min(ra + 10, 7200), "ip_rate_limit")
                log("ERROR", "CLAIM_RATE_LIMITED", retry_after_s=ra, err=info.get("err"), note="ip_cooldown_set;same_nonce_kept")
                ssave(f"claim-{day}.json", st); return "RATE_LIMIT", st
            if rl_hits <= 2:
                time.sleep(min(ra, 30) if ra else random.uniform(15.0, 22.0)); continue  # same nonce; does not use the attempt budget
            log("ERROR", "CLAIM_RATE_LIMITED", retry_after_s=ra, err=info.get("err"), note="same_nonce_kept;retry_next_round")
            ssave(f"claim-{day}.json", st); return "RATE_LIMIT", st
        if state == "BUSY":
            log_throttled("INFO", "FAUCET_BUSY", retry_after_s=info.get("retry_after"), err=info.get("err"),
                note="fresh_nonce_next_attempt")
            # Queue-full busy is not a personal cooldown; retry every 10-min run. Only honor official retry_after.
            _tls.claim_busy += 1
            st.pop("nonce", None); ssave(f"claim-{day}.json", st)
            if info.get("retry_after"):  # an official wait: honour it and stop
                set_cooldown(info.get("retry_after"), "busy"); return "BUSY", st
            if attempt + 1 < tries:  # the attempt never reached the faucet, so a fresh nonce is safe (no pending claim exists)
                time.sleep(random.uniform(22.0, 26.0))  # polite: the faucet is a shared, paced queue
                st["nonce"] = str(int(time.time() * 1000)); ssave(f"claim-{day}.json", st)
                attempt += 1; continue
            return "BUSY", st
        if state == "ALREADY":
            log("ALREADY_CLAIMED", info["reason"], retry_after_s=info.get("retry_after"), err=info.get("err"))
            set_cooldown(info.get("retry_after"), info.get("reason"))
            st.pop("nonce", None); ssave(f"claim-{day}.json", st); return "ALREADY", st
        if state == "SPEND_MISSING":
            log("ERROR", "SPEND_MISSING", err=info.get("err"), note="previous_grant_must_be_spent_in_finalized_channel")
            st.pop("nonce", None); ssave(f"claim-{day}.json", st); return "REFUSED", st
        # helper broken -> (c) CLI fallback (same wallet; official faucet still enforces its own cooldown/cap)
        if info.get("reason", "").startswith("HELPER"):
            rc, out, err = flop(["faucet", "request", "--json"], timeout=CALL_TIMEOUT, keystore=True)
            j = parse_json(out) or {}
            tx = j.get("txHash") or j.get("tx_hash")
            if rc == 0 and tx:
                record_claim(st, tx, "cli", j.get("amount")); ssave(f"claim-{day}.json", st); return "NEW", st
            log("ERROR", "CLI_FAUCET_FAILED", err=(err or out)[-200:]); return "REFUSED", st
        log("ERROR", f"CLAIM_{info.get('reason','unknown')}", err=info.get("err")); st.pop("nonce", None)
        ssave(f"claim-{day}.json", st); return "REFUSED", st
    log("PENDING", "CLAIM_PENDING", nonce=st.get("nonce"), tx=st.get("tx"), note="same_nonce_reconciled_next_heartbeat")
    return "PENDING", st


# ------------------------------------------------------------ miners (auto pick + failover)
_rank_lock = threading.Lock()
_RANK = {"at": 0, "list": []}

def load_miners():
    try: ms = json.load(open(f"{BASE}/miners.json")).get("miners", [])
    except Exception: ms = []
    return [m for m in ms if m.get("address") and str(m.get("endpoint", "")).startswith("https://") and not m.get("banned")]

def health_load():
    h = sload("miner_health.json", {})
    if not h.get("seeded_from_log"):
        try:
            for line in open(LOG):
                mm = re.search(r"miner=(5\w+)", line)
                if not mm: continue
                e = h.setdefault(mm.group(1), {})
                if " code=SETTLED " in line: e["settled"] = e.get("settled", 0) + 1
                elif " code=DIRECT_SESSION_FAILED " in line: e["failed"] = e.get("failed", 0) + 1
                elif " code=CHEAP_SESSION_DONE " in line:
                    if re.search(r"settle_tx=0x", line): e["settled"] = e.get("settled", 0) + 1
                    else: e["failed"] = e.get("failed", 0) + 1
        except Exception: pass
        h["seeded_from_log"] = True
    for m in load_miners():
        e = h.setdefault(m["address"], {})
        if not e.get("seeded_from_miners_json"):
            sd = m.get("seed") or {}
            e["settled"] = max(e.get("settled", 0), int(sd.get("settled", 0)))
            e["failed"] = max(e.get("failed", 0), int(sd.get("failed", 0)))
            e["seeded_from_miners_json"] = True
    ssave("miner_health.json", h)
    return h

def miner_note(addr, ok, fault="unknown"):
    """Record a session result. fault: miner|rpc|unknown. Cooling-off grows with consecutive faults."""
    h = health_load(); e = h.setdefault(addr, {})
    if ok:
        e["settled"] = e.get("settled", 0) + 1; e["consec_fail"] = 0; e["bad_until"] = 0; e["last_ok"] = time.time()
    else:
        e["failed"] = e.get("failed", 0) + (0 if fault == "rpc" else 1)
        if fault != "rpc":
            c = e.get("consec_fail", 0) + 1; e["consec_fail"] = c
            base = 7200 if fault == "miner" else 1800
            e["bad_until"] = time.time() + min(base * (2 ** (c - 1)), 12 * 3600)
        e["last_fail"] = time.time()
    ssave("miner_health.json", h)

def rank_miners(force=False):
    """Probe every miner in miners.json (POST /session/info-proof) and order them: ready first, not cooling,
    cheapest escrow first, then best settle rate. A miner with >=2 tries and <50% settle rate is demoted below the rest."""
    with _rank_lock:
        if not force and _RANK["list"] and time.time() - _RANK["at"] < 900:
            return _RANK["list"]
        ms = load_miners(); h = health_load()
        pin = os.environ.get("FLOP_PIN_MINER", "").strip().lower()
        def probe(m):
            r = dict(m); r["ready"] = miner_ready(m["endpoint"])
            e = h.get(m["address"], {}); n = e.get("settled", 0) + e.get("failed", 0)
            r["settled"] = e.get("settled", 0); r["failed"] = e.get("failed", 0)
            r["rate"] = (e.get("settled", 0) / n) if n else 0.5
            r["cooling"] = float(e.get("bad_until") or 0) > time.time()
            r["escrow"] = float(m.get("max_flop") or 0.5)
            r["weak"] = n >= 2 and r["rate"] < 0.5
            return r
        with ThreadPoolExecutor(max_workers=max(1, len(ms))) as ex:
            out = list(ex.map(probe, ms))
        out.sort(key=lambda r: (0 if (pin and r["name"].lower() == pin) else 1, not r["ready"], r["cooling"], r["weak"], r["escrow"], -r["rate"], r["name"]))
        _RANK["list"] = out; _RANK["at"] = time.time()
        ssave("miner_rank.json", {"at": time.time(), "order": [{k: r[k] for k in ("name", "address", "ready", "cooling", "escrow", "rate", "settled", "failed", "weak")} | {"over_cap": r["escrow"] > MAX_ESCROW} for r in out]})
        log_fleet("INFO", "MINER_PICK", order=">".join(f"{r['name']}({'ready' if r['ready'] else 'down'}{',cooling' if r['cooling'] else ''}{',over_cap' if r['escrow'] > MAX_ESCROW else ''},{r['escrow']:g}FLOP,{r['settled']}ok/{r['failed']}bad)" for r in out) or "none")
        return out

def classify_failure(text, channel):
    t = (text or "").lower()
    miner_words = ("expire", "refund", "no ack", "noack", "no-ack", "not ready", "503", "502", "504", "unreachable", "offline", "rejected", "refused", "never acknowledged", "pendingack")
    rpc_words = ("no response received", "timeout", "timed out", "disconnected", "econnreset", "websocket", "abnormal closure", "rpc")
    if any(w in t for w in miner_words): return "miner"
    if any(w in t for w in rpc_words): return "rpc"
    return "unknown"

def discover_miner():
    conf = f"{BASE}/miner.conf"
    if os.path.exists(conf):
        kv = dict(l.strip().split("=", 1) for l in open(conf) if "=" in l and not l.startswith("#"))
        if kv.get("MINER") and kv.get("MODEL") and kv.get("ENDPOINT", "").startswith("https://"):
            return kv["MINER"], kv["MODEL"], kv["ENDPOINT"].rstrip("/"), "miner.conf", kv
    _, ms = jget(f"{SCAN}/api/miners?limit=100")
    for m in (ms or {}).get("data", []):
        s = json.dumps(m)
        ep = re.search(r'"(https://[^"]+)"', s)
        if ep and m.get("isActive") is not False and not re.search(r"flopscan|github|huggingface", ep.group(1)):
            models = re.findall(r'"(Qwen/[^"]+)"', s)
            return m["address"], (models[0] if models else "Qwen/Qwen3-4B"), ep.group(1), "flopscan", {}
    return None


def remember_channel(cid):
    if not cid or not re.fullmatch(r"0x[0-9a-fA-F]{64}", cid):
        return
    k = sload("known_channels.json", {"ids": []})
    ids = list(k.get("ids") or [])
    if cid not in ids:
        ids.append(cid)
        ssave("known_channels.json", {"ids": ids})


def list_own_channels():
    """Query known channel IDs via storage. The CLI `channel list` does
    computeChannel.channels.entries() over the whole network map and routinely
    times out on this RPC."""
    k = sload("known_channels.json", {"ids": []})
    ids = list(k.get("ids") or [])
    for s in (sload("spends.json", {}).get("sessions") or []):
        c = s.get("channel")
        if c and c not in ids:
            ids.append(c)
    if ids != (k.get("ids") or []) or not os.path.exists(_spath("known_channels.json")):
        # always materialise the per-wallet file: channel_query.mjs crashes (ENOENT) on a fresh wallet without it,
        # which logged CHANNEL_LIST_FAILED and blocked every spend for those wallets
        ssave("known_channels.json", {"ids": ids})
    env = {**os.environ, "FLOP_GLOBAL": npm_global()}
    rc, out, _ = _run(["node", f"{BASE}/channel_query.mjs", _addr(), _spath("known_channels.json")],
                      timeout=CALL_TIMEOUT, env=env)
    j = parse_json((out or "").strip().splitlines()[-1] if (out or "").strip() else "") or ({"ok": False, "code": "TIMEOUT"} if rc == 124 else {})
    if j.get("ok") and isinstance(j.get("channels"), list):
        for c in j["channels"]:
            remember_channel(c.get("channel_id"))
        return j
    return None

def miner_ready(endpoint, timeout=25):
    """POST a fresh challenge to <endpoint>/session/info-proof; True only when the miner reports ready."""
    for _ in range(2):
        c, j = jget(f"{endpoint}/session/info-proof", data={"challenge": os.urandom(32).hex()}, timeout=timeout, tries=1)
        if isinstance(j, dict):
            return j.get("ready") is True
    return False

def tx_finalized(tx):
    """flopscan tx -> block -> compare with finalized head. Returns (yes|no|unknown, block_number)."""
    _, t = jget(f"{SCAN}/api/transactions/{tx}")
    if not t or not t.get("blockHash") or t.get("success") is False: return ("failed" if t and t.get("success") is False else "unknown"), None
    h = rpc("chain_getHeader", [t["blockHash"]]); fh = rpc("chain_getHeader", [rpc("chain_getFinalizedHead")])
    if not h or not fh: return "unknown", None
    n = int(h["number"], 16); return ("yes" if int(fh["number"], 16) >= n else "no"), n

def inference_status():
    _, gm = jget("https://gateway.testnet.flop.network/v1/models")
    gmodels = [m.get("id") for m in (gm or {}).get("data", []) or [] if m.get("id")]
    rc, out, _ = flop(["miner", "skus", "--json"], timeout=CALL_TIMEOUT); skus = (parse_json(out) or {}).get("skus", []) or []
    miner = discover_miner()
    live = bool(gmodels or skus or miner)
    prev = sload("inference.json", {})
    if live != prev.get("live", False):
        log("CHANGE", "INFERENCE_LIVE" if live else "INFERENCE_GONE", gateway_models=",".join(gmodels) or 0,
            skus=len(skus), miner_endpoint=(miner[0] if miner else "-"))
    ssave("inference.json", {"live": live, "gateway_models": gmodels, "skus": len(skus)})
    return live, gmodels, miner

def record_spend(rec, settled, cap, day):
    hist = sload("spends.json", {"sessions": []})
    hist.setdefault("sessions", []).append({
        "day": day, "at": time.time(), "path": rec.get("path"), "channel": rec.get("channel"),
        "tx": rec.get("tx"), "settled": settled, "spent_flop": cap, "miner": rec.get("miner"),
    })
    ssave("spends.json", hist)

def spend(st, day, claim_result=None):
    """Open ONE paid session on the best available miner (auto-picked, with failover). Returns
    SETTLED | NOT_FINAL | LOW | NO_MINER | BLOCKED | FAILED | DRY. Never refunds, never transfers between wallets."""
    bal = balance(claim_result=claim_result)
    if bal is None: bal = 0
    reserve = reserve_for()
    ranked = rank_miners()
    usable = [m for m in ranked if m["ready"] and not m["cooling"] and m["escrow"] <= MAX_ESCROW]
    if not usable:
        log_throttled("PENDING", "NO_MINER_READY", tried=",".join(f"{m['name']}({'over_escrow_cap' if m['escrow'] > MAX_ESCROW else 'cooling' if m['cooling'] else 'ready' if m['ready'] else 'down'})" for m in ranked) or "none", note="no_cheap_miner_ready;escrow_cap=%g;retry_next_round" % MAX_ESCROW); return "NO_MINER"
    afford = [m for m in usable if bal >= m["escrow"] + reserve + FEE_MARGIN]
    if not afford:
        need = min(m["escrow"] for m in usable) + reserve + FEE_MARGIN
        log_throttled("INFO", "SPEND_SKIPPED_LOW_BALANCE", balance=bal, need=round(need, 4), reserve=reserve); return "LOW"
    bo = sload("spend_backoff.json", {})
    if time.time() < float(bo.get("until") or 0):
        log_throttled("INFO", "SPEND_BACKOFF", remaining_s=int(float(bo["until"]) - time.time()), last_channel=bo.get("channel"), reason=bo.get("reason")); return "BLOCKED"
    listed = list_own_channels()
    chans = None if not listed else listed.get("channels")
    fin_n = int(listed.get("finalized") or 0) if listed else 0
    if not fin_n:
        head = rpc("chain_getHeader", [rpc("chain_getFinalizedHead")]) or {}
        fin_n = int(head.get("number", "0x0"), 16)
    def is_live(c):  # not closed AND (awaiting ack OR still within its lifetime)
        stj = json.dumps(c.get("state")).lower()
        if "closed" in stj: return False
        if "pendingack" in stj.replace("_", ""): return True
        return fin_n == 0 or int(c.get("openedAt", 0)) + int((c.get("sla") or {}).get("maxDuration", 0)) >= fin_n
    if chans is None:
        log_throttled("PENDING", "CHANNEL_LIST_FAILED", note="not_opening_another;will_retry_next_run"); return "BLOCKED"
    if any(is_live(c) for c in chans):
        log_throttled("PENDING", "CHANNEL_UNRESOLVED", note="an_own_channel_is_within_lifetime;not_opening_another"); return "BLOCKED"
    stale = [c.get("channel_id") for c in chans if "closed" not in json.dumps(c.get("state")).lower()]
    if stale:
        log_throttled("PENDING", "CHANNEL_EXPIRED_UNRESOLVED", channels=",".join(stale)[:200], balance=bal, note="old_channel_expired_not_closed_yet;escrow_comes_back_after_expiry_refund")
    rec = None; cap = 0
    for mi in afford:
        if re.search(r"localhost|127\.0\.0\.1|devnet", mi["endpoint"]): log("ERROR", "ENDPOINT_REJECTED", endpoint=mi["endpoint"]); continue
        if mi["address"] in DEV_ACCOUNTS or mi["address"] == _addr(): log("ERROR", "MINER_REJECTED", miner=mi["address"], note="dev_or_own_account"); continue
        if not miner_ready(mi["endpoint"]):  # fresh re-check right before spending
            log_throttled("PENDING", "MINER_NOT_READY", miner=mi["name"], endpoint=mi["endpoint"], note="info-proof_ready_false;no_channel_opened;trying_next_miner")
            mi["ready"] = False; continue
        cap = mi["escrow"]
        if DRY:
            log("INFO", "SESSION_DRYRUN", miner=mi["name"], escrow=cap, balance=bal, reserve=reserve); return "DRY"
        via = mi.get("via", "auto"); dur = str(mi.get("max_duration", 1200)); toks = str(mi.get("max_tokens", 64))
        log("INFO", "SESSION_START", miner=mi["name"], model=mi["model"], escrow=cap, balance=bal, reserve=reserve)
        rc, out, err = flop(["session", "run", "--miner", mi["address"], "--model", mi["model"], "--prompt", "Say hello in one short sentence.", "--max-flop", f"{cap:g}",
                             "--max-tokens", toks, "--max-duration", dur, "--via", via, "--endpoint", mi["endpoint"], "--json"], timeout=1800, keystore=True)
        j = parse_json(out) or {}
        sett = j.get("settlement") or {}
        tx = j.get("settleTx") or j.get("settle_tx") or sett.get("txHash")
        if rc == 0 and tx:
            rec = dict(path="direct", miner=mi["address"], model=mi["model"], tx=tx, channel=j.get("channelId") or j.get("channel"),
                       miner_paid=sett.get("minerPaid") or j.get("minerPaid") or (f"{cap:g}" if j.get("cooperative") else None),
                       verified_turns=j.get("verified_turns"), cooperative=j.get("cooperative"), miner_name=mi["name"])
            remember_channel(rec.get("channel"))
            break
        ts = int(time.time())
        open(f"{BASE}/logs/session-{ts}.out", "w").write(out or ""); open(f"{BASE}/logs/session-{ts}.err", "w").write(err or "")
        mch = re.search(r'"channel"\s*:\s*"(0x[0-9a-fA-F]{64})"', (out or "") + (err or ""))
        if mch: remember_channel(mch.group(1))
        fault = classify_failure((err or "") + (out or ""), mch.group(1) if mch else None)
        miner_note(mi["address"], False, fault); _RANK["at"] = 0  # re-probe/re-rank next time
        wait = 600
        ssave("spend_backoff.json", {"until": time.time() + wait, "fails": int(bo.get("fails") or 0) + 1, "channel": mch.group(1) if mch else None,
                                    "reason": f"direct_session_failed:{fault}", "log": f"session-{ts}"})
        log("ERROR", "DIRECT_SESSION_FAILED", miner=mi["address"], miner_name=mi["name"], endpoint_src="miners.json", channel=(mch.group(1) if mch else "-"),
            fault=fault, backoff_s=wait, saved=f"logs/session-{ts}", err=(err or out)[-200:],
            note="miner_marked_cooling_next_session_uses_next_miner;no_refund_by_script")
        return "FAILED"  # an unresolved channel may now exist; the guard above stops a second one until it is closed/expired
    if rec is None:
        return "NO_MINER"
    fin, blk = "unknown", None
    for _ in range(10):
        fin, blk = tx_finalized(rec["tx"])
        if fin in ("yes", "failed"): break
        time.sleep(20)
    cstate = "-"
    if rec.get("channel"):
        remember_channel(rec["channel"])
        listed2 = list_own_channels() or {}
        cstate = next((json.dumps(c.get("state")).replace(" ", "") for c in listed2.get("channels", []) if rec["channel"] in json.dumps(c)), "unknown")
    if fin == "unknown" and str(cstate).lower().find("closed") >= 0 and (rec.get("verified_turns") or 0) >= 1:
        fin = "yes_channel_closed"  # flopscan API down; finalized channel storage shows Closed
    settled = "yes" if fin.startswith("yes") and (rec.get("miner_paid") or rec.get("verified_turns") or rec["path"] == "wallet_htlc") else "no"
    record_spend(rec, settled, cap, day)
    if settled == "yes": ssave("spend_backoff.json", {})
    # Keep last result on the claim file for the log-check routine, but never use spent= as a once-a-day gate
    if st.get("day") and st.get("day") != "legacy":
        cur = sload(f"claim-{st.get('day', day)}.json", st)
        cur.setdefault("spends", []).append({"tx": rec.get("tx"), "channel": rec.get("channel"), "settled": settled, "at": time.time()})
        cur.update(spend=rec, settled=settled); ssave(f"claim-{st.get('day', day)}.json", cur)
    miner_note(rec.get("miner"), settled == "yes", "unknown")
    log("SPEND" if settled == "yes" else "PENDING", "SETTLED" if settled == "yes" else "SPEND_NOT_FINAL", path=rec["path"],
        model=rec.get("model"), miner=rec.get("miner"), miner_name=rec.get("miner_name"), spent_flop=cap, miner_paid=rec.get("miner_paid"), channel=rec.get("channel"),
        channel_state=cstate, settle_tx=rec["tx"], block=blk, finalized=fin, settled=settled, link=scan_link(rec["tx"]), balance=balance())
    return "SETTLED" if settled == "yes" else "NOT_FINAL"

def finalize_posted():
    listed = list_own_channels() or {}
    for c in listed.get("channels", []):
        if re.search(r"settlement.?posted|force", json.dumps(c), re.I):
            cid = c.get("channel_id") or c.get("id") or c.get("channelId")
            rc, o, e = flop(["channel", "finalize", str(cid), "--json"], timeout=CALL_TIMEOUT, keystore=True)
            log("SPEND" if rc == 0 else "INFO", "CHANNEL_FINALIZED" if rc == 0 else "CHANNEL_FINALIZE_NOT_YET", channel=cid, err=(e or "")[-120:])

def claim_only(w, fs, chain, day, tries=None):
    """Faucet attempt for one wallet. Safe to run concurrently (per-wallet TLS + state)."""
    if not activate_wallet(w):
        log("ERROR", "KEY_MISSING", note="refusing_this_wallet;never_generates_a_new_wallet")
        return w, "KEY_MISSING", None
    if not wallet_addr_ok():
        if getattr(_tls, "addr_check_failed", False):
            log("ERROR", "KEY_CHECK_FAILED", note="signing_helper_gave_no_address;skipping_this_wallet_this_round;will_retry")
            return w, "KEY_CHECK_FAILED", None
        log("ERROR", "KEY_ADDRESS_MISMATCH", note="refusing_this_wallet")
        return w, "ADDR_MISMATCH", None
    result, st = claim(chain, fs, tries=tries)
    st["day"] = st.get("day", day)
    st["last_result"] = result; ssave(f"claim-{day}.json", st)
    if getattr(_tls, "claim_tries", 0):
        log("INFO", "FAUCET_ROUND", tries=_tls.claim_tries, busy=getattr(_tls, "claim_busy", 0), result=result)
        _tls.claim_tries = 0
    if result == "NEW":
        bal = balance(force=True, claim_result=result)
        log("OK", "CLAIMED", via=st.get("via"), claim_flop=st.get("amount"), claim_tx=st.get("tx"),
            link=scan_link(st.get("tx")), nonce=st.get("nonce"), balance=bal)
    return w, result, st

def wallet_heartbeat(w, fs, day, result):
    if not activate_wallet(w):
        return result, None
    s_ = sload(f"claim-{day}.json", {})
    sessions = sload("spends.json", {}).get("sessions") or []
    today_s = [x for x in sessions if x.get("day") == day]
    cd = cooldown_until()
    bal = balance(claim_result=None)
    log_throttled("INFO", "HEARTBEAT", faucet_status=fs, claimed_today=("yes" if s_.get("status") == "OK" else "no"),
        claims_today=len(s_.get("claims") or []), sessions_today=len(today_s),
        settled_today=sum(1 for x in today_s if x.get("settled") == "yes"),
        cooldown_s=(max(0, int(cd - time.time())) if cd else 0), balance=bal)
    return result, bal

# ------------------------------------------------------------ vouchers
def fetch_vouchers(addr):
    """Flopscan /api/accounts/<addr>/vouchers -> (total_units_in_FLOP_scale_float, mints) or (None, None)."""
    for _ in range(2):
        try:
            req = urllib.request.Request(f"{SCAN}/api/accounts/{addr}/vouchers", headers={"user-agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                j = json.loads(r.read().decode())
            streams = j.get("streams") or []
            return sum(int(x.get("totalUnits") or 0) for x in streams) / 1e18, sum(int(x.get("mints") or 0) for x in streams)
        except Exception:
            time.sleep(1)
    return None, None

def track_vouchers(wallets):
    prev = sload("vouchers.json", {})
    cur = {}; mints_by = {}; fleet = 0.0
    for w in wallets:
        u, m = fetch_vouchers(w.get("address"))
        if u is None:
            u = (prev.get("wallets") or {}).get(w.get("id")); m = (prev.get("mints") or {}).get(w.get("id"))
            if u is None: continue
        cur[w["id"]] = u; mints_by[w["id"]] = m; fleet += u
        if not activate_wallet(w): continue
        old = (prev.get("wallets") or {}).get(w["id"])
        if old is not None and u > old + 1e-12:
            log("OK", "VOUCHER_GAIN", gained=round(u - old, 4), total=round(u, 4), mints=m)
        log_throttled("INFO", "VOUCHERS", every=1800, units=round(u, 4), mints=m)
    ssave("vouchers.json", {"at": time.time(), "wallets": cur, "fleet": fleet,
                            "mints": mints_by})
    _tls.WALLET_ID = "fleet"
    log_throttled("INFO", "VOUCHERS_FLEET", every=1800, units=round(fleet, 4), wallets=len(cur))
    return fleet

def run_round(wallets, fs, chain, day, claims):
    """Spend loop: one session at a time, round-robin across wallets (just-granted wallets first), up to
    MAX_SESSIONS_PER_ROUND each, stopping a wallet as soon as it is low / blocked / failed. Between sessions,
    wallets that were still BUSY at the faucet get another quick claim sweep. Returns {wid: result}."""
    t_start = time.time(); done = {}; dead = set(); last_sweep = time.time()
    result = {w["id"]: (claims.get(w["id"]) or (None, "ERROR", None))[1] for w in wallets}
    for w in wallets:
        if result[w["id"]] in ("KEY_MISSING", "ADDR_MISMATCH", "KEY_CHECK_FAILED", "ERROR"): dead.add(w["id"])
    order = sorted(wallets, key=lambda w: 0 if result[w["id"]] == "NEW" else 1)
    progress = True
    while progress and time.time() - t_start < ROUND_BUDGET_S:
        progress = False
        for w in order:
            wid = w["id"]
            if wid in dead or done.get(wid, 0) >= MAX_SESSIONS_PER_ROUND: continue
            if time.time() - t_start >= ROUND_BUDGET_S: break
            if not activate_wallet(w): dead.add(wid); continue
            res = spend({"day": day}, day, claim_result=result[wid])
            if res in ("SETTLED", "NOT_FINAL"):
                done[wid] = done.get(wid, 0) + 1; progress = True
                if res == "SETTLED": finalize_posted()
                else: dead.add(wid)
            else:
                dead.add(wid)
            # keep hunting the faucet for wallets that are still waiting (never while a claim is pending: claim() reuses the nonce)
            waiting = [x for x in wallets if result.get(x["id"]) == "BUSY"]
            if waiting and time.time() - last_sweep >= 60 and not DRY:
                last_sweep = time.time()
                for idx_w, x in enumerate(waiting):
                    if idx_w > 0: time.sleep(random.uniform(22.0, 26.0))
                    try: x, r_, _st = claim_only(x, fs, chain, day, 2)
                    except Exception as e:
                        log("ERROR", "CLAIM_THREAD", err=f"{type(e).__name__}:{str(e)[:120]}"); continue
                    result[x["id"]] = r_
                    if r_ == "NEW": dead.discard(x["id"]); order.sort(key=lambda z: 0 if result[z["id"]] == "NEW" else 1)
                    if r_ in ("RATE_LIMIT", "COOLDOWN"): break
                progress = True
    return result, done

def main():
    t0 = time.time()
    os.makedirs(STATE, exist_ok=True); os.makedirs(os.path.dirname(LOG), exist_ok=True)
    wallets = load_wallets()
    if not wallets:
        log_fleet("ERROR", "WALLETS_MISSING", file=WALLETS_FILE, note="refusing_to_run;create_one_with_./setup_wallet.sh")
        print("No wallets configured. Run ./setup_wallet.sh first (see README.md).", file=sys.stderr); return 3
    try:
        start_rpc_pool()
        ok, fs, chain, limits = preflight()
        if not ok: return 1
        day = jst_date()
        pol = sload("policy.json", {})
        if pol.get("version") != POLICY_VERSION:
            log("CHANGE", "FARM_POLICY", cadence="every_10_min_min_gap_600s",
                claim="try_every_run_each_wallet;respect_official_cooldown_retry_after;fresh_nonce_on_busy;FAUCET_BUSY_logged_at_most_hourly_per_wallet",
                spend="one_direct_session_per_wallet_per_run_when_free>=MIN_FREE_TO_SPEND_ready_no_unresolved;backoff_1h_2h_4h_6h_per_wallet",
                wallets=len(wallets), claims="paced_sequential", spends="sequential", transfers="never",
                miner="auto_pick_miners.json", refund="never_by_script")
            log("CHANGE", "WALLETS_ADDED", count=len(wallets), ids=",".join(str(w.get("id")) for w in wallets))
            if len(wallets) > 1:
                log("INFO", "MULTI_WALLET_WARNING", count=len(wallets), note="several_wallets_from_one_person_may_be_treated_as_sybil_farming;your_risk")
            ssave("policy.json", {"version": POLICY_VERSION, "set_at": now().astimezone(LOCAL_TZ).isoformat(timespec="seconds"),
                                  "cadence": "every_10_min_min_gap_600s", "wallets": len(wallets)})
        claims = {}
        # Paced sequential faucet claims (one wallet at a time, 4-7 s apart) so one IP never bursts the faucet (HTTP 429).
        # A wallet the faucet refused last time for missing spend only gets 1 try until it has spent its grant.
        def _last(w):
            activate_wallet(w); return sload(f"claim-{day}.json", {}).get("last_result")
        claim_order = sorted(wallets, key=lambda w: 1 if _last(w) == "REFUSED" else 0)
        made_http = False
        for idx_w, w in enumerate(claim_order):
            if idx_w > 0 and made_http: time.sleep(random.uniform(22.0, 26.0))  # paced, one wallet at a time
            w_tries = 1 if _last(w) == "REFUSED" else None
            try:
                w_, result, st = claim_only(w, fs, chain, day, tries=w_tries)
            except Exception as e:
                log("ERROR", "CLAIM_THREAD", err=f"{type(e).__name__}:{str(e)[:120]}")
                continue
            claims[w_.get("id")] = (w_, result, st)
            made_http = result not in ("COOLDOWN", "SKIP", "KEY_MISSING", "ADDR_MISMATCH", "KEY_CHECK_FAILED")
            if result == "COOLDOWN" and cooldown_ip_active():
                for rem in claim_order[idx_w + 1:]:
                    claims[rem.get("id")] = (rem, "COOLDOWN", {})
                break
            if result == "RATE_LIMIT":
                for rem in claim_order[idx_w + 1:]:
                    claims[rem.get("id")] = (rem, "RATE_LIMIT", {})
                break
        # probe every miner right after a NEW faucet grant (a fresh grant is about to be spent); otherwise reuse the 15-min ranking cache
        rank_miners(force=any(r == "NEW" for _, r, _ in claims.values()))
        result, done = run_round(wallets, fs, chain, day, claims)
        summary = []
        for w in wallets:
            r_, bal = wallet_heartbeat(w, fs, day, result.get(w["id"], "ERROR"))
            summary.append(f"{w.get('id')}:{r_}:bal={bal}:sessions={done.get(w['id'], 0)}")
        fleet = track_vouchers(wallets)
        dur = int(time.time() - t0)
        log_fleet("INFO", "RUN_SUMMARY", wallets=len(wallets), duration_s=dur, vouchers_fleet=round(fleet, 4), results=";".join(summary))
        # Version check after farming so npm view/install cannot stall claims (moved off the front).
        vc = sload("version_check.json", {})
        if time.time() - float(vc.get("at") or 0) >= 3600 and dur < 180:
            check_versions()
            ssave("version_check.json", {"at": time.time()})
        return 0
    finally:
        stop_rpc_pool()

if __name__ == "__main__":
    try: sys.exit(main())
    except Exception as e:
        log("ERROR", "UNHANDLED", err=f"{type(e).__name__}:{str(e)[:150]}"); sys.exit(1)
