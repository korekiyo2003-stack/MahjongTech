// 静态签名镜像同步：把签名后的公告看板、图片、和加密的每用户登录票据原子同步到 GitHub 公开仓库，
// 供国内免梯直连 CDN（jsdmirror / Gcore / testingcf / gh-proxy）读取。
// 仓库里不存明文 QQ 号，也不含任何私钥；所有内容都由本 Worker 用 ECDSA P-256 签名，消费端本地验签。

const enc = new TextEncoder();
const hex = b => Array.from(new Uint8Array(b), x => x.toString(16).padStart(2, "0")).join("");
const unhex = s => Uint8Array.from(s.match(/../g), h => parseInt(h, 16));
const TICKET_SALT = enc.encode("mahjongtech-ticket-v1");
export const TICKET_ITERATIONS = 100_000;
const TICKET_TTL = 30 * 86_400_000; // 30 天有效，每次同步或定时刷新会自动续期

/**
 * 从 QQ 号推导不可逆的公开查询 ID（32 位十六进制）与本地解包密钥（32 字节）。
 * Cloudflare Workers 原生 BoringSSL C++ 执行 PBKDF2，耗时 <1ms。
 */
export async function deriveTicketKeys(qq) {
  const base = await crypto.subtle.importKey("raw", enc.encode(qq), "PBKDF2", false, ["deriveBits"]);
  const bits = new Uint8Array(
    await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: TICKET_SALT, iterations: TICKET_ITERATIONS }, base, 512),
  );
  return { id: hex(bits.subarray(0, 16)), boxKey: hex(bits.subarray(32, 64)) };
}

/** 用 QQ 派生的 boxKey 加密指定版本的 packKey，拿到公开文件但不知道 QQ 号的人无法还原。 */
export async function sealPackKey(packKeyHex, version, boxKeyHex) {
  const pk = unhex(packKeyHex);
  const mask = new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(`mt-pack-mask:${version}:${boxKeyHex}`)));
  const out = new Uint8Array(32);
  for (let i = 0; i < 32; i++) out[i] = pk[i] ^ mask[i];
  return hex(out);
}

/** 为单个启用中的 QQ 号构建带 ECDSA P-256 签名的离线登录票据。 */
export async function buildSignedTicket({ qq, subject, min, versions, packKeyOf, sign, now = Date.now() }) {
  const { id, boxKey } = await deriveTicketKeys(qq);
  const keys = {};
  for (const ver of versions) {
    const pk = await packKeyOf(ver);
    keys[ver] = await sealPackKey(pk, ver, boxKey);
  }
  const body = JSON.stringify({ kind: "ticket", v: 1, id, subject, min: min || "", at: now, exp: now + TICKET_TTL, keys });
  const signature = await sign(body);
  return { id, envelope: JSON.stringify({ body, signature }) };
}

/** 构造国内/海外三条独立线路的默认配置（随签名 board 下发，日后无需重发包即可调整）。 */
export function defaultRoutes(mirrorRepo) {
  const repo = mirrorRepo || "korekiyo2003-stack/mahjongtech-mirror";
  return {
    overseas: ["https://mahjongtech-login.korekiyo2003.workers.dev"],
    // 方案一（国内直连）：EdgeOne / HK / gh-proxy 节点，缓存仅 60 秒，新版本与新审批用户分钟级生效
    cn_a: [
      `https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/${repo}/main`,
      `https://hk.gh-proxy.org/https://raw.githubusercontent.com/${repo}/main`,
      `https://gh-proxy.com/https://raw.githubusercontent.com/${repo}/main`,
    ],
    // 方案二（独立备用 CDN）：与方案一完全不同的 CDN 基础设施（jsdmirror / Gcore / testingcf / Fastly / GitHub Raw）
    cn_b: [
      `https://cdn.jsdmirror.com/gh/${repo}@main`,
      `https://gcore.jsdelivr.net/gh/${repo}@main`,
      `https://testingcf.jsdelivr.net/gh/${repo}@main`,
      `https://fastly.jsdelivr.net/gh/${repo}@main`,
      `https://raw.githubusercontent.com/${repo}/main`,
    ],
  };
}

/** 生成指定版本补丁的国内/海外免梯下载镜像地址（程序自带 MTSEAL1 签名 + SHA-256 双重校验）。 */
export function releaseMirrors(version, mirrorRepo) {
  if (!version) return [];
  const repo = mirrorRepo || "korekiyo2003-stack/mahjongtech-mirror";
  const raw = `https://github.com/${repo}/releases/download/v${version}/mahjongtech-${version}.exe`;
  return [
    `https://edgeone.gh-proxy.org/${raw}`,
    `https://hk.gh-proxy.org/${raw}`,
    `https://gh-proxy.com/${raw}`,
    raw,
  ];
}

function bytesToBase64(buf) {
  const bytes = new Uint8Array(buf);
  let out = "";
  for (let i = 0; i < bytes.length; i += 8192) out += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(out);
}

async function gh(token, repo, path, init = {}) {
  const r = await fetch(`https://api.github.com/repos/${repo}${path}`, {
    ...init,
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "User-Agent": "MahjongTech-Worker",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...(init.headers ?? {}),
    },
    signal: AbortSignal.timeout(15_000),
  });
  if (!r.ok) throw new Error(`GitHub ${path} HTTP ${r.status}: ${(await r.text()).slice(0, 200)}`);
  return r.json();
}

/**
 * 将当前全部已签名数据一次性原子提交到 GitHub 镜像仓库，并刷新 jsDelivr 缓存。
 * 被停用或删除的 QQ 号对应的票据文件会同步删除。
 */
export async function syncMirror({ env, boardEnvelope, users, min, versions, images, packKeyOf, subjectOf, sign }) {
  const token = env.MIRROR_TOKEN;
  const repo = env.MIRROR_REPO || "korekiyo2003-stack/mahjongtech-mirror";
  if (!token) return { ok: true, skipped: true };

  const now = Date.now();
  const tickets = new Map();
  for (const qq of users) {
    const subject = await subjectOf(qq);
    const { id, envelope } = await buildSignedTicket({ qq, subject, min, versions, packKeyOf, sign, now });
    tickets.set(`v1/u/${id}.json`, envelope);
  }

  const ref = await gh(token, repo, "/git/ref/heads/main");
  const headSha = ref.object.sha;
  const commit = await gh(token, repo, `/git/commits/${headSha}`);
  const baseTreeSha = commit.tree.sha;
  const existing = await gh(token, repo, `/git/trees/${baseTreeSha}?recursive=1`);
  const existingPaths = new Set((existing.tree ?? []).filter(t => t.type === "blob").map(t => t.path));

  const treeItems = [
    { path: "v1/board.json", mode: "100644", type: "blob", content: boardEnvelope },
  ];
  const purgePaths = ["v1/board.json"];

  for (const [p, content] of tickets) {
    treeItems.push({ path: p, mode: "100644", type: "blob", content });
    purgePaths.push(p);
  }
  for (const p of existingPaths) {
    if (p.startsWith("v1/u/") && p.endsWith(".json") && !tickets.has(p)) {
      treeItems.push({ path: p, mode: "100644", type: "blob", sha: null });
      purgePaths.push(p);
    }
  }
  // 增量同步被公告/广告/支持作者引用的图片（按内容哈希命名，已存在则跳过）
  for (const img of images) {
    const p = `v1/img/${img.sha}`;
    if (existingPaths.has(p)) continue;
    const blob = await gh(token, repo, "/git/blobs", {
      method: "POST",
      body: JSON.stringify({ content: bytesToBase64(img.bytes), encoding: "base64" }),
    });
    treeItems.push({ path: p, mode: "100644", type: "blob", sha: blob.sha });
    purgePaths.push(p);
  }

  const newTree = await gh(token, repo, "/git/trees", {
    method: "POST",
    body: JSON.stringify({ base_tree: baseTreeSha, tree: treeItems }),
  });
  const newCommit = await gh(token, repo, "/git/commits", {
    method: "POST",
    body: JSON.stringify({ message: `sync ${new Date(now).toISOString()}`, tree: newTree.sha, parents: [headSha] }),
  });
  // 镜像仓库仅存最新完整快照，允许并发修改时覆盖到最新状态；遇到短暂并发冲突重试一次
  try {
    await gh(token, repo, "/git/refs/heads/main", {
      method: "PATCH",
      body: JSON.stringify({ sha: newCommit.sha, force: true }),
    });
  } catch {
    await new Promise(r => setTimeout(r, 600));
    await gh(token, repo, "/git/refs/heads/main", {
      method: "PATCH",
      body: JSON.stringify({ sha: newCommit.sha, force: true }),
    });
  }

  // 主动清理 jsDelivr 边缘缓存，尽量让改动秒级生效
  await Promise.allSettled(
    purgePaths.slice(0, 40).map(p =>
      fetch(`https://purge.jsdelivr.net/gh/${repo}@main/${p}`, { signal: AbortSignal.timeout(5_000) }),
    ),
  );
  return { ok: true, commit: newCommit.sha, tickets: tickets.size, images: images.length };
}
