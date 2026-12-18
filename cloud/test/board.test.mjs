// 首页内容：发布、签名、图片、各来源的解析。不连外网，新闻来源用样本代替。
import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto as crypto, randomBytes, createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { Miniflare, Response, convertV4MiniflareOptions } from "miniflare";

const now = Date.now(), DAY = 86_400_000;
const rfc = ms => new Date(ms).toUTCString();
const SAMPLES = {
  "mahjongsoul.com": () => JSON.stringify({ code: 0, data: { count: 1, rows: [{ id: 408, title: "新雀士「アナンケー」", content: '<p>本文 &amp;amp; <img class="a" src="https://webusstatic.yo-star.com/a.png" /></p>', typeId: 2, publishTime: now - DAY, description: " 開催 ", link: "https://mahjongsoul.com/news/408" }] } }),
  "mahjongsoul.yo-star.com": () => JSON.stringify({ code: 0, data: { rows: [{ id: 144, title: "Maintenance", content: "<div>Dear</div>", typeId: 3, publishTime: now - 2 * DAY, link: "javascript:alert(1)" }] } }),
  "www.maj-soul.com": () => JSON.stringify({ data: [{ id: 174, main_title: "2026年12月16日 雀魂麻將維護公告", publicTime: new Date(now - DAY).toISOString(), mainTag: "announcement", editorContent: "<p>停機</p>" }] }),
  "api.steampowered.com": () => JSON.stringify({ appnews: { newsitems: [{ gid: "1849", title: "联动开启", contents: "{STEAM_CLAN_IMAGE}/1/ab.png [b]活动[/b]开始", date: Math.floor((now - 3 * DAY) / 1000) }] } }),
  "syndication.twitter.com": () => new Response("Rate limit exceeded", { status: 429 }),
  "www.bing.com": u => `<rss><channel><item><title>『雀魂』鉄道杯を開催</title><link>http://www.bing.com/news/apiclick.aspx?ref=x&amp;url=${encodeURIComponent("https://example.jp/" + (u.includes("Soul") ? "en" : "ja"))}&amp;c=1</link><description>x</description><pubDate>${rfc(now - DAY)}</pubDate><News:Source>某报</News:Source></item><item><title>无关新闻</title><link>https://example.jp/no</link><pubDate>${rfc(now)}</pubDate></item></channel></rss>`,
  "mj-news.net": () => `<rss><channel><item><title><![CDATA[【Mリーグ】第1試合結果 A&#8221;B]]></title><link>https://mj-news.net/1</link><description><![CDATA[<p>概要<script>x</script></p>]]></description><pubDate>${rfc(now)}</pubDate><category><![CDATA[Mリーグ]]></category></item></channel></rss>`,
};
const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
const KEY = randomBytes(32).toString("hex"), ORIGIN = "http://127.0.0.1", SRC = fileURLToPath(new URL("../src", import.meta.url));
const mf = new Miniflare(convertV4MiniflareOptions({
  modulesRoot: SRC,
  modules: [["ESModule", "worker.js"], ["ESModule", "board.js"], ["ESModule", "mirror.js"], ["Text", "admin.html"]].map(([type, name]) => ({ type, path: join(SRC, name), contents: readFileSync(join(SRC, name), "utf8") })),
  compatibilityDate: "2026-12-14",
  durableObjects: { LEDGER: { className: "Ledger", useSQLite: true }, BOARD: { className: "Board", useSQLite: true } },
  bindings: { SIGNING_PKCS8: Buffer.from(await crypto.subtle.exportKey("pkcs8", pair.privateKey)).toString("base64"), SUBJECT_PEPPER: "00", ADMIN_KEY: KEY, PACK_SECRET: "11" },
  outboundService: r => { const f = SAMPLES[new URL(r.url).hostname]; const v = f ? f(decodeURIComponent(r.url)) : new Response("", { status: 404 }); return v instanceof Response ? v : new Response(v); },
}));
test.after(() => mf.dispose());
const admin = async (op, value = {}, key = KEY) => {
  const r = await mf.dispatchFetch(ORIGIN + "/admin/api/" + op, { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + key }, body: JSON.stringify(value) });
  return { status: r.status, ...(await r.json()) };
};
async function board() {
  const { body, signature } = await (await mf.dispatchFetch(ORIGIN + "/v1/board")).json();
  assert.ok(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pair.publicKey, Buffer.from(signature, "hex"), Buffer.from(body)), "签名有效");
  return JSON.parse(body);
}

test("各来源抓下来、分好类，坏链接和无关条目不进来，抓不到的记原因", async () => {
  const m = await admin("refresh");
  const b = await board();
  const by = t => b.news.find(n => n.title.includes(t));
  assert.deepEqual([by("アナンケー").cat, by("アナンケー").tag, by("アナンケー").image], ["official", "活动", "https://webusstatic.yo-star.com/a.png"]);
  assert.equal(by("Maintenance").link, "https://mahjongsoul.yo-star.com/news/144");
  assert.equal(by("維護公告").tag, "维护");
  assert.equal(by("联动开启").summary, "活动 开始");
  assert.deepEqual([by("鉄道杯").cat, by("鉄道杯").tag, by("鉄道杯").link.startsWith("https://example.jp/")], ["soul", "比赛", true]);
  assert.equal(b.news.filter(n => n.title.includes("鉄道杯")).length, 1, "转载只留一条");
  assert.deepEqual([by("第1試合結果").cat, by("第1試合結果").tag, by("第1試合結果").title, by("第1試合結果").summary], ["match", "M 联赛", "【Mリーグ】第1試合結果 A”B", "概要"]);
  assert.equal(by("无关"), undefined);
  assert.match(m.sources.find(s => s.id === "x-jp").error, /限流/);
  assert.ok(b.news.every(n => n.tr === null), "没有翻译服务时给原文");
});

test("公告发布、修改、过期、删除", async () => {
  const bad = await admin("post", { kind: "notice", title: "x", link: "http://a.b" });
  assert.equal(bad.status, 400);
  const { id } = await admin("post", { kind: "notice", title: "开服", text: "第一行\n第二行", level: "update", pin: true });
  let n = (await board()).notices;
  assert.deepEqual([n.length, n[0].title, n[0].text, n[0].level, n[0].pin], [1, "开服", "第一行\n第二行", "update", true]);
  await admin("post", { id, kind: "notice", title: "开服了", until: now - 1 });
  assert.equal((await board()).notices.length, 0, "过期的不显示");
  await admin("post", { id, kind: "notice", title: "开服了", enabled: false });
  assert.equal((await board()).notices.length, 0, "停用的不显示");
  assert.equal((await admin("unpost", { id })).ok, true);
  assert.equal((await admin("unpost", { id })).status, 404);
  assert.equal((await admin("post", { kind: "notice", title: "x" }, "0".repeat(64))).status, 401);
});

test("广告图片按内容编号，只收真图片；模型要有校验值", async () => {
  const png = Buffer.concat([Buffer.from("89504e470d0a1a0a", "hex"), randomBytes(64)]);
  const { sha } = await admin("image", { data: png.toString("base64") });
  assert.equal(sha, createHash("sha256").update(png).digest("hex"));
  const r = await mf.dispatchFetch(ORIGIN + "/v1/img/" + sha);
  assert.equal(r.headers.get("content-type"), "image/png");
  assert.deepEqual(Buffer.from(await r.arrayBuffer()), png);
  assert.equal((await admin("image", { data: Buffer.from("<svg onload=1>").toString("base64") })).status, 400);
  await admin("post", { kind: "ad", title: "招租", image: sha, link: "https://example.com/" });
  const model = { kind: "model", title: "S42", urls: "https://a.example/m.onnx https://b.example/m.onnx", sha256: "a".repeat(64), bytes: 10, file: "m.onnx", use: "review" };
  assert.equal((await admin("post", { ...model, sha256: "zz" })).status, 400);
  assert.equal((await admin("post", { ...model, file: "..\\m.exe" })).status, 400);
  assert.equal((await admin("post", model)).status, 200);
  await admin("settings", { contact: "QQ群 1", adHint: "联系群主" });
  const b = await board();
  assert.deepEqual([b.ads[0].image, b.models[0].urls.length, b.models[0].players, b.settings.contact], [sha, 2, 4, "QQ群 1"]);
});

test("本机代抓的推特页面能入库，回复和转推不要", async () => {
  const t = (id, text, more = {}) => ({ content: { tweet: { id_str: id, full_text: text, created_at: new Date(now - 3600e3).toString(), user: { screen_name: "MahjongSoul_JP" }, entities: {}, ...more } } });
  const page = { props: { pageProps: { timeline: { entries: [t("1", "新イベント開催 https://t.co/abc"), t("2", "@a 返信", { in_reply_to_status_id_str: "9" }), t("3", "RT", { retweeted_status: {} })] } } } };
  const html = `<script id="__NEXT_DATA__" type="application/json">${JSON.stringify(page)}</script>`;
  assert.equal((await admin("tweets", { source: "x-jp", html })).count, 1);
  const n = (await board()).news.find(n => n.tag === "推特");
  assert.deepEqual([n.title, n.link, n.source], ["新イベント開催", "https://x.com/MahjongSoul_JP/status/1", "雀魂日服推特"]);
});

test("按链接取图：只收公开的 https 图片", async () => {
  for (const url of ["http://a.example/x.png", "https://127.0.0.1/x.png", "https://localhost/x.png", "https://a.example:8443/x.png", "file:///c:/x.png", 5]) assert.equal((await admin("grab", { url })).status, 400, String(url));
});

test("没到开始时间的不显示；广告按调好的顺序，改内容后顺序不变", async () => {
  const add = async (title, more = {}) => (await admin("post", { kind: "ad", title, ...more })).id;
  const a = await add("甲"), b = await add("乙"), c = await add("丙"), later = await add("丁", { from: now + DAY });
  assert.equal((await admin("post", { kind: "ad", title: "x", from: now + DAY, until: now })).status, 400, "结束不能早于开始");
  const shown = async () => (await board()).ads.map(p => p.title).filter(t => "甲乙丙丁".includes(t));
  assert.equal((await shown()).includes("丁"), false);
  assert.equal((await admin("order", { ids: [c, a, b, later] })).ok, true);
  assert.deepEqual(await shown(), ["丙", "甲", "乙"]);
  await admin("post", { id: b, kind: "ad", title: "乙", text: "改过" });
  assert.deepEqual(await shown(), ["丙", "甲", "乙"]);
  assert.equal((await admin("order", { ids: "x" })).status, 400);
});
