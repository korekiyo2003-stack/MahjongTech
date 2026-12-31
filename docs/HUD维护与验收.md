# HUD 维护与验收

## 续局

发布模板默认关闭自动续局，局数上限为 0。启动与解除上限是两个独立操作。正整数表示当前后端运行期间累计开局上限，不清零历史计数。切换为永续仅解除局数限制，保留人工中止、取消、窗口丢失和探测退出。用户目录里的 monitor_config.json 优先于首次安装模板，升级不会覆盖用户明确设置的限局值。

## 目录和端口

桌面和后端以 consumer-runtime/config.yaml 的 service 段为默认值。端口行使用独立的十进制数字。桌面构建时读取默认值，改模板后重新编译。RIICHI_PORT 指定桌面端首选 HUD 端口。已保存的代理端口优先，RIICHI_PROXY_PORT 用于新设置。占用时跳过已知依赖端口，空闲时沿用原设置。后端独立运行可用 RIICHI_CONFIG 指向另一份配置。

RIICHI_MODELS 可指向完整的模型库绝对路径，包含 _engines、_runtime、active.json 和各模型目录。Windows 随附 Java 在部分中文路径下会报 java.dll 或 ClassNotFoundException，模型库可单独放到英文目录。保留原始模型文件与现有用户设置。

## 构建与验证

在 desktop 执行 npm run build:hud 编译本仓库的 hud/src 并生成文件指纹。完整构建由 desktop/build.ps1 调用。Node 和 Rust 工具来自 PATH 或 NODE_HOME、CARGO_HOME。打包前在仓库根目录执行以下检查。

```powershell
python -B tools/test_continuation.py
python tools/pack.py --check
cargo test --manifest-path desktop/src-tauri/Cargo.toml --release --locked --offline
python -B tools/hud_lab.py --python $TestPython --models $PrivateModels --home $NewTestHome
```

TestPython 是已配好消费端依赖的 Python，PrivateModels 为独立完整模型副本，NewTestHome 必须尚不存在。测试驱动使用本机 Python、Playwright 和 Chrome。测试使用动态端口、模拟窗口和合成牌局，核对局数切换、断线恢复、三次重连、模型推理与零真实点击，不发起匹配。tools/hud_doctor.py 只读检查部署差异和实际局数配置。尚未部署时文件差异属于预期结果。

## 运行状态与部署差异

控制面板的 /api/services/status 和 /api/deploy/status 使用同一份健康快照，添加 ?force=true 强制刷新。状态读取不依赖外部脚本。已有的 status_script.ps1 可补充进程号和启动时间。代理切换端口会立即使缓存失效。端口占用但服务身份不符、超时、返回异常均标记为 error，明确拒绝连接时标记为 stopped。

hud_doctor.py 输出 runtime_ok 表示当前安装的 HUD 运行条件满足，data_live 表示正在接收实时牌局事件，deployment_matches 表示安装文件和待发布源码一致。处于等待事件阶段时不会判为实时。研究服务与 Mortal 的探测结果单独列在 dependencies 中。选择 Epsilon 时，Mortal 离线不会单独导致 HUD 报错。

运行 python -B tools/test_hud_services.py 验证端口切换、错误服务、超时、静态资源损坏及保存失败。hud_lab.py 使用独立的模拟中继，保留两个未监听的测试端口，预期整体为 degraded，只有中继为 running。

## 模型选择与故障恢复

HUD 使用同一份快照中的选中 ID、显示名称、可用模型列表与错误信息。状态轮询不调用会写入 catalog.json 的登记命令。选择文件无法解析时保留本进程最后一次读到的模型。首次启动时若文件已损坏，显示未读取状态。恢复有效配置后，正式模式会在下次读取时同步模型选择。

缺少已选模型时保留原 ID 并标注不可用。其他卡片损坏只产生列表警告。显式请求 warmup 时先检查 HTTP 模型服务或启动本地工作进程，成功后才保存选择。普通下拉切换只核对模型登记和选择结果，不能据此断言推理已成功。

在仓库根目录运行 python -B tools/test_model_selection.py，覆盖读写错误、非实时用途、预热失败、主备模型隔离和预热期间读取状态。hud_lab.py 在模拟模式下使用独立模型库。至少有两种可用实时模型时，它会通过 HUD 下拉框切换并恢复原选项，核对 /state 与 /api/models/zoo，再执行重连和模拟推理。它不更改正式模型文件。

## 本地依赖启动

消费端面板启动 Monitor 时先检查依赖和安装位置，等待 Mortal 的健康接口就绪，再启动本地研究服务。Monitor 使用 Replay 和 simulator。已有健康实例可复用。停止操作只针对由当前面板进程启动的实例，先停 Monitor 再停 Mortal。面板进程正常退出时按此顺序收回自有实例。WSL 端口转发释放可能晚于进程退出。

启动路径按环境变量、用户数据目录中的 services.local.json、config.yaml 的 dependencies 段、相对用户数据目录的默认路径依次解析。本地配置不打包。相对路径从用户数据目录计算，端口仍由 service 段和 RIICHI 环境变量提供。

| 配置字段 | 环境变量 | 内容 |
| --- | --- | --- |
| engine | RIICHI_ENGINE | 含 server.py 与 .wsl_venv 的引擎目录 |
| research_core | RIICHI_RESEARCH_CORE | 含 service.py 与 mortal_integration 的研究目录 |
| relay_python | RIICHI_RELAY_PYTHON | 研究服务 Python，默认使用研究目录内的 venv |
| distro | RIICHI_DISTRO | 安装引擎环境的 WSL 发行版 |
| timeout | RIICHI_TIMEOUT | 启动等待秒数，允许 1 至 300 |

此维护包不分发外部 WSL 引擎、权重、研究服务及其 Python 环境。全新机器仍需准备这些依赖。两个项目各自保留 service_commands.py 以便分发，修改后同步并执行 tools/pack.py --check。开发端继续按自己的 backend/config.py 定位目录。

执行 python -B tools/test_service_launch.py 进行无进程回归。使用消费端 Python 运行 tools/test_service_cold_start.py，分别传入 --home 全新测试目录、--engine 引擎目录、--core 研究目录、--distro WSL发行版。测试使用临时端口，复用外部依赖文件，独立记录日志。不得将正式数据目录作为测试目录。
