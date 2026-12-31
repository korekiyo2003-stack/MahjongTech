# 麻将科技（MahjongTech）消费端 v1.3.33

面向零代码基础用户的免费立直麻将辅助套件：全皮肤替换、四人牌谱收录与 AI 复盘、战术统计、原生无边框透明可折叠拖拽悬浮窗 HUD（支持四人麻将与三人麻将实时推理）。

> 普通用户 **无需下载源码，无需安装 Python / Java / Node.js / CUDA / WSL**，只需下载 `mahjongtech-consumer-v1.3.33.zip`，解压后直接双击 `麻将科技.exe` 即可。

## 一、零基础 4 步上手（唯一入口：`麻将科技.exe`）

1. **下载安装**：前往 [Releases 最新版](https://github.com/korekiyo2003-stack/MahjongTech/releases/latest) 下载 `mahjongtech-consumer-v1.3.33.zip`（或直下 `mahjongtech-consumer-1.3.33.exe`），解压到普通文件夹后**直接双击 `麻将科技.exe`**。
   - **国内免代理直连下载（整合压缩包）**：<https://edgeone.gh-proxy.org/https://github.com/korekiyo2003-stack/MahjongTech/releases/download/v1.3.33/mahjongtech-consumer-v1.3.33.zip>
   - **系统要求**：Windows 10 / 11 64 位（x64），剩余磁盘空间 ≥ 500 MB（如需部署 Epsilon-Prism 建议预留 ≥ 1.5 GB）。内置华为云 / 清华 / 阿里云 / gh-proxy 国内镜像，免代理直连。
2. **QQ 群开通登录**：加入用户群 `592911491`，在群内 `@群主养的猪 发送你自己的 5–12 位 QQ 号` 提交申请；审核通过后打开软件输入该 QQ 号即可登录（提交后耐心等待审核，无需重复申请）。
3. **一键部署运行环境与开启牌谱收录**：
   - 登录后进入左侧 **「环境管理中心」**，点击 **「一键下载安装缺失环境」**（Python `3.12.10` + 全部锁定依赖，支持断点续传与国内镜像）。
   - 第一次点击 **「全部启动」** 时可在网页版（免装系统证书、免管理员权限）与 Steam 客户端之间一键选择。
4. **一键部署免费 AI 模型（四人 & 三麻）**：
   - 未下载模型时 HUD 默认使用内置规则效用引擎兜底；强烈建议进入左侧 **「免费模型」** 一键下载或部署：
     - **Mortal-S42（4P）**：支持四人复盘与 HUD 本机 ONNX 推理（内置 `hf-mirror.com` 国内镜像）。
     - **Epsilon-Prism v760（4P）**：点击 **「部署到 HUD」** 自动下载独立 JDK 21、引擎与权重（内置国内 `gh-proxy` 加速）。
     - **Epsilon-Prism 3P u3-v413（3P 三麻）**：点击 **「部署到 HUD」** 自动复用已装 JDK 21，下载三麻引擎与权重并在 HUD 中切换使用。

## 二、v1.3.33 核心修复与升级

- **中文用户名 / 中文路径全兼容（Epsilon JDK 21）**：修复 Windows 11 未启用 8.3 短路径且用户目录或安装目录含中文/空格时，Epsilon-Prism 4P/3P 独立 Java 21 报 `could not find java.dll` 无法启动的隐患；自动建立纯 ASCII 临时工作目录与免管理员权限的 NTFS 目录联接，切换模型与退出时完整清理不留残留。
- **三麻 HUD 与国内加速镜像全打通**：补齐三人麻将 `Epsilon-Prism 3P u3-v413` 的消费端一键部署与实时推理桥接；为 Epsilon 4P/3P 权重、引擎 JAR 及 Temurin JDK 21 全部内置国内 `gh-proxy` 加速线路。
- **手牌视觉防拒点强化**：修复低对比度皮肤、浅色字牌或宝牌反光瞬间 `hand_alignment` 偶发 `reference has no glyph` 导致切牌失败的问题，同时保持对暗背景/无牌缝区域的严格拦截。
- **自动续局（AutoNext）日服边界修复**：新增日服加载界面（`ロビーにアクセス中... 100%` 等多语言加载页）识别等待态，不再误触未知画面恢复；新增意外退出确认弹窗（`ゲームを終了しますか？`）识别并仅安全点击「いいえ / 取消」关闭，绝不误点退出。
- **纯净消费端体验与稳定性**：无本地神经网络模型时明确展示规则兜底提示而非误导文案；退出清理 `app/` 临时脚本目录增加 Windows 文件锁短暂重试，避免 `os error 32` 残留；补齐 `v1.3.33` 云端补丁与全部 4 条国内更新镜像校验。

## 三、数据目录与安全说明

- 全部运行环境、模型、配置与牌谱独立托管在 `%LOCALAPPDATA%\MahjongTech\Consumer`（可在「安装位置」自由迁移），全面兼容中文与空格路径，不含任何开发者本机路径残留。
- 悬浮窗首次启动、重连及异常恢复默认为只读 `simulation` 模式；所有官方补丁均执行 `MTSEAL1` ECDSA P-256 数字签名与 SHA-256 双重校验，升级失败 90 秒内自动回滚。

## 四、开发者从源码验证

需要 Windows x64、Python 3.12 x64（含 `cryptography`）、Node.js 22+/24+、Rust stable (`x86_64-pc-windows-msvc`) 与 VS C++ Build Tools / Windows SDK：

```powershell
.\desktop\build.ps1 -CheckOnly
.\desktop\build.ps1 -Verify
& $env:MAHJONGTECH_PYTHON -I -B -X utf8 tools/verify_local.py
npm.cmd --prefix cloud test
```

`-Verify` 模式不需要发行私钥，会在临时目录使用一次性随机密钥封包并运行前端、HUD、封包与 Rust 全部测试。正式发行构建请由发行方运行 `.\desktop\build.ps1`。
