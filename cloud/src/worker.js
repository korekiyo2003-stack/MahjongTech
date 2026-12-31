// 麻将科技登录服务。
//   POST /v1/login     消费端：QQ 号在名单里就放行，返回带签名的结果
//   GET  /v1/board     消费端首页：公告、广告位、免费模型、新闻（带签名）
//   GET  /v1/img/<sha> 公告和广告的图片
//   GET  /v1/app/<sha> 新版程序
//   GET  /admin        管理页
//   POST /admin/api/*  管理页用的接口
// 名单、设备、记录都在 Ledger 这一个 Durable Object 的 SQLite 里；公告和新闻在 Board，见 board.js。
import { DurableObject } from "cloudflare:workers";
import { Board } from "./board.js";
import { syncMirror } from "./mirror.js";
import PAGE from "./admin.html";

const MIN = 60_000, DAY = 86_400_000;
const LEASE_S = 600;        // 一次放行的有效期（秒）
const BEAT_S = 240;         // 消费端每隔多久复查一次（秒）
const ONLINE = 6 * MIN;     // 最近这么久有复查就算在线
const CODE_TTL = 10 * MIN;  // 管理页登录链接的有效期
const ADMIN_TTL = 30 * DAY; // 管理页登录保持时间
const COOKIE = "__Host-mj_admin";

const enc = new TextEncoder();
const hex = b => Array.from(new Uint8Array(b), x => x.toString(16).padStart(2, "0")).join("");
const random = n => hex(crypto.getRandomValues(new Uint8Array(n)));
const sha = async s => hex(await crypto.subtle.digest("SHA-256", enc.encode(s)));
const isQQ = s => typeof s === "string" && /^[1-9]\d{4,11}$/.test(s);
const isVersion = s => typeof s === "string" && /^\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(s);
const below = (a, b) => { const x = a.split(".").map(Number), y = b.split(".").map(Number); for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] < y[i]; return false; };
const isHex64 = s => typeof s === "string" && /^[0-9a-f]{64}$/.test(s);
// 腾讯给机器人的群和成员编号，不是数字群号
const isOpenId = s => typeof s === "string" && /^[A-Za-z0-9_-]{16,128}$/.test(s) && !/^\d+$/.test(s);
const isHex32 = s => typeof s === "string" && /^[0-9a-f]{32}$/.test(s);

class Fault extends Error {
  constructor(status, code) { super(code); this.status = status; this.code = code; }
}

function json(value, status = 200, headers = {}) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", ...headers },
  });
}

async function body(request, limit) {
  if (!/^application\/json\b/i.test(request.headers.get("content-type") ?? "")) throw new Fault(415, "json_only");
  if (Number(request.headers.get("content-length") ?? 0) > limit) throw new Fault(413, "too_large");
  const text = await request.text();
  if (text.length > limit) throw new Fault(413, "too_large");
  let value;
  try { value = JSON.parse(text); } catch { throw new Fault(400, "bad_json"); }
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Fault(400, "bad_json");
  return value;
}

// 管理页自己的版本。页面开着的时候重新部署了，页面会提示刷新
let mark;
const pageMark = () => (mark ??= sha(PAGE).then(h => h.slice(0, 12)));

let signer, pepper;
const unb64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
async function sign(env, text) {
  signer ??= crypto.subtle.importKey("pkcs8", unb64(env.SIGNING_PKCS8), { name: "ECDSA", namedCurve: "P-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, await signer, enc.encode(text)));
}
/** 核对 build.ps1 在程序末尾签的名，用的是同一把密钥的公钥 */
async function sealed(env, text, mark) {
  const ec = { name: "ECDSA", namedCurve: "P-256" };
  const { x, y } = await crypto.subtle.exportKey("jwk", await crypto.subtle.importKey("pkcs8", unb64(env.SIGNING_PKCS8), ec, true, ["sign"]));
  const key = await crypto.subtle.importKey("jwk", { kty: "EC", crv: "P-256", x, y }, ec, false, ["verify"]);
  return crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, Uint8Array.from(mark.match(/../g), h => parseInt(h, 16)), enc.encode(text));
}
/** 核对开发端 package.ps1 签的名。这把是站长公钥，和 riichi_feed.py 里的 OWNER_PUBKEY 一样 */
const DESK_KEY = "DseyZ8aliCfJmuUPKH8zUmkhQAaD4L+hLgqeUmBqg40=";
async function deskSealed(env, text, mark) {
  const key = await crypto.subtle.importKey("raw", unb64(env.DESK_KEY ?? DESK_KEY), { name: "Ed25519" }, false, ["verify"]);
  return crypto.subtle.verify({ name: "Ed25519" }, key, Uint8Array.from(mark.match(/../g), h => parseInt(h, 16)), enc.encode(text));
}
// 同一个 QQ 永远得到同一个 subject，删掉再加回来也能找到本机原来的资料。
async function subjectOf(env, qq) {
  pepper ??= crypto.subtle.importKey("raw", enc.encode(env.SUBJECT_PEPPER), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", await pepper, enc.encode("qq:" + qq)));
}

// 消费端里的功能脚本是加密的，每个版本一把钥匙，只随「放行」的答复发出去。
let packer;
async function packKey(env, version) {
  packer ??= crypto.subtle.importKey("raw", enc.encode(env.PACK_SECRET), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", await packer, enc.encode("pack:" + version)));
}

export class Ledger extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    for (const statement of [
      "CREATE TABLE IF NOT EXISTS users(qq TEXT PRIMARY KEY, note TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, created INTEGER NOT NULL, last_login INTEGER NOT NULL DEFAULT 0)",
      "CREATE TABLE IF NOT EXISTS devices(qq TEXT NOT NULL, device TEXT NOT NULL, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, place TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '', PRIMARY KEY(qq, device)) WITHOUT ROWID",
      "CREATE TABLE IF NOT EXISTS refused(qq TEXT PRIMARY KEY, tries INTEGER NOT NULL, last INTEGER NOT NULL, place TEXT NOT NULL DEFAULT '') WITHOUT ROWID",
      "CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, action TEXT NOT NULL, qq TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '')",
      "CREATE TABLE IF NOT EXISTS limits(bucket TEXT PRIMARY KEY, count INTEGER NOT NULL, expires INTEGER NOT NULL) WITHOUT ROWID",
      "CREATE TABLE IF NOT EXISTS conf(k TEXT PRIMARY KEY, v TEXT NOT NULL) WITHOUT ROWID",
      // 群申请。member 是成员编号的摘要；device 是早期口令申请留下的列，现在固定为空
      "CREATE TABLE IF NOT EXISTS group_pairs(digest TEXT PRIMARY KEY,code TEXT NOT NULL UNIQUE,qq TEXT NOT NULL,device TEXT NOT NULL,member TEXT NOT NULL DEFAULT '',status TEXT NOT NULL,created INTEGER NOT NULL,expires INTEGER NOT NULL) WITHOUT ROWID",
      "CREATE INDEX IF NOT EXISTS group_pairs_qq ON group_pairs(qq,status)",
      "CREATE INDEX IF NOT EXISTS group_pairs_member ON group_pairs(member,status)",
      "CREATE TABLE IF NOT EXISTS admin(digest TEXT PRIMARY KEY, kind TEXT NOT NULL, expires INTEGER NOT NULL) WITHOUT ROWID",
    ]) this.sql.exec(statement);
  }
  all(sql, ...args) { return this.sql.exec(sql, ...args).toArray(); }
  one(sql, ...args) { return this.all(sql, ...args)[0]; }
  note(action, qq = "", detail = "") {
    this.sql.exec("INSERT INTO log(at, action, qq, detail) VALUES(?,?,?,?)", Date.now(), action, qq, detail);
    this.sql.exec("DELETE FROM log WHERE id <= (SELECT max(id) FROM log) - 1000");
  }

  /** devices：一个 QQ 号 30 天内最多几台电脑，0 = 不限；min：低于这个版本的要先更新 */
  rules(v) {
    if (v) this.sql.exec("INSERT INTO conf VALUES('rules',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", JSON.stringify(v));
    const r = this.one("SELECT v FROM conf WHERE k='rules'");
    return { devices: 5, min: "", ...(r ? JSON.parse(r.v) : {}) };
  }
  forget(qq) { return this.sql.exec("DELETE FROM devices WHERE qq=?", qq).rowsWritten; }

  login({ qq, device, ip, place, version }) {
    const now = Date.now();
    const bucket = "refused:" + ip;
    const limit = this.one("SELECT count, expires FROM limits WHERE bucket=?", bucket);
    const user = this.one("SELECT enabled, last_login FROM users WHERE qq=?", qq);
    if (!user || !user.enabled) {
      // 只对失败计数，同一个网络下的正常用户不受影响。
      if (limit && limit.expires > now && limit.count >= 20) return "locked";
      this.sql.exec("DELETE FROM limits WHERE expires<=?", now);
      this.sql.exec("INSERT INTO limits VALUES(?,1,?) ON CONFLICT(bucket) DO UPDATE SET count=count+1", bucket, now + 10 * MIN);
      if (user) return "disabled";
      this.sql.exec("INSERT INTO refused VALUES(?,1,?,?) ON CONFLICT(qq) DO UPDATE SET tries=tries+1, last=excluded.last, place=excluded.place", qq, now, place);
      this.sql.exec("DELETE FROM refused WHERE qq NOT IN (SELECT qq FROM refused ORDER BY last DESC LIMIT 100)");
      return "unknown";
    }
    const rules = this.rules();
    if (rules.min && (!version || below(version, rules.min))) return "outdated";
    const seen = this.one("SELECT last_seen FROM devices WHERE qq=? AND device=?", qq, device);
    const cutoff = now - 30 * DAY;
    if (!seen || seen.last_seen <= cutoff) {
      if (rules.devices && this.one("SELECT count(*) AS n FROM devices WHERE qq=? AND last_seen>?", qq, cutoff).n >= rules.devices) {
        this.note("devices", qq, "设备数已满，新电脑没有放行");
        return "devices";
      }
      this.sql.exec("INSERT INTO devices VALUES(?,?,?,?,?,?) ON CONFLICT(qq,device) DO UPDATE SET last_seen=excluded.last_seen, place=excluded.place, version=excluded.version", qq, device, now, now, place, version);
      this.sql.exec("DELETE FROM devices WHERE qq=? AND device NOT IN (SELECT device FROM devices WHERE qq=? ORDER BY last_seen DESC LIMIT 50)", qq, qq);
      this.note("login", qq, place);
    } else if (now - seen.last_seen > 3 * MIN) {
      this.sql.exec("UPDATE devices SET last_seen=?, place=?, version=? WHERE qq=? AND device=?", now, place, version, qq, device);
    }
    if (now - user.last_login > 3 * MIN) this.sql.exec("UPDATE users SET last_login=? WHERE qq=?", now, qq);
    return "ok";
  }

  // 管理页登录：本机的入口程序用管理密钥换一个一次性链接，链接再换成浏览器会话。
  issue(kind, digest, ttl) {
    const now = Date.now();
    this.sql.exec("DELETE FROM admin WHERE expires<=?", now);
    this.sql.exec("INSERT INTO admin VALUES(?,?,?)", digest, kind, now + ttl);
  }
  redeem(digest) {
    const row = this.one("SELECT expires FROM admin WHERE digest=? AND kind='code'", digest);
    this.sql.exec("DELETE FROM admin WHERE digest=? AND kind='code'", digest);
    return !!row && row.expires > Date.now();
  }
  session(digest) {
    const row = this.one("SELECT expires FROM admin WHERE digest=? AND kind='session'", digest);
    return !!row && row.expires > Date.now();
  }
  leave(digest) { this.sql.exec("DELETE FROM admin WHERE digest=?", digest); }

  list() {
    const now = Date.now();
    return {
      now,
      users: this.all(
        "SELECT u.qq, u.note, u.enabled, u.created, u.last_login AS lastLogin, count(d.device) AS devices, " +
        "coalesce(sum(d.last_seen > ?), 0) AS online FROM users u LEFT JOIN devices d ON d.qq=u.qq AND d.last_seen>? GROUP BY u.qq ORDER BY u.created DESC, u.qq",
        now - ONLINE, now - 30 * DAY),
      refused: this.all("SELECT qq, tries, last, place FROM refused ORDER BY last DESC LIMIT 50"),
      applications: this.all("SELECT code AS id, qq, created FROM group_pairs WHERE status='pending' AND expires>? ORDER BY created LIMIT 300", now),
      rules: this.rules(),
      // 最近 30 天用过的电脑各是什么版本，看更新到了多少台
      versions: this.all("SELECT version, count(*) AS n FROM devices WHERE last_seen>? AND version<>'' GROUP BY version", now - 30 * DAY),
      log: this.all("SELECT at, action, qq, detail FROM log ORDER BY id DESC LIMIT 100"),
    };
  }
  history() { return this.all("SELECT at, action, qq, detail FROM log ORDER BY id DESC LIMIT 1000"); }
  enabledUsers() { return this.all("SELECT qq FROM users WHERE enabled=1 ORDER BY qq").map(r => r.qq); }
  add(list, note) {
    const now = Date.now(), added = [], existed = [];
    this.ctx.storage.transactionSync(() => {
      for (const qq of list) {
        if (this.one("SELECT 1 AS x FROM users WHERE qq=?", qq)) { existed.push(qq); continue; }
        this.sql.exec("INSERT INTO users(qq, note, created) VALUES(?,?,?)", qq, note, now);
        this.sql.exec("DELETE FROM refused WHERE qq=?", qq);
        this.sql.exec("DELETE FROM group_pairs WHERE qq=? AND status<>'approved'", qq);
        this.note("add", qq, note);
        added.push(qq);
      }
    });
    return { added, existed };
  }
  set(qq, { enabled, note }) {
    const user = this.one("SELECT enabled, note FROM users WHERE qq=?", qq);
    if (!user) return false;
    if (enabled !== undefined && Number(enabled) !== user.enabled) {
      this.sql.exec("UPDATE users SET enabled=? WHERE qq=?", Number(enabled), qq);
      this.note(enabled ? "enable" : "disable", qq);
    }
    if (note !== undefined && note !== user.note) {
      this.sql.exec("UPDATE users SET note=? WHERE qq=?", note, qq);
      this.note("note", qq, note);
    }
    return true;
  }
  remove(qq) {
    const user = this.one("SELECT note FROM users WHERE qq=?", qq);
    if (!user) return false;
    this.ctx.storage.transactionSync(() => {
      this.sql.exec("DELETE FROM users WHERE qq=?", qq);
      this.sql.exec("DELETE FROM devices WHERE qq=?", qq);
      this.sql.exec("DELETE FROM group_pairs WHERE qq=?", qq); // 删掉的人想回来，要重新申请、重新通过
      this.note("remove", qq, user.note);
    });
    return true;
  }
  dismiss(qq) { this.sql.exec("DELETE FROM refused WHERE qq=?", qq); }

  // ---- 群里 @ 机器人发 QQ 号的申请。机器人只能提交，不能通过。
  quota(bucket, max, ttl) {
    const now = Date.now();
    this.sql.exec("DELETE FROM limits WHERE expires<=?", now);
    if ((this.one("SELECT count FROM limits WHERE bucket=?", bucket)?.count ?? 0) >= max) return false;
    this.sql.exec("INSERT INTO limits VALUES(?,1,?) ON CONFLICT(bucket) DO UPDATE SET count=count+1", bucket, now + ttl);
    return true;
  }
  apply({ qq, member, id, digest }) {
    const now = Date.now();
    return this.ctx.storage.transactionSync(() => {
      if (!this.quota("apply:" + member, 5, 10 * MIN)) return "locked";
      this.sql.exec("DELETE FROM group_pairs WHERE status<>'approved' AND expires<=?", now);
      if (this.one("SELECT 1 AS x FROM users WHERE qq=?", qq)) return "exists";
      // 一个号码只能申请一次，一个群成员也只能有一个号码
      const old = this.one("SELECT status, qq FROM group_pairs WHERE (qq=? OR member=?) AND status IN ('approved','pending','denied') ORDER BY qq=? DESC LIMIT 1", qq, member, qq);
      if (old) return old.status === "denied" ? "denied" : old.qq === qq ? "exists" : "one_each";
      if (this.one("SELECT count(*) AS n FROM group_pairs WHERE status='pending'").n >= 300 || !this.quota("apply:all", 200, 60 * MIN)) return "locked";
      this.sql.exec("INSERT INTO group_pairs(digest,code,qq,device,member,status,created,expires) VALUES(?,?,?,'',?,'pending',?,?)", digest, id, qq, member, now, now + 7 * DAY);
      return "pending";
    });
  }
  /** 只处理传进来的这几条，管理页打开之后才到的不会被一起通过 */
  decide(ids, pass) {
    const now = Date.now(), done = [];
    this.ctx.storage.transactionSync(() => {
      for (const id of ids) {
        const p = this.one("SELECT qq FROM group_pairs WHERE code=? AND status='pending' AND expires>?", id, now);
        if (!p) continue;
        if (pass) {
          this.sql.exec("INSERT INTO users(qq, note, created) VALUES(?,'群申请',?) ON CONFLICT(qq) DO NOTHING", p.qq, now);
          this.sql.exec("DELETE FROM refused WHERE qq=?", p.qq);
          this.sql.exec("UPDATE group_pairs SET status='approved', expires=? WHERE code=?", Number.MAX_SAFE_INTEGER, id);
        } else this.sql.exec("UPDATE group_pairs SET status='denied', expires=? WHERE code=?", now + DAY, id);
        this.note(pass ? "pass" : "reject", p.qq);
        done.push(p.qq);
      }
    });
    return done;
  }
}

export { Board };
const ledger = env => env.LEDGER.get(env.LEDGER.idFromName("main"));
const board = env => env.BOARD.get(env.BOARD.idFromName("main"));

async function readBoard(env, check) {
  // 安装前只确认当前的发放记录，并把请求随机数包含在签名内。
  if (check !== null) {
    if (!isHex32(check)) throw new Fault(400, "bad_input");
    const body = JSON.stringify({ kind: "release", check, release: await board(env).release() });
    return json({ body, signature: await sign(env, body) }, 200, { "Cache-Control": "no-store" });
  }
  const text = JSON.stringify(await board(env).view());
  return json({ body: text, signature: await sign(env, text) }, 200, { "Cache-Control": "public, max-age=30" });
}
async function runMirrorSync(env) {
  if (!env.MIRROR_TOKEN) return { ok: true, skipped: true };
  const db = ledger(env), bd = board(env);
  const [users, rules, view, builds, images] = await Promise.all([
    db.enabledUsers(), db.rules(), bd.view(), bd.builds("consumer"), bd.mirrorImages(),
  ]);
  const text = JSON.stringify(view);
  const boardEnvelope = JSON.stringify({ body: text, signature: await sign(env, text) });
  const versions = [...new Set(["1.0.1", "1.1.0", "1.2.0", "1.2.1", "1.2.2", "1.3.0", "1.3.1", "1.3.2", "1.3.3", "1.3.4", "1.3.5", "1.3.6", "1.3.7", "1.3.8", "1.3.9", "1.3.10", ...builds.map(b => b.version)])];
  return syncMirror({
    env, boardEnvelope, users, min: rules.min, versions, images,
    packKeyOf: v => packKey(env, v),
    subjectOf: qq => subjectOf(env, qq),
    sign: s => sign(env, s),
  });
}
/** 一块一块从存储里取，边取边发，不把整个程序放进内存 */
async function readApp(request, env, sha) {
  const desk = await board(env).isDesk(sha);
  if (desk && !(await isAdmin(request, env, ledger(env)))) throw new Fault(404, "not_found");
  const info = await board(env).part(sha, -1);
  if (!info) throw new Fault(404, "not_found");
  let n = 0;
  const stream = new ReadableStream({
    async pull(c) {
      if (n === info.count) return c.close();
      c.enqueue(new Uint8Array(await board(env).part(sha, n++)));
    },
  });
  // 长度固定，消费端才能显示进度
  return new Response(stream.pipeThrough(new FixedLengthStream(info.bytes)), { headers: { "Content-Type": "application/octet-stream", "Cache-Control": desk ? "private, no-store" : "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff" } });
}
async function readImage(env, sha) {
  const found = await board(env).image(sha);
  if (!found) throw new Fault(404, "not_found");
  return new Response(found.bytes, { headers: { "Content-Type": found.type, "Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'" } });
}

/** 管理页提交的公告、广告、模型：只收认识的字段，链接只能是 https。 */
function postOf(q, need) {
  const text = (v, max, must) => { need(v === undefined || typeof v === "string"); const t = (v ?? "").trim(); need(t.length <= max && (!must || t)); return t; };
  const link = v => { const t = text(v, 600); need(!t || /^https:\/\/[^\s"<>]+$/.test(t)); return t; };
  const until = q.until ? Number(q.until) : 0;
  const start = q.from ? Number(q.from) : 0;
  need(Number.isFinite(until) && Number.isFinite(start) && (!until || until > start) && ["notice", "ad", "model"].includes(q.kind));
  const data = { title: text(q.title, 120, true), text: text(q.text, 4000), link: link(q.link), until, ...(start && { from: start }) };
  if (q.kind !== "model") {
    const image = text(q.image, 64);
    need(!image || /^[0-9a-f]{64}$/.test(image));
    data.image = image;
  }
  if (q.kind === "notice") { data.level = ["info", "update", "warn"].includes(q.level) ? q.level : "info"; }
  if (q.kind !== "model") data.pin = !!q.pin;
  if (q.kind === "model") {
    const urls = String(q.urls ?? "").split(/\s+/).filter(Boolean).map(link);
    data.sha256 = text(q.sha256, 64, true).toLowerCase();
    data.bytes = Number(q.bytes);
    data.file = text(q.file, 80, true);
    need(urls.length > 0 && urls.length <= 4 && /^[0-9a-f]{64}$/.test(data.sha256) && Number.isSafeInteger(data.bytes) && data.bytes > 0 && data.bytes < 4e9);
    need(/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(data.file) && !data.file.includes(".."));
    Object.assign(data, { urls, version: text(q.version, 40), players: Number(q.players) === 3 ? 3 : 4, license: text(q.license, 80), use: q.use === "review" ? "review" : "file" });
  }
  return { id: text(q.id, 64), kind: q.kind, data, rank: data.pin ? 1 : 0, enabled: q.enabled === false ? 0 : 1 };
}

async function login(request, env) {
  const { qq, device, nonce, version } = await body(request, 1024);
  if (!isQQ(qq) || !isHex32(device) || !isHex32(nonce)) throw new Fault(400, "bad_input");
  const status = await ledger(env).login({
    qq, device,
    ip: await sha("ip:" + (request.headers.get("cf-connecting-ip") ?? "")),
    place: request.cf?.country ?? "",
    version: isVersion(version) ? version : "",
  });
  const ok = status === "ok";
  const text = JSON.stringify({
    nonce, device, qq, status,
    subject: ok ? await subjectOf(env, qq) : "",
    lease: ok ? LEASE_S : 0,
    beat: ok ? BEAT_S : 0,
    key: ok && isVersion(version) ? await packKey(env, version) : "",
  });
  return json({ body: text, signature: await sign(env, text) });
}

// 机器人专用的入口，有自己的密钥，只认一个群
async function groupApply(request, env) {
  if (!isHex64(env.QQ_BOT_INGRESS_KEY) || !isOpenId(env.QQ_GROUP_OPENID)) throw new Fault(503, "qq_unconfigured");
  const bearer = (request.headers.get("authorization") ?? "").match(/^Bearer ([0-9a-f]{64})$/)?.[1];
  if (!bearer || (await sha("bot:" + bearer)) !== (await sha("bot:" + env.QQ_BOT_INGRESS_KEY))) throw new Fault(401, "qq_bot_auth");
  const { group, member, qq } = await body(request, 1024);
  if (group !== env.QQ_GROUP_OPENID || !isOpenId(member) || !isQQ(qq)) throw new Fault(400, "bad_input");
  // 只存成员编号的摘要，不存原始编号和群消息
  const key = await crypto.subtle.importKey("raw", enc.encode(env.SUBJECT_PEPPER), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const who = hex(await crypto.subtle.sign("HMAC", key, enc.encode("group:" + group + ":" + member)));
  const status = await ledger(env).apply({ qq, member: who, id: random(16), digest: random(32) });
  return json({ status }, status === "locked" ? 429 : 200);
}

const cookieOf = request => {
  const found = (request.headers.get("cookie") ?? "").split(/;\s*/).find(c => c.startsWith(COOKIE + "="));
  return found?.slice(COOKIE.length + 1) ?? "";
};
const setCookie = (value, age) => `${COOKIE}=${value}; Path=/; Max-Age=${age}; Secure; HttpOnly; SameSite=Strict`;

const APPS = { consumer: "消费端", desk: "开发端" };
/** 已登录的管理页，或者带着管理密钥的本机程序 */
async function isAdmin(request, env, db) {
  const bearer = (request.headers.get("authorization") ?? "").match(/^Bearer ([0-9a-f]{64})$/)?.[1];
  if (bearer) return (await sha("key:" + bearer)) === (await sha("key:" + env.ADMIN_KEY)) && "key";
  const cookie = cookieOf(request);
  return /^[0-9a-f]{64}$/.test(cookie) && await db.session(await sha("session:" + cookie));
}
async function admin(request, env, op, origin) {
  const db = ledger(env);
  const q = await body(request, op === "tweets" ? 4_000_000 : op === "image" || op === "part" ? 1_500_000 : 65536);
  // 浏览器一定会带 Origin；本机入口程序不带，它靠管理密钥。
  const from = request.headers.get("origin");
  if (from !== null && from !== origin) throw new Fault(403, "origin");

  if (op === "enter") {
    if (typeof q.code !== "string" || !/^[0-9a-f]{64}$/.test(q.code) || !(await db.redeem(await sha("code:" + q.code)))) throw new Fault(401, "code");
    const token = random(32);
    await db.issue("session", await sha("session:" + token), ADMIN_TTL);
    return json({ ok: true }, 200, { "Set-Cookie": setCookie(token, ADMIN_TTL / 1000) });
  }

  // 靠登录状态进来的必须是自己的页面发出的
  const cookie = cookieOf(request);
  const who = await isAdmin(request, env, db);
  if (!who || (who !== "key" && from !== origin)) throw new Fault(401, "signed_out");

  const need = ok => { if (!ok) throw new Fault(400, "bad_input"); };
  const notesOf = v => { need(v === undefined || typeof v === "string"); return (v ?? "").trim().slice(0, 4000); };
  const noteOf = v => { need(typeof v === "string" && v.length <= 100); return v.trim(); };
  // 软件更新分消费端和开发端两条线，不写就是消费端
  const app = q.app ?? "consumer";
  if (op.startsWith("build-")) need(app === "consumer" || app === "desk");
  switch (op) {
    case "code": {
      const code = random(32);
      await db.issue("code", await sha("code:" + code), CODE_TTL);
      return json({ code });
    }
    case "leave":
      await db.leave(await sha("session:" + cookie));
      return json({ ok: true }, 200, { "Set-Cookie": setCookie("", 0) });
    case "list":
      return json({ ...(await db.list()), page: await pageMark() });
    case "log":
      return json({ log: await db.history() });
    case "add": {
      need(typeof q.text === "string");
      const words = [...new Set(q.text.split(/[^0-9A-Za-z]+/).filter(Boolean))];
      need(words.length > 0 && words.length <= 500);
      const invalid = words.filter(w => !isQQ(w));
      return json({ ...(await db.add(words.filter(isQQ), noteOf(q.note ?? ""))), invalid });
    }
    case "set":
      need(isQQ(q.qq) && (q.enabled === undefined || typeof q.enabled === "boolean"));
      if (!(await db.set(q.qq, { enabled: q.enabled, note: q.note === undefined ? undefined : noteOf(q.note) }))) throw new Fault(404, "no_user");
      return json({ ok: true });
    case "remove":
      need(isQQ(q.qq));
      if (!(await db.remove(q.qq))) throw new Fault(404, "no_user");
      return json({ ok: true });
    case "group-decision": {
      const ids = q.ids ?? [q.id];
      need(Array.isArray(ids) && ids.length > 0 && ids.length <= 300 && ids.every(isHex32) && ["approve", "reject"].includes(q.decision));
      const done = await db.decide(ids, q.decision === "approve");
      if (!done.length) throw new Fault(404, "no_apply");
      return json({ ok: true, done });
    }
    case "forget":
      need(isQQ(q.qq));
      await db.forget(q.qq);
      await db.note("forget", q.qq);
      return json({ ok: true });
    case "rules": {
      need(Number.isInteger(q.devices) && q.devices >= 0 && q.devices <= 50 && (q.min === "" || isVersion(q.min)));
      // 最低版本不能高过正在提供的版本，否则所有人都登不进来也更新不了
      if (q.min) { const r = (await board(env).manage()).release; if (!r || below(r.version, q.min)) throw new Fault(409, "min_high"); }
      await db.note("rules", "", `每个 QQ 号最多 ${q.devices || "不限"} 台，最低版本 ${q.min || "不限"}`);
      return json(await db.rules({ devices: q.devices, min: q.min }));
    }
    // 补丁：程序切成小块传上来，build-add 登记，build-publish 才发给消费端。消费端下载后按签过名的 SHA-256 核对。
    case "part": {
      need(/^[0-9a-f]{64}$/.test(q.sha ?? "") && Number.isInteger(q.n) && q.n >= 0 && q.n < 64 && typeof q.data === "string" && /^[A-Za-z0-9+/]+=*$/.test(q.data));
      const bytes = unb64(q.data);
      need(bytes.length <= 1_000_000);
      await board(env).savePart(q.sha, q.n, bytes.buffer);
      return json({ ok: true });
    }
    case "build-add": {
      const v = { version: q.version, sha256: q.sha256, bytes: q.bytes, notes: notesOf(q.notes) };
      need(isVersion(v.version) && isHex64(v.sha256) && isHex64(q.inner) && /^[0-9a-f]{128}$/.test(q.seal ?? "") && Number.isSafeInteger(v.bytes) && v.bytes > 0);
      // 没有 build.ps1 签名的程序消费端不会装，这里先挡住，免得发出去才发现
      if (!(app === "desk" ? await deskSealed(env, `riichi-desk\n${v.version}\n${q.inner}`, q.seal) : await sealed(env, `mahjongtech-app\n${v.version}\n${q.inner}`, q.seal))) throw new Fault(409, "seal");
      const bad = await board(env).addBuild(v, app);
      if (bad) throw new Fault(409, bad);
      await db.note("release", "", APPS[app] + " 上传 " + v.version);
      return json({ ok: true });
    }
    case "build-edit":
      need(isVersion(q.version));
      if (!(await board(env).editBuild(q.version, notesOf(q.notes), app))) throw new Fault(404, "no_build");
      return json({ ok: true });
    case "build-publish": {
      need(isVersion(q.version) && (q.must === undefined || typeof q.must === "boolean") && (q.sha256 === undefined || isHex64(q.sha256)));
      const result = await board(env).publishBuild(q.version, app, q.sha256);
      if (!result) throw new Fault(404, "no_build");
      if (result !== true) throw new Fault(409, result);
      if (app === "desk") { await db.note("release", "", "开发端 发放 " + q.version); return json({ ok: true }); }
      const rules = await db.rules();
      // 最低版本不能高过正在发放的版本，否则大家登不进来也更新不了
      if (q.must) await db.rules({ ...rules, min: q.version });
      else if (rules.min && below(q.version, rules.min)) await db.rules({ ...rules, min: "" });
      await db.note("release", "", "消费端 发放 " + q.version + (q.must ? "，必须更新" : ""));
      return json({ ok: true });
    }
    case "build-stop": {
      await board(env).stopBuild(app);
      if (app === "desk") { await db.note("release", "", "开发端 停止发放"); return json({ ok: true }); }
      const rules = await db.rules();
      if (rules.min) await db.rules({ ...rules, min: "" });
      await db.note("release", "", "消费端 停止发放");
      return json({ ok: true });
    }
    case "build-drop":
      need(isVersion(q.version));
      if (!(await board(env).dropBuild(q.version, app))) throw new Fault(404, "no_build");
      await db.note("release", "", APPS[app] + " 删除 " + q.version);
      return json({ ok: true });
    // 开发端定时来问有没有新版，顺便报自己的版本
    case "desk":
      need(isVersion(q.version) && isHex32(q.device));
      return json(await board(env).desk(q.device, q.version));
    case "dismiss":
      need(isQQ(q.qq));
      await db.dismiss(q.qq);
      return json({ ok: true });

    case "board":
      return json(await board(env).manage());
    case "post": {
      const post = postOf(q, need);
      const id = await board(env).savePost(post);
      await db.note("post", "", { notice: "公告", ad: "广告位", model: "免费模型" }[q.kind] + "：" + post.data.title);
      return json({ ok: true, id });
    }
    case "order":
      need(Array.isArray(q.ids) && q.ids.length > 0 && q.ids.length <= 200 && q.ids.every(x => typeof x === "string" && x.length <= 64));
      await board(env).orderPosts("ad", q.ids);
      await db.note("post", "", "调整广告位顺序");
      return json({ ok: true });
    case "unpost":
      need(typeof q.id === "string");
      if (!(await board(env).removePost(q.id))) throw new Fault(404, "no_post");
      await db.note("unpost", "", String(q.title ?? "").slice(0, 100));
      return json({ ok: true });
    case "image": {
      need(typeof q.data === "string" && /^[A-Za-z0-9+/]+=*$/.test(q.data));
      const bytes = unb64(q.data);
      const type = bytes[0] === 0xff && bytes[1] === 0xd8 ? "image/jpeg" : bytes[0] === 0x89 && bytes[1] === 0x50 ? "image/png" : bytes[0] === 0x52 && bytes[8] === 0x57 ? "image/webp" : "";
      need(type && bytes.length <= 1_000_000);
      const sha = hex(await crypto.subtle.digest("SHA-256", bytes));
      await board(env).saveImage(sha, type, bytes.buffer);
      return json({ sha });
    }
    case "grab": {
      // 按链接取图，交给管理页裁剪。只取公开网站上的图片，最多 8 MB。
      const url = typeof q.url === "string" && q.url.length <= 2000 && URL.canParse(q.url) ? new URL(q.url) : null;
      need(url && url.protocol === "https:" && !url.port && !url.username && /\.[a-z]{2,}$/i.test(url.hostname));
      let got;
      try { got = await fetch(url, { headers: { Accept: "image/*", "User-Agent": "Mozilla/5.0 MahjongTech" }, signal: AbortSignal.timeout(15_000) }); } catch { throw new Fault(502, "grab"); }
      const type = (got.headers.get("content-type") ?? "").split(";")[0].trim();
      if (!got.ok || !/^image\/(png|jpeg|webp|gif|avif)$/.test(type) || Number(got.headers.get("content-length") ?? 0) > 8e6) throw new Fault(502, "grab");
      const bytes = new Uint8Array(await got.arrayBuffer());
      if (!bytes.length || bytes.length > 8e6) throw new Fault(502, "grab");
      let text = "";
      for (let i = 0; i < bytes.length; i += 8192) text += String.fromCharCode(...bytes.subarray(i, i + 8192));
      return json({ type, data: btoa(text) });
    }
    case "settings": {
      const s = {};
      for (const [k, max] of [["contact", 120], ["adHint", 200], ["group", 120]]) { need(q[k] === undefined || (typeof q[k] === "string" && q[k].length <= max)); s[k] = (q[k] ?? "").trim(); }
      await db.note("settings");
      return json(await board(env).saveSettings(s));
    }
    case "support": {
      const text = (v, max, must) => { need(typeof v === "string"); const t = v.trim(); need(t.length <= max && (!must || t)); return t; };
      need(typeof q.on === "boolean" && Array.isArray(q.pics) && q.pics.length <= 6);
      const s = {
        on: q.on, title: text(q.title, 40, true), text: text(q.text, 2000), link: text(q.link, 600), linkText: text(q.linkText, 20),
        pics: q.pics.map(p => { need(p && /^[0-9a-f]{64}$/.test(p.sha)); return { sha: p.sha, label: text(p.label, 40) }; }),
      };
      need(!s.link || /^https:\/\/[^\s"<>]+$/.test(s.link));
      need(!s.on || s.text || s.pics.length); // 空的不给别人看
      if (!(await board(env).saveSupport(s))) throw new Fault(409, "parts");
      await db.note("support", "", s.on ? "显示" : "不显示");
      return json({ ok: true });
    }
    case "refresh":
      await board(env).refresh();
      return json(await board(env).manage());
    case "translator":
      need(q.models === undefined || (Array.isArray(q.models) && q.models.length <= 5 && q.models.every(m => /^@cf\/[\w./-]{3,80}$/.test(m))));
      if (!q.sample && (q.models || q.retry)) await db.note("translator", "", q.retry ? "清掉译文重新翻译" : q.models.join("、"));
      try { return json(await board(env).translator({ models: q.models, sample: !!q.sample, retry: !!q.retry })); }
      catch (e) { return json({ error: "translator", detail: String(e?.message ?? e).slice(0, 300) }, 502); }
    case "hide":
      need(typeof q.id === "string" && typeof q.hidden === "boolean");
      if (!(await board(env).hideNews(q.id, q.hidden))) throw new Fault(404, "no_post");
      await db.note(q.hidden ? "hide" : "show", "", String(q.title ?? "").slice(0, 100));
      return json({ ok: true });
    case "mirror-sync":
      return json(await runMirrorSync(env));
    case "tweets":
      need(["x-jp", "x-en"].includes(q.source) && typeof q.html === "string");
      return json({ count: await board(env).pushTweets(q.source, q.html) });
  }
  throw new Fault(404, "not_found");
}

const MIRROR_OPS = new Set([
  "add", "set", "remove", "group-decision", "rules",
  "build-publish", "build-stop", "post", "order", "unpost",
  "settings", "support", "refresh", "hide",
]);

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url), path = url.pathname;
    try {
      if (path === "/v1/login" && request.method === "POST") return await login(request, env);
      if (path === "/v1/qq-group/application" && request.method === "POST") return await groupApply(request, env);
      if (path === "/v1/board" && request.method === "GET") return await readBoard(env, url.searchParams.get("check"));
      if (/^\/v1\/img\/[0-9a-f]{64}$/.test(path) && request.method === "GET") return await readImage(env, path.slice(8));
      if (/^\/v1\/app\/[0-9a-f]{64}$/.test(path) && request.method === "GET") return await readApp(request, env, path.slice(8));
      if (path.startsWith("/admin/api/") && request.method === "POST") {
        const op = path.slice(11);
        const res = await admin(request, env, op, url.origin);
        if (res.ok && MIRROR_OPS.has(op) && env.MIRROR_TOKEN) ctx?.waitUntil(runMirrorSync(env).catch(e => console.error("mirror:", e)));
        return res;
      }
      if (path === "/admin" && request.method === "GET") {
        const nonce = random(16);
        return new Response(PAGE.replaceAll("{{nonce}}", nonce).replace("{{page}}", await pageMark()), {
          headers: {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Security-Policy": `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'nonce-${nonce}'; connect-src 'self' ipc: http://ipc.localhost; img-src 'self' data: blob: https://q1.qlogo.cn; frame-src http://127.0.0.1:*; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`,
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex",
          },
        });
      }
      throw new Fault(404, "not_found");
    } catch (e) {
      if (e instanceof Fault) return json({ error: e.code }, e.status);
      console.error(e);
      return json({ error: "unavailable" }, 503);
    }
  },
};
