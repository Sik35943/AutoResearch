# AutoResearch

本地自主研究工作台。每个问题保存在独立的 `.arproj` 项目目录中。研究模型提出假设和验证方法，程序负责隔离、调度、执行证据检查、调用独立评审、保存检查点和展示过程。L2 表示通过了指定脚本与模型评审，仍需人类判断实验是否充分以及结论是否成立。

## 启动工作台

从源码运行需要 Python 3.12 或更新版本、uv、Node.js 22.20+ 和 pnpm 10。无须 Rust、数据库服务或 Docker。首次在仓库根目录依次运行以下命令。

```sh
pnpm --dir web install --frozen-lockfile
pnpm --dir web build
uv sync --frozen
uv run autoresearch doctor
uv run autoresearch serve
```

默认自动打开 [本地工作台](http://127.0.0.1:8420/)。只监听 IPv4 回环地址。无图形环境可用 `uv run autoresearch serve --no-browser`。端口冲突时追加 `--port 8421`。按 Ctrl+C 关闭，长任务建议先在网页点暂停。使用打包好的 wheel 时可以在独立虚拟环境安装后直接执行 `autoresearch serve`，前端已随包提供。

日常前端开发可另开终端运行 `pnpm --dir web dev`，默认通过 Vite 代理访问 8420 上的 REST 及 WebSocket。发布前重新构建静态页面。

### 第一项研究

1. 点“系统设置”，确认所选后端可用，并检查工作目录与沙箱。工具检测仅检查本机安装和配置，不验证账户额度、模型权限或远程服务连通性。
2. 点“新建课题”，输入问题、验收标准、明确的模型 ID、推理强度和订阅额度预留比例。选择 Codex CLI 时，工作台通过本机 Codex 的 [model/list](https://developers.openai.com/codex/app-server/#list-models-modellist) 获取可见的模型 ID，显示该模型与项目规范共同支持的推理强度。可刷新列表或手动输入精确 ID。查询不会发送课题内容，也不测试配额。可为六个角色设置独立的模型组合。网页默认不启用 Exa，勾选后可能将课题标题和检索词发给 Exa。
3. 在“参考文献”中导入有权使用的 PDF、TeX、Markdown 或 TXT。索引使用每段约 1200 字符、重叠 160 字符的 FTS5 分块。扫描版 PDF 需先自行 OCR。直接放入 references 的文件会在下次扫描时更新。
4. 点“开始研究”。在探索树中点分支查看推导、脚本、图表和日志，在共享黑板查看不同层级和依赖图。底部事件流可展开。需要离开时点“收尾并暂停”，等到显示“已暂停”后再关闭服务。
5. 空闲时点“生成 LaTeX 论文”。写作子代理获得已验证结论、反例、对应图表和文献目录。检测到编译器时反馈诊断并尝试修复。无编译器或无法修复时仍保留源文件，在“研究产物”中查看或下载。

### 先和提示词助手讨论

提示词助手输入框、课题名称、研究问题和验收标准均可点击“语音输入”进行普通话听写。首次使用需要允许浏览器访问麦克风。再次点击“停止听写”，核对文字后再发送。语音识别由浏览器提供，可能需要将音频交给浏览器的在线语音服务。AutoResearch 不保存录音。若浏览器不支持，请在 Windows 中将光标放入目标输入框后按 Win + H 使用系统听写。

点“新建课题 → 提示词助手”，用一句话描述想探索的问题。助手使用当前表单里的研究指导模型，未单独指定时继承默认模型。界面会显示实际后端、模型和推理强度。点击“生成草稿”前可以先检查这些设置和额度预留线。

助手会给出课题名称、研究问题和逐条可验收的标准。可以继续对话、手动改写、切换到上一版，或点“复制草稿”带走全文。每轮只向所选模型发送当前草稿、最近 12 轮对话和新消息。不会加载其他项目资料。对话与草稿仅在当前表单内保留，关闭前请复制需要保留的内容。只有“确认创建课题”会将最终草稿写入新项目，开始研究还需单独点击。

## 暂停、续跑与额度

工作台新建课题无需设置并行数、迭代数或总时长。已提交步数用于记录进度。同一项目当前按顺序调度分支。指导模型判断目标已完成时结束，没有可运行分支时等待。旧项目和显式 CLI 上限仍受尊重，打开“额度设置”并保存可移除旧上限。

- **手动收尾**。点“收尾并暂停”后，等待在途调用返回，停止派发新任务。已完成且通过格式校验的答复保存在私有检查点。恢复时优先处理原分支，复用仍匹配的完整结果，并按需复跑验证脚本。显示“已暂停”后再关机。
- **额度保护**。工作台和 CLI 新建课题默认预留 10%，填 0 可关闭。每次模型调用前仅检查所选订阅后端。Codex 读取常规额度窗口，Antigravity 通过本机 `agy usage --json` 区分 Gemini 和第三方模型池。取对应组的最小剩余百分比。低于或等于预留线、读不到额度时暂停，恢复时重新检测。工作台的“查看剩余额度”可按需查询各组。API 密钥模式不检查订阅额度。

预留线不能预测下一次请求的消耗。真正的限流、鉴权失败等仍会触发错误停机。单次请求超时（默认 900 秒）、外部强杀或断电可能造成未返回的内容丢失。恢复只使用已保存的完整结果。

## 模型与机器配置

新建课题时默认勾选“创建后记住模型和角色设置”。创建成功后，下次会自动填入后端、模型、推理强度和各角色的覆盖设置。也可以直接点击“立即设为默认”，无需填写课题或启动研究。临时调整时取消勾选即可保留原有默认值。偏好单独存放在本机配置目录的 `model-defaults.json`，不包含研究内容、预算或密钥。已创建课题继续使用各自的锁定配置。

偏好设置保存在 `~/.autoresearch/machine.yaml`。可用 `AUTORESEARCH_HOME` 指向其他配置目录。默认工作目录为 `~/ResearchVaults`。配置文件保存引用的环境变量名、最近项目位置与运行工具参数。请在启动服务前由系统设置密钥，避免把密钥、用户目录或秘密材料写进课题、提示词和脚本。

| 后端 | 设置和边界 |
| --- | --- |
| codex_cli | 安装并登录 Codex CLI。使用 exec、独立 ephemeral 会话、stdin、指定模型和输出模式。订阅方式剔除 OPENAI_API_KEY 与 CODEX_API_KEY。Windows 优先使用受支持的 PowerShell 启动脚本。 |
| agy_cli | 通过 agy --help 探测参数。缺少强制模型或所选推理强度参数会拒绝运行。 |
| http_api | 选择 OpenAI 兼容协议或 Gemini，配置基地址和密钥变量名。可以使用本机兼容端点。服务必须支持所请求的模型、推理强度与结构化输出。 |
| Exa | 读取 EXA_API_KEY 或设置中指定的变量。缺少时禁用联网检索。本地参考资料仍可用。 |

Codex CLI 支持在原有四档之外显式选择 `max`、`ultra` 和 `persistent`，实际菜单以当前模型返回的档位为准。新建表单默认选中 `medium`。选择不支持当前强度的模型时，需要重新选择。若项目默认值或任一角色使用 `persistent`，请填写可验证的验收标准，命令行用 `--criterion` 指定。迭代上限、总时长和单次调用超时仍有效。手填未列出的模型 ID 时，工作台无法预检其档位支持情况。

模型、后端和推理强度在运行检查点中保存。角色覆盖为空时继承项目默认值。HTTP 临时传输错误最多在同一模型上重试两次。遇到限流、鉴权问题、协议错误或资源不足时，未完成的候选留在私有空间，状态变为 PAUSED_ON_ERROR。检查事件日志中的错误、退出码及 stderr 摘要，解决额度或配置问题后点“从检查点恢复”。如果改动过模型策略，必须还原原先的组合。运行中不会自动切换模型。单个项目同一时刻只允许一个写入者。

**数据边界** 研究数据保存在本机。运行研究时，选定的模型服务会收到问题与相关证据，这些内容可能包括本地参考资料摘录。导出包也会包含文献原件、草稿及事件记录。请审阅后再分享。服务面向可信单用户环境，不要通过公网、反向代理或端口转发暴露。

## CLI

将示例里的模型名替换为账户可用的精确 ID。命令行新建时如需关闭 Exa，传入 `--no-exa`。

```sh
uv run autoresearch new bounds --workspace ./vault --statement "研究一类有限序列的紧界" --criterion "给出可独立复验的界与取等条件" --backend codex_cli --model EXACT_MODEL_ID --reasoning-effort medium --reserve-percent 10 --no-exa
uv run autoresearch run ./vault/bounds.arproj
uv run autoresearch pause ./vault/bounds.arproj
uv run autoresearch resume ./vault/bounds.arproj
uv run autoresearch pack ./vault/bounds.arproj -o ./bounds.zip
```

run 与 resume 在前台运行。暂停可从另一个终端或网页发出。doctor 输出本机能力，所有子命令均可使用 `--help`。

## 结构与恢复

- `core/autoresearch/models` 定义 Pydantic 数据结构和模型响应。首次运行的 Director 从基本假设和文献障碍图生成 2–4 个分支。领域由输入决定。
- `engine` 使用 UCB 和 MAP-Elites 比较各探索方向，按访问次数给稀少方向额外机会。每五步、连续四步无进展或没有待执行分支时复审。每个项目顺序提交。新的 L2 与需求中的明确缺口或全部关键词匹配后，唤醒请求方并安排综合分支。匹配是文字启发式，不能替代对数学适用性的核查。
- `branches/<id>/` 下有 brief.md、notes.md、draft、scripts 和 outputs。运行时通过统一的结构化工具请求调用科学沙箱、检索或可选验证器。失效路线由 Harvester 回收。L2 候选在干净环境中复跑脚本，再由隔离上下文中的 Critic 检查。证据记录脚本 SHA-256、执行结果、图表与评审结论。
- `blackboard/` 保存 L1、L2、L-Neg 和 want_list 下的 Markdown 与 YAML 元数据。已验证卡片由数据库投影，直接修改文件无法晋级。L1 等可编辑草稿在重新打开时同步。卡片依赖禁止成环。
- `storage` 使用 SQLite WAL、外键、FTS5 与追加事件。检查点事务同时记录文件投影，异常中断后重新打开会补写已提交的文件。执行中断时保留私有草稿，恢复时将 ACTIVE 或 INTERRUPTED 分支重新排队。若服务进程异常退出，可执行 CLI resume。
- `server` 提供 [REST 交互文档](http://127.0.0.1:8420/docs) 和 `/ws/projects/{id}?after=序号` 事件续传。不同项目使用独立连接、目录和订阅。网页以 React、Tailwind、React Flow、dagre 和 KaTeX 展示。

### 迁移项目

先暂停并确认写入结束。使用“导出项目”或 pack 刷新 WAL，再将 ZIP 复制到另一台机器，通过“导入 ZIP”解压并注册。也可在项目关闭且 WAL 已刷新后复制完整目录，使用“打开文件夹”输入绝对目录。若通过 Git 迁移，应在独立研究目录操作并保留脚本原始字节，关闭自动换行符转换以免影响哈希。不要把同一项目 ID 的两个副本同时注册。目标机器需要配置相同的模型权限和使用到的工具，无须迁移 machine.yaml 或安装外部数据库。

### 执行环境

默认 local_venv 使用隔离子进程、临时工作区、时间和内存限制、环境变量白名单及 Python 审计钩子。审计钩子无法可靠隔离任意原生扩展。只在可信环境运行本机脚本、模型 CLI、Lean 或 TeX。请谨慎对待外部项目、文献和生成的程序。

```sh
docker build -f docker/sandbox.Dockerfile -t autoresearch-sandbox:latest docker
```

在系统设置选择 docker 后，Python 探针在禁网、只读容器文件系统中运行，仅挂载本次工作区和只读黑板。镜像需预先构建，无法启动时不会切回本机。该选项只控制 Python 探针。Lean 4、Z3、TeX 均为可选能力，按本机安装探测。Z3 使用 Python 的 z3-solver。LaTeX 依次检测 tectonic、xelatex、pdflatex。

在“系统设置 → 系统检测 → 研究工具”展开缺失的 Lean 4 或 Z3，确认后才会下载，完成后重新检测。Z3 通过 uv 创建本机独立环境，Lean 4 通过 elan 获取完整稳定工具链。两者保存在机器配置目录下的 tools 中，不修改全局 PATH，也不随项目导出。只需 Python 探针时可跳过安装。其他外部程序和账号凭据需要单独配置。

## 构建与验收

```sh
uv run pytest tests/unit/test_storage.py tests/unit/test_portability.py
uv run pytest tests/unit/test_backends.py tests/unit/test_tools.py
uv run pytest tests/integration/test_loop.py
pnpm --dir web install --frozen-lockfile
pnpm --dir web exec tsc --noEmit
pnpm --dir web build
uv run pytest tests/e2e/test_server.py
uv run autoresearch serve --no-browser
```

确认根页面和 /api/system/doctor 均返回 HTTP 200，关闭测试服务后运行全套测试和打包。

```sh
uv run pytest
uv build
```

在 dist 中生成 wheel 和 sdist。测试使用模拟模型、模拟外部 HTTP、真实 SQLite、真实 Python 子进程及本地 ASGI 服务。测试无需账户密钥。

### 桌面与发布

`desktop/src-tauri` 使用 Tauri v2 包装同一工作台，PyInstaller sidecar 提供本机 API 与静态页面。开发 Web 时无需 Rust。原生构建需要 Rust stable、Tauri 的系统依赖和本机目标平台对应的 sidecar。构建细节见 [发布流程](.github/workflows/release.yml)。[持续集成](.github/workflows/ci.yml) 负责回归验证。发布流程由推送 v* 标签触发，在 Windows、macOS 和 Linux 上生成安装包并发布到 GitHub Releases。发布前请检查版本号、签名和仓库权限。
