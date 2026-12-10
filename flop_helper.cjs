// Signing helper for one FLOP wallet (keystore + password file). Never prints secrets.
// Usage: node flop_helper.cjs <cmd> [args]
//   addr                         -> prints SS58 address
//   agent-claim <genesis> <nonce>-> POST faucet.flop.network/v1/testnet/agent-claims; prints JSON {http,body}
const fs = require("fs");
const path = require("path");
const SECDIR = process.env.FLOP_SECRETS || path.join(process.env.FLOP_HOME || __dirname, "secrets");
const KS = process.env.FLOP_KEYSTORE || path.join(SECDIR, "keystore.json");
const PW = process.env.FLOP_PASSWORD_FILE || path.join(SECDIR, "password.txt");
if (!fs.existsSync(KS) || !fs.existsSync(PW)) { console.log(JSON.stringify({ error: "KEY_MISSING" })); process.exit(3); }
const { Keyring } = require("@polkadot/keyring");
const { cryptoWaitReady } = require("@polkadot/util-crypto");
const https = require("https");
function post(url, obj) {
  return new Promise((res) => {
    const data = Buffer.from(JSON.stringify(obj));
    const u = new URL(url);
    const req = https.request({ hostname: u.hostname, path: u.pathname + u.search, method: "POST", timeout: 45000,
      headers: { "content-type": "application/json", "content-length": data.length, "user-agent": "flop-agent-cli/1" } }, (r) => {
      let b = ""; r.on("data", (c) => (b += c)); r.on("end", () => res({ http: r.statusCode, retryAfter: (r.headers && r.headers["retry-after"]) || null, body: b }));
    });
    req.on("timeout", () => { req.destroy(); res({ http: 0, body: "TIMEOUT" }); });
    req.on("error", (e) => res({ http: 0, body: "NETERR " + e.code }));
    req.end(data);
  });
}
(async () => {
  await cryptoWaitReady();
  const kr = new Keyring({ type: "ed25519", ss58Format: 42 });
  const pair = kr.addFromJson(JSON.parse(fs.readFileSync(KS, "utf8")));
  pair.decodePkcs8(fs.readFileSync(PW, "utf8").trim());
  const addr = pair.address;
  const [cmd, a1, a2] = process.argv.slice(2);
  if (cmd === "addr") return console.log(addr);
  if (cmd === "agent-claim") {
    const msg = `flop-faucet-agent/v1|${a1}|${addr}|${a2}`;
    const signature = "0x" + Buffer.from(pair.sign(Buffer.from(msg, "utf8"))).toString("hex");
    const r = await post("https://faucet.flop.network/v1/testnet/agent-claims", { address: addr, nonce: a2, signature });
    return console.log(JSON.stringify(r));
  }
  console.log(JSON.stringify({ error: "BAD_CMD" })); process.exit(2);
})().catch((e) => { console.log(JSON.stringify({ error: "HELPER_EXC", msg: String(e.message).slice(0, 200) })); process.exit(1); });
