#!/usr/bin/env bash
# Create (or import) a FLOP testnet wallet for this farm and register it in wallets.json.
#   ./setup_wallet.sh                    create wallet "w1"
#   ./setup_wallet.sh w2                 create another wallet (asks you to confirm - see the multi-wallet warning)
#   ./setup_wallet.sh w1 --import FILE   use an existing Polkadot JSON keystore (ed25519) you already own
#   ./setup_wallet.sh w1 --import-phrase type your existing recovery phrase into a HIDDEN prompt (encrypted keystore is written)
# Secrets stay in ./secrets/<id>/ (git-ignored, chmod 600). Nothing secret is ever printed.
set -euo pipefail
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/env.sh"
ID="${1:-w1}"; MODE="${2:-}"; SRC="${3:-}"
[[ "$ID" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || { echo "Wallet id must be letters/digits/-/_ (e.g. w1)."; exit 1; }
command -v node >/dev/null || { echo "node not found - run ./install.sh first"; exit 1; }
NODE_PATH="$(npm root -g)/@flop-labs/cli/node_modules"; export NODE_PATH
[ -d "$NODE_PATH/@polkadot/keyring" ] || { echo "flop CLI not installed globally - run ./install.sh first"; exit 1; }
WF="${FLOP_WALLETS_FILE:-$FLOP_HOME/wallets.json}"
DIR="$FLOP_SECRETS/$ID"
umask 077
mkdir -p "$FLOP_SECRETS" && chmod 700 "$FLOP_SECRETS"

n_existing=$(python3 -c "import json,sys
try: print(len([w for w in json.load(open(sys.argv[1])).get('wallets',[]) if w.get('id')!=sys.argv[2]]))
except Exception: print(0)" "$WF" "$ID")
if [ "$n_existing" -ge 1 ]; then
  echo "!! You already have $n_existing wallet(s) in wallets.json."
  echo "!! Running several wallets from one person/IP may be treated as SYBIL farming by FLOP Labs"
  echo "!! and could get ALL your wallets flagged. One wallet is the safe default."
  read -r -p "Type 'yes' to add wallet '$ID' anyway: " ok; [ "$ok" = "yes" ] || { echo "Cancelled."; exit 1; }
fi
[ -f "$DIR/keystore.json" ] && { echo "secrets/$ID/keystore.json already exists - not touching it. Pick another id or remove it yourself."; exit 1; }
mkdir -p "$DIR" && chmod 700 "$DIR"

if [ ! -s "$DIR/password.txt" ]; then
  echo "Choose a keystore password (min 12 chars). Leave empty to auto-generate a strong one."
  echo "It is saved to secrets/$ID/password.txt (the farm needs it to sign) and is never shown."
  read -r -s -p "Password: " p1; echo
  if [ -z "$p1" ]; then
    python3 -c "import secrets; print(secrets.token_urlsafe(32))" > "$DIR/password.txt"
    echo "Generated a random password."
  else
    read -r -s -p "Repeat: " p2; echo
    [ "$p1" = "$p2" ] || { echo "Passwords differ."; exit 1; }
    [ "${#p1}" -ge 12 ] || { echo "Too short (min 12)."; exit 1; }
    printf '%s\n' "$p1" > "$DIR/password.txt"
  fi
  unset p1 p2
  chmod 600 "$DIR/password.txt"
fi

if [ "$MODE" = "--import" ]; then
  [ -f "$SRC" ] || { echo "Keystore file not found: $SRC"; exit 1; }
  cp "$SRC" "$DIR/keystore.json" && chmod 600 "$DIR/keystore.json"
  ADDR=$(FLOP_KEYSTORE="$DIR/keystore.json" FLOP_PASSWORD_FILE="$DIR/password.txt" node "$FLOP_HOME/flop_helper.cjs" addr | tail -n1)
  [[ "$ADDR" == 5* ]] || { echo "Could not unlock that keystore with this password (helper said: $ADDR). Removing the copy."; rm -f "$DIR/keystore.json"; exit 1; }
elif [ "$MODE" = "--import-phrase" ]; then
  echo "Type or paste your recovery phrase (12/24 words) or 0x seed. It is HIDDEN, never shown, never saved,"
  echo "and only used to write an encrypted keystore. Do NOT paste it into any AI chat."
  read -r -s -p "Recovery phrase: " SECRET_IN; echo
  [ -n "$SECRET_IN" ] || { echo "Nothing entered."; rm -f "$DIR/password.txt"; exit 1; }
  OUT=$(printf '%s' "$SECRET_IN" | node "$FLOP_HOME/import_wallet.cjs" "$ID" | tail -n1); unset SECRET_IN
  ADDR=$(python3 -c "import json,sys; print(json.loads(sys.argv[1]).get('address',''))" "$OUT" 2>/dev/null || true)
  [[ "$ADDR" == 5* ]] || { echo "Import failed: $OUT"; exit 1; }
  echo "Imported address: $ADDR"
  read -r -p "Is this YOUR wallet address? (yes/no): " ok2
  [ "$ok2" = "yes" ] || { echo "Wrong address - removing the keystore I just wrote. Check the phrase and try again."; rm -f "$DIR/keystore.json" "$DIR/password.txt"; exit 1; }
else
  OUT=$(node "$FLOP_HOME/create_wallet.cjs" "$ID" | tail -n1)
  ADDR=$(python3 -c "import json,sys; print(json.loads(sys.argv[1]).get('address',''))" "$OUT" 2>/dev/null || true)
  [[ "$ADDR" == 5* ]] || { echo "Wallet creation failed: $OUT"; exit 1; }
fi

python3 - "$WF" "$ID" "$ADDR" <<'PY'
import json, os, sys
wf, wid, addr = sys.argv[1:4]
try: reg = json.load(open(wf))
except Exception: reg = {}
ws = [w for w in reg.get("wallets", []) if w.get("id") != wid]
ws.append({"id": wid, "address": addr, "keystore": f"{wid}/keystore.json", "password_file": f"{wid}/password.txt"})
reg["wallets"] = ws
tmp = wf + ".tmp"; json.dump(reg, open(tmp, "w"), indent=2); os.replace(tmp, wf)
PY
echo
echo "Wallet $ID ready: $ADDR   (public address - safe to share)"
echo "Look it up on https://testnet.flopscan.io (paste the address in the search box)."
if [ "$MODE" = "" ]; then
  echo "BACK UP secrets/$ID/seed.txt (12-word recovery phrase) somewhere offline. Anyone with it controls this wallet."
fi
echo "Next: ./once.sh --dry-run   then   ./start.sh"
