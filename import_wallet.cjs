// Import an EXISTING wallet from its recovery phrase (12/24 words) or 0x seed into an encrypted Polkadot JSON keystore (ed25519, SS58 prefix 42).
// Normally used via ./setup_wallet.sh <id> --import-phrase  (the secret is typed into a HIDDEN prompt and piped to this script on stdin).
//   stdin                          : the recovery phrase or 0x seed (never put it in argv, never in chat, never in a file)
//   $FLOP_SECRETS/<id>/password.txt: the password that will encrypt the keystore (setup_wallet.sh writes it)
//   Writes $FLOP_SECRETS/<id>/keystore.json (chmod 600). Prints ONLY {"id","address"}. Same encryption as create_wallet.cjs.
const fs = require("fs");
const path = require("path");
const id = process.argv[2];
if (!id || !/^[A-Za-z0-9_-]{1,32}$/.test(id)) { console.log(JSON.stringify({ error: "BAD_ID" })); process.exit(2); }
const SECDIR = process.env.FLOP_SECRETS || path.join(process.env.FLOP_HOME || __dirname, "secrets");
const dir = path.join(SECDIR, id);
const KS = path.join(dir, "keystore.json"), PW = path.join(dir, "password.txt");
if (fs.existsSync(KS)) { console.log(JSON.stringify({ error: "KEYSTORE_EXISTS", path: KS })); process.exit(3); }
if (!fs.existsSync(PW)) { console.log(JSON.stringify({ error: "PASSWORD_FILE_MISSING", path: PW })); process.exit(3); }
const password = fs.readFileSync(PW, "utf8").trim();
if (password.length < 12) { console.log(JSON.stringify({ error: "PASSWORD_TOO_SHORT", min: 12 })); process.exit(3); }
const secret = fs.readFileSync(0, "utf8").trim().replace(/\s+/g, " ");
const words = secret.split(" ").length;
if (!(words === 12 || words === 24 || /^0x[0-9a-fA-F]{64}$/.test(secret))) { console.log(JSON.stringify({ error: "NOT_A_PHRASE_OR_SEED", note: "expected 12 or 24 words, or a 0x + 64 hex seed" })); process.exit(3); }
const { Keyring } = require("@polkadot/keyring");
const { cryptoWaitReady, mnemonicValidate } = require("@polkadot/util-crypto");
(async () => {
  await cryptoWaitReady();
  if (!secret.startsWith("0x") && !mnemonicValidate(secret)) { console.log(JSON.stringify({ error: "INVALID_PHRASE", note: "check for typos" })); process.exit(3); }
  const kr = new Keyring({ type: "ed25519", ss58Format: 42 });
  const pair = kr.addFromUri(secret, { name: "flop-agent-cli " + id });
  const json = pair.toJson(password);
  const check = new Keyring({ type: "ed25519", ss58Format: 42 }).addFromJson(json);
  check.decodePkcs8(password);
  if (check.address !== pair.address) throw new Error("SELF_CHECK_FAILED");
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  fs.writeFileSync(KS, JSON.stringify(json), { mode: 0o600, flag: "wx" });
  console.log(JSON.stringify({ id, address: pair.address }));
})().catch((e) => { console.log(JSON.stringify({ error: "IMPORT_FAILED", msg: String(e.message).slice(0, 120) })); process.exit(1); });
