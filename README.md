# 麻将科技（MahjongTech）消费端 v1.3.3

面向完全 0 代码基础用户的免费立直麻将辅助套件（全皮肤替换、四人牌谱收录与 AI 复盘、战术统计、原生无边框可折叠拖拽悬浮窗 HUD）。

> 普通用户 **无需下载源码，无需安装 Python / Node.js / CUDA / WSL / VS Code**，只需从右侧 [Releases 最新版](https://github.com/korekiyo2003-stack/MahjongTech/releases/latest) 下载 `mahjongtech-consumer-v1.3.3.zip`（解压后为 `麻将科技.exe`），直接双击运行即可。

## 一、普通用户 3 步上手（唯一入口：`麻将科技.exe`）

1. **下载安装**：前往本仓库 [Releases 最新版](https://github.com/korekiyo2003-stack/MahjongTech/releases/latest) 下载 `mahjongtech-consumer-v1.3.3.zip`（或 `mahjongtech-consumer-1.3.3.exe`），解压到非系统临时目录的普通文件夹，**直接双击 `麻将科技.exe`**。
   - **国内免梯直连下载（整合压缩包）**：<https://edgeone.gh-proxy.org/https://github.com/korekiyo2003-stack/MahjongTech/releases/download/v1.3.3/mahjongtech-consumer-v1.3.3.zip>
   - **系统要求**：Windows 10 / 11 64 位（x64），剩余磁盘空间 ≥ 500 MB，首次安装内置运行环境需联网（内置华为云 / 清华 / 阿里云国内镜像源，免代理直连）。
2. **QQ 群开通登录**：加入用户群 `592911491`，在群内 `@群主养的猪 发送你自己的 5–12 位 QQ 号` 提交申请；等待群主审核通过后，打开软件输入该 QQ 号即可登录（提交后请等待审核，无需重复申请）。
3. **一键部署运行环境与开启牌谱收录**：
   - 登录后进入左侧 **「环境管理中心」**，顶部 **「当前版本环境说明」小公告** 会按 **A 必装 / B 按需 / C 仅开发（消费端免装）** 列出本版本全部精确组件版本（Python `3.12.10`、mitmproxy `10.1.6`、ONNX Runtime `1.23.2`、NumPy `2.2.6`、FastAPI `0.166.0`、Uvicorn `0.56.0`、RiichiEnv `0.4.12` 等），支持单项下载与 **「一键下载安装缺失环境」**（约 56 MB，支持断点续传）。
   - 也可以直接前往 **「研究分析 → 战术统计 / 牌谱复盘」**，点击顶部的 **「一键准备并开始收录」** 按钮：软件会自动检查并补齐所需运行环境、开启「收录已结束的四人牌谱」开关，并引导启动中继开始监听。
   - 第一次点击 **「全部启动」** 且尚未选定游戏方式时，会弹出友好二选一引导（网页版免装证书 / 自动扫描 Steam 客户端 / 仅开中继与悬浮窗），不再报错拦路。

## 二、v1.3.3 核心修复与交互升级

- **零基础零路径残留**：彻底清除开发者本机绝对路径（如 `D:\AImajon`），全部组件托管于 `%LOCALAPPDATA%\MahjongTech\Consumer`，兼容中文与空格路径。
- **原生无边框透明可折叠拖拽悬浮窗（HUD）**：回归独立原生置顶透明悬浮窗，支持 1 窗 / 2 窗 / 3 窗切换、滑杆透明度、鼠标穿透，以及折叠为 `196×48` 迷你悬浮条后自由拖拽（同步修复 Tauri 2 远程 HUD 页面的 ACL 权限拦截，确保标题栏操作真实生效）。
- **研究分析一键准备收录环境**：「战术统计」与「牌谱复盘」内置统一就绪状态条与 **「一键准备并开始收录」** 按钮，一处即可确认环境、开关、权限、中继监听与复盘模型状态。
- **安全只读默认 & 精准进程管理**：首次启动、重连及恢复全部强制 `simulation` 只读安全模式（急停状态禁止通过模式切换 API 自动解除）；退出软件统一清理自有子进程，端口冲突时自动避让空闲端口，绝不误杀其他无关软件或 WSL。
- **国内免梯 + 双备用线路 & 站内一键升级**：支持 **自动 / 国内一 / 备用二 / 海外** 秒级切换（`edgeone.gh-proxy.org`、`hk.gh-proxy.org`、`cdn.jsdmirror.com`、`Workers`），站内升级带 Setup 可视化全自动进度条。

## 三、自主构建与私钥配置说明（仅自行二次编译需要）

普通用户直接下载官方签名的 `Releases` 即可，无需配置私钥；官方维护者在仓库 GitHub Actions Secrets 与本机独立凭证库保管签名与封包私钥，**公开源码仓库绝不包含任何明文私钥或运行态状态文件**。

如果你希望自行 Fork 并重新编译打包消费端与私有登录服务：

1. 运行 `node cloud\deploy.mjs keys` 在本机用户目录生成你自己的签名密钥与封包密钥（受保护于 `%USERPROFILE%\.mahjongtech\login-service.json`，已被 `.gitignore` 忽略）。
2. 如需启用 GitHub Actions 自动构建验证（模板位于 `.github/ci-verify.template.yml`，在网页端或获取 `workflow` 授权后放到 `.github/workflows/ci-verify.yml`），请在仓库 `Settings → Secrets and variables → Actions` 配置 `MT_PACK_SECRET` 与 `MT_SIGNING_PKCS8`。
3. 本地执行 `.\desktop\build.ps1`：优先读取本机 `login-service.json`，缺失时自动回退环境变量 `MT_PACK_SECRET` / `MT_SIGNING_PKCS8`，并强制校验 `package.json == Cargo.toml == PE 文件版本 == MTSEAL1`。

## 四、仓库结构（开发维护参考）

- `desktop/`：Tauri 2 + React 19 + TypeScript 消费端源码（`src-tauri/src/hud_window.rs` 原生无边框 HUD、`env_center.rs` 七级检测与快照恢复、`capabilities/hud.json` 远程权限策略、`src/components/CaptureReadyBar.tsx` 研究分析一键准备条）。
- `consumer-runtime/`：独立可移植悬浮窗后端与 `dist-hud/` 页面资源，已由 `tools/pack.py` 加密打包进 `app.bin`。
- `cloud/`：Cloudflare Workers 账号审核、公告与三线签名镜像分发服务（`cloud\deploy.ps1`）。
- `admin/`：发行方专用管理后端（严格隔离，不对普通用户开放）。
