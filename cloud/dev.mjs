// 本机预览：node dev.mjs → http://localhost:8877/admin 。数据只在内存里，关掉就没了。
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { webcrypto as crypto, randomBytes } from "node:crypto";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

const SRC = fileURLToPath(new URL("src", import.meta.url));
const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
const desk = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
const KEY = randomBytes(32).toString("hex");
const PORT = 8877;
const mf = new Miniflare(convertV4MiniflareOptions({
  host: "127.0.0.1", port: PORT, modulesRoot: SRC, compatibilityDate: "2026-12-14",
  modules: [["ESModule", "worker.js"], ["ESModule", "board.js"], ["ESModule", "mirror.js"], ["Text", "admin.html"]].map(([type, name]) => ({ type, path: join(SRC, name), contents: readFileSync(join(SRC, name), "utf8") })),
  durableObjects: { LEDGER: { className: "Ledger", useSQLite: true }, BOARD: { className: "Board", useSQLite: true } },
  bindings: {
    DESK_KEY: Buffer.from(await crypto.subtle.exportKey("raw", desk.publicKey)).toString("base64"),
    SIGNING_PKCS8: Buffer.from(await crypto.subtle.exportKey("pkcs8", pair.privateKey)).toString("base64"),
    SUBJECT_PEPPER: randomBytes(32).toString("hex"), ADMIN_KEY: KEY, PACK_SECRET: "11", QQ_GROUP_OPENID: "DEVGROUP_0000000001", QQ_BOT_INGRESS_KEY: "ab".repeat(32),
  },
}));
await mf.ready;
const raw = Buffer.from(await crypto.subtle.exportKey("raw", pair.publicKey));
if (process.argv[2]) writeFileSync(process.argv[2], JSON.stringify({ x: raw.subarray(1, 33).toString("hex"), y: raw.subarray(33).toString("hex"), key: KEY, desk: Buffer.from(await crypto.subtle.exportKey("pkcs8", desk.privateKey)).toString("base64"), pkcs8: Buffer.from(await crypto.subtle.exportKey("pkcs8", pair.privateKey)).toString("base64") }));
const base = `http://localhost:${PORT}`;
const r = await fetch(base + "/admin/api/code", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + KEY }, body: "{}" });
console.log("管理页：" + base + "/admin#" + (await r.json()).code);
