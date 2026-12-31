// 在项目根目录构建 HUD、安装 cloud 依赖后运行 node --test tools/verify_release_flow.mjs。
// 只用内存数据库、一次性密钥和不可执行的随机载荷。禁止 Worker 外联。
import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { randomBytes, createHash, webcrypto } from "node:crypto";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";

const root = process.cwd();
const { Miniflare, Response, convertV4MiniflareOptions } =
  createRequire(join(root, "cloud/package.json"))("miniflare");
const { version } = JSON.parse(readFileSync(join(root, "desktop/package.json"), "utf8"));
const src = join(root, "cloud/src");
const python = process.env.MAHJONGTECH_PYTHON || "python";
const hex = n => randomBytes(n).toString("hex");
const sha = data => createHash("sha256").update(data).digest("hex");
const { subtle } = webcrypto;
const pair = await subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
const deskPair = await subtle.generateKey("Ed25519", true, ["sign", "verify"]);
const deskPublic = Buffer.from(await subtle.exportKey("raw", deskPair.publicKey));
const signing = Buffer.from(await subtle.exportKey("pkcs8", pair.privateKey)).toString("base64");
const packSecret = hex(32), adminToken = hex(32);
const origin = "http://127.0.0.1";
const mf = new Miniflare(convertV4MiniflareOptions({
  modulesRoot: src,
  modules: [["ESModule", "worker.js"], ["ESModule", "board.js"], ["ESModule", "mirror.js"], ["Text", "admin.html"]]
    .map(([type, name]) => ({ type, path: join(src, name), contents: readFileSync(join(src, name), "utf8") })),
  compatibilityDate: "2026-12-14",
  outboundService: () => new Response("", { status: 503 }),
  durableObjects: { LEDGER: { className: "Ledger", useSQLite: true }, BOARD: { className: "Board", useSQLite: true } },
  bindings: {
    SIGNING_PKCS8: signing, SUBJECT_PEPPER: hex(32), ADMIN_KEY: adminToken, PACK_SECRET: packSecret,
    DESK_KEY: deskPublic.toString("base64"),
  },
}));
test.after(() => mf.dispose());
const scratch = mkdtempSync(join(tmpdir(), "麻将 测试-"));
test.after(() => rmSync(scratch, { recursive: true, force: true }));

function run(args, env = {}, input = "") {
  const result = spawnSync(python, ["-I", "-B", "-X", "utf8", ...args], {
    cwd: scratch, windowsHide: true, encoding: "utf8", input, timeout: 120000,
    env: { ...process.env, ...env },
  });
  if (result.error) throw result.error;
  assert.equal(result.status, 0, result.stderr);
  return result.stdout.trim();
}
const post = (path, value, headers = {}) => mf.dispatchFetch(origin + path, {
  method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(value),
});
async function admin(op, value = {}, status = 200) {
  const r = await post("/admin/api/" + op, value, { Authorization: "Bearer " + adminToken });
  const result = await r.json();
  assert.equal(r.status, status, op + " " + (result.error || ""));
  return result;
}
async function upload(file, metadata) {
  const { sha256 } = metadata;
  for (let n = 0; n * 900_000 < file.length; n++) {
    if (n === 1) assert.equal((await admin("build-add", metadata, 409)).error, "parts");
    await admin("part", { sha: sha256, n, data: file.subarray(n * 900_000, (n + 1) * 900_000).toString("base64") });
  }
  const app = metadata.app === "desk" ? "consumer" : "desk";
  assert.equal((await admin("build-add", { ...metadata, app }, 409)).error, "seal");
  assert.ok((await admin("build-add", metadata)).ok);
}
async function verify(signature, data) {
  assert.ok(await subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pair.publicKey, signature, Buffer.from(data)));
}
async function signed(r) {
  assert.equal(r.status, 200);
  const { signature, body } = await r.json();
  await verify(Buffer.from(signature, "hex"), body);
  return JSON.parse(body);
}
async function board() {
  return signed(await mf.dispatchFetch(origin + "/v1/board"));
}
async function freshRelease() {
  const check = hex(16);
  const r = await mf.dispatchFetch(origin + "/v1/board?check=" + check);
  assert.equal(r.headers.get("cache-control"), "no-store");
  const result = await signed(r);
  assert.equal(result.kind, "release");
  assert.equal(result.check, check);
  return result.release;
}
function makeLogin(qq) {
  const device = hex(16);
  return async (expected, clientVersion = version) => {
    const nonce = hex(16);
    const res = await signed(await post("/v1/login", { qq, device, nonce, version: clientVersion },
      { "CF-Connecting-IP": "198.51.100.1" }));
    assert.deepEqual([res.qq, res.device, res.nonce, res.status], [qq, device, nonce, expected]);
    assert.equal(res.lease, expected === "ok" ? 600 : 0);
    assert.ok(expected === "ok" ? /^[0-9a-f]{64}$/.test(res.key) : res.key === "");
    return res.key;
  };
}

const checkPackage = String.raw`
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pathlib import Path
import hashlib, io, json, sys, zipfile
payload = Path(sys.argv[1]).read_bytes()
root = Path(sys.argv[2]).resolve()
plain = AESGCM(bytes.fromhex(sys.stdin.read().strip())).decrypt(payload[:12], payload[12:], None)
with zipfile.ZipFile(io.BytesIO(plain)) as z:
    assert z.testzip() is None
    names = z.namelist()
    assert len(set(names)) == len(names)
    manifest = json.loads(z.read("hud-files.json"))
    for required in ("consumer-runtime/backend/continuation.py", "consumer-runtime/backend/server.py",
                     "consumer-runtime/dist-hud/index.html", "consumer-runtime/dist-hud/hud-build.json"):
        assert required in manifest, required
    for name, expected in manifest.items():
        assert hashlib.sha256(z.read(name)).hexdigest() == expected, name
    for prefix in ("relay/", "study/"):
        assert any(name.startswith(prefix) for name in names), prefix
    for name in names:
        if name == "hud-files.json":
            continue
        path = (root / name).resolve()
        assert path.is_relative_to(root) and ".bak-" not in name and not path.name.startswith("test_"), name
        assert path.read_bytes() == z.read(name), name
    print(len(names) - 1, "files,", len(manifest), "HUD hashes")
`;

test("登录授权 → 解密真实脚本封包 → 核对 HUD 和所有源码 → 停用后拒发密钥", async t => {
  const bundle = join(scratch, "业务包.bin");
  run([join(root, "tools/pack.py")], { MT_PACK_SECRET: packSecret, MT_PACK_PATH: bundle });
  const qq = "88888661", login = makeLogin(qq);
  await login("unknown");
  assert.deepEqual((await admin("add", { text: qq })).added, [qq]);
  const key = await login("ok");
  t.diagnostic(version + " " + run(["-c", checkPackage, bundle, root], {}, key));
  assert.ok((await admin("set", { qq, enabled: false })).ok);
  await login("disabled");
  assert.ok((await admin("set", { qq, enabled: true })).ok);
  assert.ok(await login("ok") === key);
});

test("Python 签名 → 分片上传 → 公告与强制更新 → 下载和安装前复查 → 撤回并解除限制", async t => {
  const pub = join(scratch, "desktop/src-tauri/src/login_key.bin");
  const seal = join(scratch, "tools/seal.py");
  mkdirSync(dirname(pub), { recursive: true });
  mkdirSync(dirname(seal), { recursive: true });
  copyFileSync(join(root, "tools/seal.py"), seal);
  const raw = Buffer.from(await subtle.exportKey("raw", pair.publicKey));
  writeFileSync(pub, Buffer.concat([Buffer.from("ECS1\x20\0\0\0"), raw.subarray(1)]));
  const body = randomBytes(2_100_000), inner = sha(body);
  const input = join(scratch, "载荷.bin"), output = join(scratch, "签名.bin");
  writeFileSync(input, body);
  run([seal, input, output, version], { MT_SIGNING_PKCS8: signing });
  const file = readFileSync(output), sha256 = sha(file);
  const metadata = { version, sha256, inner, bytes: file.length, notes: "离线验收", seal: file.subarray(-64).toString("hex") };
  assert.equal((await post("/admin/api/build-publish", { version })).status, 401);
  await upload(file, metadata);
  assert.equal((await board()).release, null);
  const qq = "88888662", login = makeLogin(qq);
  await admin("add", { text: qq });
  await login("ok", "0.1.0");
  const previous = ["1.1.0", "1.2.0", "1.3.3"];
  for (const client of previous) await login("ok", client);
  assert.ok((await admin("build-publish", { version, sha256, must: true })).ok);
  const title = version + " 本地更新验收";
  const { id } = await admin("post", { kind: "notice", title, text: metadata.notes, level: "update", pin: true });
  const info = await board();
  assert.equal(info.notices[0].title, title);
  assert.equal(info.release.version, version);
  assert.equal(info.release.notes, metadata.notes);
  assert.equal(info.release.sha256, sha256);
  await login("outdated", "0.1.0");
  for (const client of previous) {
    await login("outdated", client);
    // All supported legacy builds consume the same signed board and the same whole EXE.
    const announcement = await board();
    assert.deepEqual(announcement.release, info.release);
    const full = await mf.dispatchFetch(origin + "/v1/app/" + announcement.release.sha256);
    assert.equal(full.status, 200);
    assert.equal(sha(Buffer.from(await full.arrayBuffer())), sha256);
  }
  await login("ok");
  const r = await mf.dispatchFetch(origin + "/v1/app/" + info.release.sha256);
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("content-length"), String(file.length));
  const received = Buffer.from(await r.arrayBuffer());
  assert.equal(sha(received), info.release.sha256);
  assert.ok(received.subarray(0, -88).equals(body));
  assert.equal(received.subarray(-88, -64).toString(), "MTSEAL1\0" + version.padEnd(16, "\0"));
  await verify(received.subarray(-64), "mahjongtech-app\n" + version + "\n" + sha(received.subarray(0, -88)));
  assert.equal((await freshRelease()).sha256, sha256);
  assert.ok((await admin("build-stop")).ok);
  assert.equal(await freshRelease(), null);
  assert.equal((await admin("list")).rules.min, "");
  await login("ok", "0.1.0");
  for (const client of previous) await login("ok", client);
  assert.ok((await admin("unpost", { id })).ok);
  assert.equal((await board()).notices.length, 0);
  t.diagnostic(version + " " + received.length + " bytes, 3 chunks");
});

test("开发端独立发放与撤回，管理权限下载，Python 校验 Ed25519 文件签名", async t => {
  const payload = randomBytes(1_100_000), inner = sha(payload);
  const seal = Buffer.from(await subtle.sign("Ed25519", deskPair.privateKey, Buffer.from("riichi-desk\n" + version + "\n" + inner)));
  const file = Buffer.concat([payload, Buffer.from("RDSEAL1\0" + version.padEnd(16, "\0")), seal]);
  const sha256 = sha(file), app = "desk";
  const device = { version: "0.1.0", device: hex(16) };
  const current = await freshRelease(), minimum = (await admin("list")).rules.min;
  await upload(file, { app, version, sha256, inner, bytes: file.length, notes: "开发端离线验收", seal: seal.toString("hex") });
  assert.equal((await admin("desk", device)).release, null);
  assert.ok((await admin("build-publish", { app, version, sha256, must: true })).ok);
  assert.equal((await post("/admin/api/desk", device)).status, 401);
  const { release } = await admin("desk", device);
  assert.equal(release.sha256, sha256);
  assert.equal(release.version, version);
  assert.equal((await admin("list")).rules.min, minimum);
  assert.deepEqual(await freshRelease(), current);
  assert.ok(!JSON.stringify(await board()).includes(sha256));
  const url = origin + "/v1/app/" + release.sha256;
  assert.equal((await mf.dispatchFetch(url)).status, 404);
  const r = await mf.dispatchFetch(url, { headers: { Authorization: "Bearer " + adminToken } });
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("cache-control"), "private, no-store");
  const received = Buffer.from(await r.arrayBuffer());
  assert.equal(sha(received), release.sha256);
  const path = join(scratch, "开发端下载.bin");
  writeFileSync(path, received);
  run(["-c", String.raw`
import hashlib, sys
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
file = Path(sys.argv[1]).read_bytes()
assert file[-88:-80] == b"RDSEAL1\0"
version = file[-80:-64].rstrip(b"\0").decode("ascii")
assert version == sys.argv[2]
msg = "riichi-desk\n" + version + "\n" + hashlib.sha256(file[:-88]).hexdigest()
Ed25519PublicKey.from_public_bytes(bytes.fromhex(sys.argv[3])).verify(file[-64:], msg.encode())
`, path, version, deskPublic.toString("hex")]);
  assert.ok((await admin("build-stop", { app })).ok);
  assert.equal((await admin("desk", device)).release, null);
  assert.deepEqual(await freshRelease(), current);
  t.diagnostic(version + " " + received.length + " bytes, 2 chunks");
});
