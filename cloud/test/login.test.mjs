// 在本机真实的 workerd + SQLite Durable Object 上跑，不连云端。
import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto as crypto, randomBytes } from "node:crypto";
import { fileURLToPath } from "node:url";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { Miniflare, Response, convertV4MiniflareOptions } from "miniflare";

const ec = { name: "ECDSA", namedCurve: "P-256" };
const deskPair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
const pair = await crypto.subtle.generateKey(ec, true, ["sign", "verify"]);
const KEY = randomBytes(32).toString("hex");
const GROUP = "TESTGROUP_0000000001", BOT = randomBytes(32).toString("hex");
const ORIGIN = "http://127.0.0.1";
const SRC = fileURLToPath(new URL("../src", import.meta.url));
// 只在 Miniflare 内构造过期设备和旧版数据库，生产 Worker 无这些入口。
const fixtures = `
  import worker, { Board, Ledger } from "./worker.js";
  export { Board, Ledger };
  export default {
    async fetch(request, env, ctx) {
      const path = new URL(request.url).pathname;
      if (path === "/fixtures/expired") {
        const ledger = env.LEDGER.get(env.LEDGER.idFromName("main"));
        await ledger.all("UPDATE devices SET last_seen=0 WHERE qq=?", await request.json());
        return new Response("ok");
      }
      if (path === "/fixtures/history") {
        const board = env.BOARD.get(env.BOARD.idFromName("main"));
        const builds = await request.json();
        await board.meta("builds", builds);
        await board.meta("release", builds[0]);
        await board.all("UPDATE parts SET at=0");
        return new Response("ok");
      }
      return worker.fetch(request, env, ctx);
    }
  };
`;
const mf = new Miniflare(convertV4MiniflareOptions({
  modulesRoot: SRC,
  modules: [
    { type: "ESModule", path: join(SRC, "fixtures.js"), contents: fixtures },
    ...[["ESModule", "worker.js"], ["ESModule", "board.js"], ["ESModule", "mirror.js"], ["Text", "admin.html"]]
      .map(([type, name]) => ({ type, path: join(SRC, name), contents: readFileSync(join(SRC, name), "utf8") })),
  ],
  compatibilityDate: "2026-12-14",
  // Board 的定时任务可能在测试中启动，禁止请求真实新闻源。
  outboundService: () => new Response("", { status: 503 }),
  durableObjects: { LEDGER: { className: "Ledger", useSQLite: true }, BOARD: { className: "Board", useSQLite: true } },
  bindings: {
    DESK_KEY: Buffer.from(await crypto.subtle.exportKey("raw", deskPair.publicKey)).toString("base64"),
    SIGNING_PKCS8: Buffer.from(await crypto.subtle.exportKey("pkcs8", pair.privateKey)).toString("base64"),
    SUBJECT_PEPPER: randomBytes(32).toString("hex"),
    ADMIN_KEY: KEY, PACK_SECRET: "11",
    QQ_GROUP_OPENID: GROUP, QQ_BOT_INGRESS_KEY: BOT,
  },
}));
test.after(() => mf.dispose());

const post = (path, value, headers = {}) => mf.dispatchFetch(ORIGIN + path, {
  method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(value),
});
const admin = async (op, value = {}) => {
  const r = await post("/admin/api/" + op, value, { Authorization: "Bearer " + KEY });
  return { status: r.status, ...(await r.json()) };
};
const device = () => randomBytes(16).toString("hex");
async function login(qq, dev = device(), ip = "198.51.100.1", version = "0.7.0") {
  const nonce = device();
  const r = await post("/v1/login", { qq, device: dev, nonce, version }, { "CF-Connecting-IP": ip });
  assert.equal(r.status, 200);
  const { body, signature } = await r.json();
  assert.ok(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pair.publicKey, Buffer.from(signature, "hex"), Buffer.from(body)), "签名有效");
  const v = JSON.parse(body);
  assert.equal(v.nonce, nonce); assert.equal(v.device, dev); assert.equal(v.qq, qq);
  return v;
}

test("加进名单就能登录，删掉就不能，再加回来资料还是同一份", async () => {
  assert.equal((await login("10001")).status, "unknown");
  assert.deepEqual((await admin("add", { text: "10001", note: "小明" })).added, ["10001"]);
  const first = await login("10001");
  assert.equal(first.status, "ok");
  assert.match(first.subject, /^[0-9a-f]{64}$/);
  assert.equal(first.lease, 600);
  assert.equal((await admin("remove", { qq: "10001" })).ok, true);
  const gone = await login("10001");
  assert.deepEqual([gone.status, gone.subject, gone.lease], ["unknown", "", 0]);
  await admin("add", { text: "10001" });
  assert.equal((await login("10001")).subject, first.subject);
});

test("停用后不能登录，启用后恢复", async () => {
  await admin("add", { text: "20002" });
  const dev = device();
  assert.equal((await login("20002", dev)).status, "ok");
  await admin("set", { qq: "20002", enabled: false });
  assert.equal((await login("20002", dev)).status, "disabled");
  await admin("set", { qq: "20002", enabled: true });
  assert.equal((await login("20002", dev)).status, "ok");
});

test("一次粘贴多个：去重、识别已有的、挑出不合格的", async () => {
  const r = await admin("add", { text: "30001, 30002\n30003 30001\t012345 abc 123", note: " 群友 " });
  assert.deepEqual(r.added, ["30001", "30002", "30003"]);
  assert.deepEqual(r.invalid, ["012345", "abc", "123"]);
  assert.deepEqual((await admin("add", { text: "30001 30009" })).existed, ["30001"]);
  const { users } = await admin("list");
  assert.equal(users.find(u => u.qq === "30002").note, "群友");
});

test("名单里能看到设备数、在线数和没添加的 QQ", async () => {
  await admin("add", { text: "40001" });
  const dev = device();
  await login("40001", dev); await login("40001", dev); await login("40001");
  await login("40404"); await login("40404");
  let v = await admin("list");
  const u = v.users.find(x => x.qq === "40001");
  assert.deepEqual([u.devices, u.online, u.enabled], [2, 2, 1]);
  assert.ok(u.lastLogin > 0);
  assert.equal(v.refused.find(x => x.qq === "40404").tries, 2);
  await admin("add", { text: "40404" });
  v = await admin("list");
  assert.ok(!v.refused.some(x => x.qq === "40404"));
  assert.ok(v.log.some(l => l.action === "add" && l.qq === "40404"));
});

test("同一网络乱试太多次会被暂停，但名单里的人不受影响", async () => {
  await admin("add", { text: "50001" });
  const ip = "203.0.113.7";
  for (let i = 0; i < 20; i++) assert.equal((await login(String(600000 + i), device(), ip)).status, "unknown");
  assert.equal((await login("699999", device(), ip)).status, "locked");
  assert.equal((await login("50001", device(), ip)).status, "ok");
  assert.equal((await login("699998")).status, "unknown", "别的网络不受影响");
});

test("管理接口：没有密钥、错的密钥、别的网站都进不来", async () => {
  assert.equal((await post("/admin/api/list", {})).status, 401);
  assert.equal((await post("/admin/api/list", {}, { Authorization: "Bearer " + "0".repeat(64) })).status, 401);
  assert.equal((await post("/admin/api/list", {}, { Authorization: "Bearer " + KEY, Origin: "https://evil.example" })).status, 403);
});

test("登录链接只能用一次，换来的浏览器会话可用、可退出", async () => {
  const { code } = await admin("code");
  const own = { Origin: ORIGIN };
  const r = await post("/admin/api/enter", { code }, own);
  assert.equal(r.status, 200);
  const set = r.headers.get("set-cookie");
  assert.match(set, /HttpOnly/); assert.match(set, /Secure/); assert.match(set, /SameSite=Strict/);
  assert.equal((await post("/admin/api/enter", { code }, own)).status, 401);
  const Cookie = set.split(";")[0];
  assert.equal((await post("/admin/api/list", {}, { ...own, Cookie })).status, 200);
  assert.equal((await post("/admin/api/list", {}, { Cookie })).status, 401, "没有 Origin 的 cookie 请求不认");
  await post("/admin/api/leave", {}, { ...own, Cookie });
  assert.equal((await post("/admin/api/list", {}, { ...own, Cookie })).status, 401);
});

test("格式不对的登录请求被拒绝；管理页能打开", async () => {
  for (const bad of [{ qq: "123" }, { qq: "0123456" }, { qq: 10001 }, { qq: "1e9" }, {}])
    assert.equal((await post("/v1/login", { device: device(), nonce: device(), ...bad })).status, 400);
  assert.equal((await mf.dispatchFetch(ORIGIN + "/v1/login")).status, 404);
  const page = await mf.dispatchFetch(ORIGIN + "/admin");
  assert.equal(page.status, 200);
  assert.ok(!(await page.text()).includes("{{nonce}}"));
});

test("脚本密钥只给登录成功的人，每个版本不同", async () => {
  assert.equal((await login("70001")).key, "");
  await admin("add", { text: "70001" });
  const a = await login("70001"), b = await login("70001", device(), undefined, "1.0.0");
  assert.match(a.key, /^[0-9a-f]{64}$/); assert.match(b.key, /^[0-9a-f]{64}$/);
  assert.notEqual(a.key, b.key);
  await admin("set", { qq: "70001", enabled: false });
  assert.equal((await login("70001")).key, "");
});

test("设备数满了新电脑进不来，清空后可以；旧电脑不受影响", async () => {
  await admin("add", { text: "80001" });
  const devs = [device(), device(), device(), device(), device()];
  for (const d of devs) assert.equal((await login("80001", d)).status, "ok");
  const extra = device();
  const no = await login("80001", extra);
  assert.deepEqual([no.status, no.key], ["devices", ""]);
  assert.equal((await login("80001", devs[0])).status, "ok");
  await admin("forget", { qq: "80001" });
  assert.equal((await login("80001", extra)).status, "ok");
  assert.equal((await admin("rules", { devices: 0, min: "" })).devices, 0);
  for (let i = 0; i < 5; i++) assert.equal((await login("80001")).status, "ok");
  assert.equal((await admin("rules", { devices: -1, min: "" })).status, 400);
});

test("超过 30 天的旧设备重新登录也要占用名额", async () => {
  const qq = "80002", old = device(), current = device(), rules = (await admin("list")).rules;
  await admin("add", { text: qq });
  await admin("rules", { devices: 1, min: "" });
  try {
    assert.equal((await login(qq, old)).status, "ok");
    assert.equal((await post("/fixtures/expired", qq)).status, 200);
    const count = async () => (await admin("list")).users.find(u => u.qq === qq).devices;
    assert.equal(await count(), 0);
    assert.equal((await login(qq, current)).status, "ok");
    assert.equal((await login(qq, old)).status, "devices");
    assert.equal(await count(), 1);
    assert.equal((await post("/fixtures/expired", qq)).status, 200);
    assert.equal((await login(qq, old)).status, "ok");
    assert.equal(await count(), 1);
  } finally {
    await admin("rules", rules);
  }
});

const digest = async b => Buffer.from(await crypto.subtle.digest("SHA-256", b)).toString("hex");
/** 照 tools/seal.py 的格式做一个签过名的程序，再切块上传。skip 里的块不传 */
async function build(version, size = 1000, skip = []) {
  const body = randomBytes(size), inner = await digest(body);
  const mark = Buffer.from(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, pair.privateKey, Buffer.from(`mahjongtech-app\n${version}\n${inner}`)));
  const file = Buffer.concat([body, Buffer.from("MTSEAL1\0" + version.padEnd(16, "\0")), mark]), sha256 = await digest(file);
  const put = n => admin("part", { sha: sha256, n, data: file.subarray(n * 900_000, (n + 1) * 900_000).toString("base64") });
  for (let n = 0; n * 900_000 < file.length; n++) if (!skip.includes(n)) await put(n);
  return { file, put, info: { version, sha256, inner, seal: mark.toString("hex"), bytes: file.length, notes: "说明 " + version } };
}
const boardNow = async () => JSON.parse((await (await mf.dispatchFetch(ORIGIN + "/v1/board")).json()).body);

test("低于最低版本的要先更新", async () => {
  await admin("add", { text: "90001" });
  assert.equal((await admin("rules", { devices: 0, min: "0.10.0" })).status, 409, "还没有新版可更新时不能设");
  await admin("build-add", (await build("0.10.0")).info);
  assert.equal((await admin("build-publish", { version: "0.10.0", must: true })).ok, true);
  assert.equal((await login("90001", device(), undefined, "0.9.9")).status, "outdated");
  assert.equal((await login("90001", device(), undefined, "0.10.0")).status, "ok");
  const v = (await admin("list")).versions;
  assert.deepEqual(v.find(x => x.version === "0.10.0"), { version: "0.10.0", n: 1 });
  // 停止发放时一起解除，不然没更新的人登不进来也更新不了
  await admin("build-stop");
  assert.equal((await admin("list")).rules.min, "");
  assert.equal((await login("90001", device(), undefined, "0.9.9")).status, "ok");
});

test("补丁：上传后先存着，确认后才发放", async () => {
  const a = await build("1.2.3", 2_100_000, [1]);
  assert.equal((await admin("build-add", a.info)).error, "parts");
  await a.put(1);
  assert.equal((await admin("build-add", { ...a.info, seal: "0".repeat(128) })).error, "seal", "没签名的不收");
  assert.equal((await admin("build-add", { ...a.info, version: "1.2.4" })).error, "seal", "版本号对不上签名的不收");
  assert.equal((await admin("build-add", a.info)).ok, true);
  assert.equal((await boardNow()).release, null, "没确认前用户看不到");
  assert.equal((await admin("build-publish", { version: "9.9.9" })).status, 404);
  assert.equal((await admin("build-publish", { version: "1.2.3" })).ok, true);
  let b = await boardNow();
  assert.deepEqual([b.release.version, b.release.notes, b.history[0].version], ["1.2.3", "说明 1.2.3", "1.2.3"]);
  const r = await mf.dispatchFetch(ORIGIN + "/v1/app/" + a.info.sha256);
  assert.equal(r.headers.get("content-length"), String(a.file.length));
  assert.ok(a.file.equals(Buffer.from(await r.arrayBuffer())));
  await admin("build-edit", { version: "1.2.3", notes: "改过" });
  assert.equal((await boardNow()).release.notes, "改过");
  assert.equal((await admin("build-add", (await build("1.2.3")).info)).error, "same", "发过的版本号不能换内容");
  assert.equal((await admin("build-drop", { version: "1.2.3" })).status, 404, "正在发放的不能删");
  // 下一个补丁发放后，上一个变成发过的，可以再发回去
  const c = await build("1.3.0"); await admin("build-add", c.info);
  await admin("build-publish", { version: "1.3.0", must: true });
  const state = async () => Object.fromEntries((await admin("board")).builds.map(x => [x.version, x.state]));
  assert.deepEqual([(await state())["1.3.0"], (await state())["1.2.3"]], ["live", "past"]);
  await admin("build-publish", { version: "1.2.3" });
  assert.equal((await admin("list")).rules.min, "", "发回旧版时解除更高的最低版本");
  assert.equal((await mf.dispatchFetch(ORIGIN + "/v1/app/" + c.info.sha256)).status, 200);
  assert.equal((await admin("build-drop", { version: "1.3.0" })).ok, true);
  assert.equal((await mf.dispatchFetch(ORIGIN + "/v1/app/" + c.info.sha256)).status, 404);
  await admin("build-stop");
  assert.equal((await boardNow()).release, null);
  assert.equal((await post("/admin/api/build-publish", { version: "1.2.3" })).status, 401);
});

const apply = async (qq, member, extra = {}, key = BOT) => {
  const r = await post("/v1/qq-group/application", { group: GROUP, member: "member_" + String(member).padStart(16, "x"), qq, ...extra }, { Authorization: "Bearer " + key });
  return { http: r.status, ...(await r.json()) };
};
test("群申请：提交后要通过才能登录，重复的号码和换号都不收", async () => {
  assert.equal((await apply("7000001", "a")).status, "pending");
  assert.equal((await login("7000001")).status, "unknown");
  assert.equal((await apply("7000001", "b")).status, "exists");
  assert.equal((await apply("7000002", "a")).status, "one_each");
  const mine = (await admin("list")).applications.filter(a => a.qq === "7000001");
  assert.equal(mine.length, 1);
  assert.deepEqual((await admin("group-decision", { id: mine[0].id, decision: "approve" })).done, ["7000001"]);
  assert.equal((await login("7000001")).status, "ok");
  assert.equal((await admin("group-decision", { id: mine[0].id, decision: "approve" })).status, 404);
  assert.equal((await apply("7000001", "c")).status, "exists");
  assert.equal((await apply("7000002", "a")).status, "one_each");
  await admin("remove", { qq: "7000001" });
  assert.equal((await apply("7000001", "a")).status, "pending");
});
test("群申请：只收 5 到 12 位纯数字，别的群和错的密钥进不来", async () => {
  for (const qq of ["1234", "1234567890123", "012345", "12345a", "12345 ", "12345\n", "１２３４５", "-12345", "1e5", "https://a.cn", "12345;DROP TABLE users", "12345' OR 1=1", "", null, 12345, ["12345"], { a: 1 }])
    assert.equal((await apply(qq, "z")).http, 400, JSON.stringify(qq));
  assert.equal((await apply("7100001", "z", { group: "OTHERGROUP_000000001" })).http, 400);
  assert.equal((await apply("7100001", "z", { member: "1234567890123456789" })).http, 400);
  assert.equal((await apply("7100001", "z", {}, "0".repeat(64))).http, 401);
  assert.equal((await apply("7100001", "z", {}, KEY)).http, 401);
  assert.equal((await post("/admin/api/list", {}, { Authorization: "Bearer " + BOT })).status, 401, "机器人的密钥进不了管理接口");
});
test("全部通过只处理传来的那几条；拒绝后一天内不能再申请；刷屏会被挡住", async () => {
  for (let i = 0; i < 4; i++) await apply("720000" + i, "m" + i);
  const ids = (await admin("list")).applications.filter(a => /^720000[0-2]$/.test(a.qq)).map(a => a.id);
  await apply("7200009", "late");
  assert.deepEqual((await admin("group-decision", { ids, decision: "approve" })).done.sort(), ["7200000", "7200001", "7200002"]);
  const left = (await admin("list")).applications.map(a => a.qq);
  assert.ok(left.includes("7200003") && left.includes("7200009"));
  const bad = (await admin("list")).applications.find(a => a.qq === "7200003");
  assert.deepEqual((await admin("group-decision", { ids: [bad.id], decision: "reject" })).done, ["7200003"]);
  assert.equal((await apply("7200003", "m3")).status, "denied");
  assert.equal((await admin("group-decision", { ids: ["x"], decision: "approve" })).status, 400);
  let r; for (let i = 0; i < 6; i++) r = await apply("7200009", "spam");
  assert.equal(r.http, 429);
});

test("支持作者：图片要先传上来，打开后用户才看得到", async () => {
  const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
  const { sha } = await admin("image", { data: png.toString("base64") });
  const page = { on: false, title: "支持作者", text: "谢谢\n大家", link: "", linkText: "", pics: [{ sha, label: "微信" }] };
  assert.equal((await admin("support", { ...page, pics: [{ sha: "0".repeat(64), label: "" }] })).status, 409);
  assert.equal((await admin("support", { ...page, link: "javascript:alert(1)" })).status, 400);
  assert.equal((await admin("support", { ...page, on: true, text: "", pics: [] })).status, 400);
  assert.equal((await admin("support", page)).status, 200);
  assert.equal((await boardNow()).support, null);
  assert.equal((await admin("board")).support.text, page.text);
  assert.equal((await admin("support", { ...page, on: true })).status, 200);
  const s = (await boardNow()).support;
  assert.deepEqual([s.title, s.text, s.pics[0].label, s.on], ["支持作者", "谢谢\n大家", "微信", undefined]);
  assert.equal((await mf.dispatchFetch(ORIGIN + "/v1/img/" + sha)).status, 200);
});

test("操作记录能取到最近 1000 条，改联系方式和翻译设置也会记下来", async () => {
  await admin("settings", { contact: "QQ 1", group: "", adHint: "" });
  assert.equal((await admin("translator", { models: ["@cf/meta/llama-3.3-70b-instruct-fp8-fast"] })).models.length, 1);
  assert.equal((await admin("translator", { models: ["evil"] })).status, 400);
  const { log } = await admin("log");
  assert.ok(log.length > 2 && log.length <= 1000 && log[0].at >= log.at(-1).at);
  assert.deepEqual(log.slice(0, 2).map(l => l.action), ["translator", "settings"]);
  assert.equal((await mf.dispatchFetch(ORIGIN + "/admin/api/log", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })).status, 401);
});

test("开发端单独发放，和消费端互不影响；程序只有管理权限能下载", async () => {
  const make = async version => {
    const body = randomBytes(1000), inner = await digest(body);
    const mark = Buffer.from(await crypto.subtle.sign("Ed25519", deskPair.privateKey, Buffer.from(`riichi-desk\n${version}\n${inner}`)));
    const file = Buffer.concat([body, Buffer.from("RDSEAL1\0" + version.padEnd(16, "\0")), mark]), sha256 = await digest(file);
    await admin("part", { sha: sha256, n: 0, data: file.toString("base64") });
    return { file, info: { app: "desk", version, sha256, inner, seal: mark.toString("hex"), bytes: file.length, notes: "开发端 " + version } };
  };
  const mine = await build("5.0.0"); await admin("build-add", mine.info); await admin("build-publish", { version: "5.0.0" });
  const a = await make("1.1.1"), device = "c".repeat(32);
  assert.equal((await admin("build-add", { ...a.info, app: "consumer" })).error, "seal", "开发端的包不能传到消费端");
  assert.equal((await admin("build-add", { ...mine.info, app: "desk" })).error, "seal", "消费端的包不能传到开发端");
  assert.equal((await admin("build-add", { ...a.info, app: ["desk"] })).status, 400);
  assert.equal((await admin("build-add", a.info)).ok, true);
  assert.equal((await admin("desk", { version: "1.1.0", device })).release, null, "没确认前开发端看不到");
  assert.equal((await admin("build-publish", { app: "desk", version: "1.1.1", must: true })).ok, true);
  const got = await admin("desk", { version: "1.1.0", device });
  assert.deepEqual([got.release.version, got.history[0].notes], ["1.1.1", "开发端 1.1.1"]);
  assert.equal((await admin("list")).rules.min, "", "开发端的发放不动消费端的最低版本");
  assert.deepEqual([(await boardNow()).release.version, JSON.stringify(await boardNow()).includes(a.info.sha256)], ["5.0.0", false], "消费端看不到开发端的版本");
  const get = key => mf.dispatchFetch(ORIGIN + "/v1/app/" + a.info.sha256, { headers: key ? { Authorization: "Bearer " + key } : {} });
  assert.equal((await get()).status, 404); assert.equal((await get("0".repeat(64))).status, 404);
  assert.deepEqual(Buffer.from(await (await get(KEY)).arrayBuffer()), a.file);
  const m = await admin("board");
  assert.deepEqual([m.release.version, m.desk.release.version, m.desk.machines.map(d => d.version)], ["5.0.0", "1.1.1", ["1.1.0"]]);
  await admin("build-stop", { app: "desk" });
  assert.deepEqual([(await admin("board")).desk.release, (await boardNow()).release.version], [null, "5.0.0"]);
  assert.equal((await post("/admin/api/desk", { version: "1.1.0", device })).status, 401);
  await admin("build-stop");
});

test("镜像签名票据：PBKDF2 隐藏 QQ 号、可还原 packKey、board 带国内和海外三条线路", async () => {
  const { deriveTicketKeys, sealPackKey, buildSignedTicket } = await import("../src/mirror.js");
  const qq = "123456789";
  const k1 = await deriveTicketKeys(qq);
  assert.equal(k1.id.length, 32);
  assert.equal(k1.boxKey.length, 64);
  const rawPackKey = "a1".repeat(32);
  const sealed = await sealPackKey(rawPackKey, "1.2.0", k1.boxKey);
  assert.notEqual(sealed, rawPackKey);
  // 同一 QQ 再次异或即可还原
  assert.equal(await sealPackKey(sealed, "1.2.0", k1.boxKey), rawPackKey);
  const ticket = await buildSignedTicket({
    qq, subject: "b2".repeat(32), min: "1.0.0", versions: ["1.2.0"],
    packKeyOf: async () => rawPackKey,
    sign: async s => Buffer.from(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, pair.privateKey, Buffer.from(s))).toString("hex"),
  });
  const env = JSON.parse(ticket.envelope);
  assert.equal(env.body.includes(qq), false, "票据中不能出现明文 QQ 号");
  assert.equal(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pair.publicKey, Buffer.from(env.signature, "hex"), Buffer.from(env.body)), true);
  const b = await boardNow();
  assert.ok(Array.isArray(b.routes?.overseas) && b.routes.overseas.length >= 1);
  assert.ok(Array.isArray(b.routes?.cn_a) && b.routes.cn_a.length >= 2);
  assert.ok(Array.isArray(b.routes?.cn_b) && b.routes.cn_b.length >= 2);
  assert.equal((await admin("mirror-sync")).skipped, true);
});

test("发布核对所选 SHA 与全部分片，安装前按随机数确认发放或撤回", async () => {
  const a = await build("7.0.1"), { version, sha256 } = a.info;
  const change = () => admin("part", { sha: sha256, n: 0, data: Buffer.alloc(a.file.length).toString("base64") });
  const publish = () => admin("build-publish", { version, sha256, must: true });
  assert.equal((await admin("build-add", a.info)).ok, true);
  assert.equal((await admin("build-publish", { version, sha256: "0".repeat(64) })).error, "same");
  await change();
  assert.equal((await publish()).error, "parts");
  assert.equal((await admin("list")).rules.min, "");
  await a.put(0);
  assert.equal((await publish()).ok, true);
  await change();
  const data = await mf.dispatchFetch(ORIGIN + "/v1/app/" + sha256);
  assert.ok(a.file.equals(Buffer.from(await data.arrayBuffer())), "发布后分片不能被覆盖");
  const check = async () => {
    const nonce = device();
    const r = await mf.dispatchFetch(ORIGIN + "/v1/board?check=" + nonce);
    assert.equal(r.headers.get("Cache-Control"), "no-store");
    const { body, signature } = await r.json();
    assert.ok(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pair.publicKey, Buffer.from(signature, "hex"), Buffer.from(body)));
    const reply = JSON.parse(body);
    assert.deepEqual([reply.kind, reply.check], ["release", nonce]);
    return reply.release;
  };
  assert.equal((await mf.dispatchFetch(ORIGIN + "/v1/board?check=bad")).status, 400);
  assert.equal((await check()).sha256, sha256);
  assert.equal((await admin("build-stop")).ok, true);
  assert.equal(await check(), null);
  assert.equal((await admin("build-drop", { version })).ok, true);
  assert.equal((await admin("build-add", (await build(version)).info)).error, "same");
});

test("重新发放最老的补丁时保留其文件，历史清理只淘汰非当前版本", async () => {
  const builds = [];
  for (let i = 1; i <= 7; i++) builds.push(await build("8.0." + i));
  const history = builds.map(({ info }, i) => ({ ...info, at: i + 1, uploaded: i + 1 })).reverse();
  assert.equal((await post("/fixtures/history", history)).status, 200);
  const { info, file } = builds[0];
  assert.equal((await admin("build-publish", { version: info.version, sha256: info.sha256 })).ok, true);
  const current = (await admin("board")).builds;
  assert.equal(current.filter(b => b.state === "past").length, 5);
  assert.equal(current.find(b => b.state === "live").version, info.version);
  const download = await mf.dispatchFetch(ORIGIN + "/v1/app/" + info.sha256);
  assert.ok(file.equals(Buffer.from(await download.arrayBuffer())));
  assert.equal((await mf.dispatchFetch(ORIGIN + "/v1/app/" + builds[1].info.sha256)).status, 404);
  assert.equal((await admin("build-add", (await build(builds[1].info.version)).info)).error, "same");
  assert.equal((await admin("build-stop")).ok, true);
  assert.equal((await admin("board")).builds.length, 5);
});
