// 部署登录服务。用 deploy.ps1 启动。
//   node deploy.mjs keys   只在本机生成密钥并写好客户端公钥，不碰云端
//   node deploy.mjs        测试 → 部署 → 写入密钥 → 检查线上是否正常
// 私密文件在 C:\Users\<你>\.mahjongtech\login-service.json，不要发给别人，也不要删：
// 丢了要重新生成密钥，已经发出去的客户端会全部连不上，必须换新版。
import { webcrypto as crypto, randomBytes } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { homedir, userInfo } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = fileURLToPath(new URL(".", import.meta.url));
const DIR = join(homedir(), ".mahjongtech"), FILE = join(DIR, "login-service.json");
const CLIENT = join(HERE, "../desktop/src-tauri/src");
const ec = { name: "ECDSA", namedCurve: "P-256" };

async function keys() {
  if (!existsSync(FILE)) {
    mkdirSync(DIR, { recursive: true });
    // 只有当前 Windows 用户能读
    const acl = spawnSync("icacls", [DIR, "/inheritance:r", "/grant:r", userInfo().username + ":(OI)(CI)F"], { stdio: "ignore" });
    if (acl.status !== 0) throw new Error("无法设置私密文件夹的权限：" + DIR);
    const pair = await crypto.subtle.generateKey(ec, true, ["sign", "verify"]);
    writeFileSync(FILE, JSON.stringify({
      SIGNING_PKCS8: Buffer.from(await crypto.subtle.exportKey("pkcs8", pair.privateKey)).toString("base64"),
      SUBJECT_PEPPER: randomBytes(32).toString("hex"),
      ADMIN_KEY: randomBytes(32).toString("hex"),
      PACK_SECRET: randomBytes(32).toString("hex"), // 推出每个版本的脚本密钥，见 tools/pack.py
    }, null, 2), { flag: "wx" });
    console.log("已生成密钥：" + FILE);
  } else console.log("使用已有密钥：" + FILE);
  const own = JSON.parse(readFileSync(FILE, "utf8"));
  const key = await crypto.subtle.importKey("pkcs8", Buffer.from(own.SIGNING_PKCS8, "base64"), ec, true, ["sign"]);
  const jwk = await crypto.subtle.exportKey("jwk", key);
  const blob = Buffer.concat([Buffer.from("ECS1 \0\0\0", "latin1"), Buffer.from(jwk.x, "base64url"), Buffer.from(jwk.y, "base64url")]);
  const pin = join(CLIENT, "login_key.bin");
  if (!existsSync(pin) || !readFileSync(pin).equals(blob)) { writeFileSync(pin, blob); console.log("已更新客户端公钥，需要重新编译消费端。"); }
  return { own, verify: await crypto.subtle.importKey("jwk", { kty: "EC", crv: "P-256", x: jwk.x, y: jwk.y }, ec, false, ["verify"]) };
}
function run(title, args, input) {
  console.log("\n" + title);
  const r = spawnSync(process.execPath, args, { cwd: HERE, input, stdio: [input ? "pipe" : "inherit", "inherit", "inherit"] });
  if (r.status !== 0) { console.error("失败，已停止。"); process.exit(1); }
}

const { own, verify } = await keys();
if (process.argv[2] === "keys") process.exit(0);
const wrangler = join(HERE, "node_modules/wrangler/bin/wrangler.js");
run("测试", ["--test", "test/"]);
run("部署", [wrangler, "deploy"]);
run("写入密钥", [wrangler, "secret", "bulk"], JSON.stringify(own));

console.log("\n检查线上服务");
const hosts = readFileSync(join(CLIENT, "login_hosts.txt"), "utf8").split(/\s+/).filter(Boolean);
for (const host of hosts) {
  let problem = "";
  for (let i = 0; i < 12; i++) {
    if (i) await new Promise(r => setTimeout(r, 5000)); // 刚部署时要等一会儿才生效
    try {
      const nonce = randomBytes(16).toString("hex"), device = randomBytes(16).toString("hex");
      const r = await fetch(`https://${host}/v1/login`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ qq: "10000", device, nonce, version: "check" }) });
      if (r.status !== 200) { problem = "状态码 " + r.status; continue; }
      const { body, signature } = await r.json();
      const good = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, verify, Buffer.from(signature, "hex"), Buffer.from(body));
      problem = good && JSON.parse(body).nonce === nonce ? "" : "签名不对";
      if (good) await fetch(`https://${host}/admin/api/dismiss`, { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + own.ADMIN_KEY }, body: JSON.stringify({ qq: "10000" }) });
    } catch (e) { problem = e.cause?.code ?? e.message; }
    if (!problem) break;
  }
  console.log(problem ? `✗ ${host}：${problem}` : `✓ ${host} 正常`);
  if (problem) process.exitCode = 1;
}
