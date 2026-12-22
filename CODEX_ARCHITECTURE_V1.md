# AutoResearch 全自主纵深科研 Agent 集群技术设计文档

**CODEX_ARCHITECTURE_V1 · 外部独立评审稿 · 2026-12-23（UTC+8）**

| 项目 | 范围 |
|---|---|
| 读者 | 无法访问源代码、项目数据库和本机模型会话的系统架构师 |
| 实现基线 | AutoResearch 0.3.0，Git `72cf5d14bcffd21bd21f0c0f2310e7e7db159ea2` 加本机工作区，下文简称 V1 现状 |
| 提案基线 | 本文的下一代设计，以下简称目标架构。尚未实现、压测或在真实课题上运行 |
| 部署边界 | 当前产品是本地、单用户、按课题隔离的科研工作台。“集群”指逻辑上的多 Agent 并发与协作，目前没有多机共识、节点选举或云端执行集群 |
| 核心决策 | 保留每个项目一个权威提交者。把研究决策委派给可被唤醒的方向负责人。用可追溯的证据和依赖约束协调不同方向 |
| 文档边界 | 本文不依赖仓库外的附件。路径是追溯线索，关键算法和协议均在文内展开。示例省略用户身份、密钥、本机路径和未公开的研究原文 |

## 阅读约定

全文按**当前实现 → 目标设计 → 演进路径 → 同题运行实例**组织。若只做第一轮评审，建议先读第 9、10、13、22、26 节，然后针对感兴趣的保证回查具体机制。

| 导航 | 主要内容 |
|---|---|
| [第一部分 · 现状](#as-is) | 第 1–3 节是系统边界、拓扑和角色。第 4–7 节是调度、上下文、模型与恢复。第 8–9 节是验证、产物、实测和限制 |
| [第二部分 · 目标设计](#to-be) | 第 10–12 节是设计选择、决策权和交接。第 13–17 节是投递、依赖、资源和验收。第 18–19 节是设计来源与未验证假设 |
| [第三部分 · 演进](#evolution) | 第 20–22 节是变更矩阵、迁移与回退、故障测试和比较口径 |
| [第四部分 · 运行实例](#case-study) | 第 23 节是现场历史。第 24–26 节是可手算的统一任务及两种运行推演 |
| [附录](#evidence-index) | 关键源码与测试的检索入口、开放评审问题 |

| 标签 | 含义与解释边界 |
|---|---|
| **[代码事实]** | 可由当前工作区的源码、约束或测试实现直接确认。测试文件存在不代表覆盖全部运行情形 |
| **[历史观测]** | 来自一个本地课题的只读事件、检查点和状态快照。期间运行过多个构建版本，不能用单次现场记录归因某个版本 |
| **[验证记录]** | 已发生的软件测试、离线复现或打包检查。其结论只覆盖所测路径 |
| **[实现推论]** | 从代码路径推导的风险或后果，尚未统计发生频率 |
| **[外部依据]** | 既有论文、公开源码或工程记录。用于说明设计来源，实验结果属于原研究 |
| **[设计提案]** | 我建议引入的机制、约束、数据结构或接口。图中的新组件和状态不表示已部署 |
| **[待验证]** | 对可靠性、成本或研究质量的预期，附可否证的方法 |
| **[示例推演]** | 构造的同题场景。可手算的结果标为 **[解析计算]**，不冒充传感器数据、模型实跑、沙箱结果或论文成果 |

各节开头的标签覆盖本节文字、表、图和伪代码，直到出现更具体的标签。所有伪代码均为等价说明或设计草图，不要求读者执行。Mermaid 图配有文字解释，纯文本阅读不会丢失关键条件。

### 执行摘要

**[代码事实]** 现有系统能把研究问题分解成递归探索树，动态填充并发槽，保留分支会话，归档实验材料，调度独立复现和评审，再把可复用结论写入共享黑板。普通分支已能并行前进。全局文献补查和阶段复审仍要求分支工作收尾。父节点表示研究来源，缺少负责接收子任务结果并继续决策的生命周期。

**[历史观测]** 样本课题前 11 次步骤提交后已创建 32 个分支和 43 条需求，未产生 L2。11 次成功的分支整理调用耗时中位数约 124 秒。一次整理输出格式错误触发项目级暂停。一次恢复至首次复审启动相隔 632 秒，其间包含文献续跑和新一批调研。现场数据能够定位等待点，不能证明改变架构能提高发现率。

**[设计提案]** 把“谁负责下一步”“结论依据什么”“当前在等什么”分别建模。作者直接交接，方向负责人决定怎样继续，全局 Planner 处理跨路线冲突、预算与终止。每个已持久化的重要发现可以立刻被相关方看到，只有依赖满足的决策才允许提交。保留严格模型锁定、独立评审、项目隔离与恢复能力。优先证明信息没有丢失、错误没有扩散，再优化吞吐量。

---

<a id="as-is"></a>

# 第一部分　当前真实架构（As-Is）

## 1. 系统目标、术语和能力边界

**[代码事实]** 用户给出课题、问题陈述、验收条件及可选的初始公理、已知障碍、隐含假设。研究模型决定假设、方法、实验和后续方向。宿主程序负责分支身份、预算、工具调用、输出校验、证据归档、状态转换和可视化。产品的目标是支持持续研究、反复验证和可迁移恢复。当前的“自主”需要用户显式启动、在硬错误后恢复、选择模型变更并按需发起论文写作。

- **Agent 角色**是提示、输出契约、模型配置和工具权限的组合。**调用**是一次后端请求。**分支**是可跨调用存活的研究路线。**Worker** 是调度器执行一次分支步骤时创建的异步任务。四者不能通过数量直接互换。
- **一次迭代**指一个分支步骤的最终提交。初始化、工具轮次、整理、复审、文献调研和论文写作均不单独增加该计数。
- **研究谱系**记录探索如何衍生、哪些分支参与综合。**证据依赖图**记录研究卡片之间的逻辑引用。**Want** 是分支向项目提出的缺口。三种关系拥有不同的生效规则。
- **L0** 是私有研究工作和未提交材料的概念层。**L1** 是共享但未达到 L2 标准的主张。**L2** 具备指定复现记录及独立评审通过记录。**L_NEG** 保存障碍、失败或被否决的主张。L2 的含义受脚本、输入、评审和适用条件限制。

### 1.1 实现范围矩阵

| 能力 | 状态 | 当前保证与界限 |
|---|---|---|
| 本地项目封装、导入导出、恢复 | 已实现 | 每课题一个 `.arproj` 目录。外部凭据与 CLI 原会话的可用性不随项目复制 |
| 多路线并发、递归子分支、综合与剪枝 | 已实现 | 在每项目上限内按步骤调度。无固定树深上限，受预算、模型与存储限制 |
| 按项目、角色、指定分支切换模型 | 已实现 | 使用精确后端、模型及推理强度。原生 CLI 内部子代理没有独立的项目级配置入口 |
| 研究报告和作者归属 | 已实现 | 原生报告先归档再整理，卡片记录来源，部分旧检查点依赖原策略恢复归属 |
| 跨分支知识复用与自动唤醒 | 部分实现 | 有黑板、全文匹配、Want 与综合。没有显式订阅协议和语义充分性证明 |
| 上下文隔离 | 部分实现 | 分支工作区与模型会话分离。宿主会主动提供部分全局材料，工具权限也受后端能力影响 |
| 主动检索与局部文献任务 | 部分实现 | 可直接调用检索工具，另有集中补查。没有独立、可追踪、定向回投的检索任务队列 |
| 可观察性与计划更新 | 部分实现 | 页面能显示实时活动。Director 在特定边界重新读取有限摘要 |
| 结果验证与最终验收 | 部分实现 | 有脚本检验、可选形式工具和独立 Critic。项目完成仍依赖 Director 的判断 |
| 中断和长时自治 | 部分实现 | 支持项目级暂停、中断和检查点续跑。没有无人值守进程监督、每任务独立抢占或严格总费用上界 |
| 论文产出 | 部分实现 | 可以写 TeX、编译和修复。不能保证产出 PDF，缺少逐条主张到证据的强制核验 |
| 分支责任人收件箱、可恢复的逐级决策、失效传播 | 尚未实现 | 当前父子关系、事件日志和静态依赖边不提供这些语义 |
| 分布式资源调度、完全自动发表 | 尚未实现 | 本地产品未提供这些能力，目标架构也不默认允许自动发表 |

### 1.2 版本与证据范围

提交 `72cf5d1` 已包含按 Agent 指定模型、配额预检期间重选模型、归属保护、策略文件落盘异常处理和动态分页修复。本机另外有未提交的 Windows Codex npm 启动路径、Exa 凭据解析、工具检测和设置页等修改。文中涉及这些差异处明确标注“本机增量”。仅按 Git 提交取得的副本不会包含这些增量。`SPEC.md` 和历史指南用于了解设计意图，出现差异时以下述执行路径为准。

## 2. 部署拓扑和模块

**[代码事实]** 以下源码简写以 `core/autoresearch/` 为根。`web/`、`desktop/`、`scripts/`、`tests/` 从仓库根目录起算。

```mermaid
flowchart TB
    U["用户"] --> W["React 工作台"]
    U --> C["命令行"]
    D["Tauri 桌面启动器"] --> P["本机 Python 服务进程"]
    D --> W
    W -->|"HTTP 命令和查询"| API["FastAPI 路由"]
    P --> API
    C -->|"直接运行或恢复"| R["Runner · 每项目一名运行所有者"]
    API --> J["进程内 jobs 表"]
    J --> R
    R --> S["调度、上下文、检查点"]
    S --> G["模型准入与后端适配"]
    G --> CLI["Codex CLI / Antigravity CLI"]
    G --> H["OpenAI 兼容或 Gemini HTTP"]
    S --> T["检索、实验、验证、写作"]
    T --> X["本地索引 / Exa / 子进程 / Docker"]
    S --> DB[("项目 SQLite")]
    T --> DB
    DB --> F["文件投影、报告、脚本和 blobs"]
    DB --> EV["事件游标与活动聚合"]
    EV -->|"WebSocket 增量与 HTTP 快照"| W
    CFG["机器配置、工具与凭据引用"] --> R
    CFG --> G
```

桌面版 Rust 外壳选择回环端口，启动打包的 Python sidecar，以子进程输出的 Uvicorn 绑定信息确认就绪，再打开受同源导航限制的 WebView。浏览器版和桌面版共享服务与前端。CLI 也可绕过 HTTP 直接运行同一 Python 引擎。Web 服务内的 `jobs[project_id] = (runner, task, kind)` 只知道本进程创建的任务，跨进程依赖文件锁和项目数据库协同。

| 层 | 实现与代表入口 | 关键职责 |
|---|---|---|
| 工作台 | React 19、TypeScript、Vite、Tailwind、React Flow、Dagre、KaTeX、React Markdown。`web/src/App.tsx` | 项目、树、黑板、参考文献、产物、研究动态、实时操作 |
| 桌面与打包 | Tauri 2、Rust、shell 插件、PyInstaller。`desktop/src-tauri/src/main.rs`、`scripts/build_sidecar.py` | 管理服务进程，打包静态页面、SQL、沙箱子程序与科学计算依赖 |
| 服务与命令行 | Python ≥ 3.12、FastAPI、Uvicorn、asyncio、Pydantic v2、httpx。`cli.py`、`server/app.py` | 请求校验、任务启动、状态读取、设置和事件尾随 |
| 运行引擎 | `engine/runner.py`、`scheduler.py`、`progress.py`、`guardrails.py` | 生命周期、选支、预算、暂停、恢复、错误记录 |
| Agent 执行 | `engine/prompts.py`、`native.py`、`backends/registry.py` | 选择执行协议，隔离调用，解析响应，保留模型来源 |
| 验证与工具 | `engine/critic.py`、`tools/registry.py`、`tools/python_sandbox.py` 等 | Python、NumPy、SciPy、SymPy、mpmath、Matplotlib，可选 Lean、Z3、TeX |
| 数据 | SQLite WAL、FTS5、YAML、Markdown、JSON、内容寻址文件、filelock | 结构化权威状态、检索、检查点、可迁移档案。没有外部消息队列或向量数据库依赖 |

### 2.1 控制接口与边界

`server/routes_projects.py` 管理项目注册、打开、导入、打包及参考资料。机器端近期项目登记表将项目 ID 映射到本机路径，并比对创建事件中的 ID。重复映射会产生冲突。调用者不能通过普通项目 ID 任意选择其他目录。

下表的相对地址以 `/api/projects/{id}` 为前缀。

| 操作 | 当前接口与语义 |
|---|---|
| 开始或恢复 | `POST /run`、`POST /resume`。受理后启动异步任务，HTTP 202 只表示受理 |
| 收尾或强制中断 | `POST /pause` 记录请求。`POST /interrupt` 需本工作台持有运行任务且已进入收尾状态 |
| 修改策略 | `PUT /model-policy` 带完整 `expected`、`policy`、可选 `restart`。`PUT /budget` 需获得项目锁 |
| 写作 | `POST /manuscript` 作为与研究互斥的任务启动 |
| 读取 | `GET /tree`、`/branches/{branch_id}`、`/blackboard`、`/literature`、`/activity`、`/events`、`/artifacts`、`/blobs/{sha256}` |
| 机器级 | 以 `/api/system` 为前缀的 `/config`、`/doctor`、`/quota`、`/subscription`、模型目录和工具安装路由。`POST /api/topic-advisor/chat` 处理建项前咨询 |
| 订阅 | `/ws/projects/{id}?after=序号` 从 SQLite 读已提交事件，每批至多 128 条，空闲时约 250 毫秒检查一次。页面按需刷新快照 |

服务具备本机 Host 和 Origin 检查。部署假定可信的本地单用户环境。它没有多租户身份体系、进程间租户隔离或面向公网的授权模型。外部模型可收到课题、证据摘录、工具结果和临时工作材料，允许哪些材料离开本机需要单独审视。

### 2.2 运行观察与控制的差别

**[代码事实]** `engine/activity.py::CallTrace` 以 `AGENT_STARTED` 的事件序号关联进度和完成。原生 CLI 的公开更新由 `engine/live_activity.py` 归类，命令只显示用途摘要，子代理以调用内的编号呈现。服务端从追加日志归并每个调用的进度、时长和已报告用量。页面按角色或历史游标查询，首屏还会附带较早但仍活跃的分支。这个视图不负责触发 Director。

使用量是可解析的后端回报之和。缺少回报的请求依然计入启动次数，不能据此重建准确的总开支。公开动态的裁剪规则也不能推广到整个项目包，私有草稿、脚本、实验日志和参考原件仍可能含敏感内容。技术评审只需本文，不需要附带项目包。

## 3. Agent 角色、权限与生命周期

**[代码事实]** `models/manifest.py::RoleOverrides` 定义七个可配置项目角色。Organizer 是派生的结构化整理调用。Topic Advisor 发生在建项前。调度器、预算器、检索器和验证执行器是程序组件。表中“读写”描述宿主传入的材料与请求的工作模式，具体操作系统权限随适配器、CLI 和机器策略而异。

| 角色 | 触发与输入 | 输出与决策范围 | 工作区、工具、结束方式 |
|---|---|---|---|
| Topic Advisor | 用户在建项前咨询，输入草稿、历史消息及本轮问题 | 返回建议和候选问题草稿。由用户决定是否用于项目 | 复用 Director 模型，临时只读上下文，独立额度检查。不会打开项目或创建分支 |
| Literature 文献调研 | 初始或新增检索需求。规划时读取题目、问题、缺口及近期检索词，归纳时读取有出处的片段 | 提出查询，归纳已知结果、障碍或反证。无权写研究目标、创建路线或晋升证据 | 两个独立的结构化步骤，宿主执行检索。无可用片段时可跳过归纳，按批归档 |
| Director 研究指导 | 初始化时看问题和文献线索。复审时看项目问题和全局摘要 | 初始公理、假设、障碍、根方向。复审提出剪枝、优先级、新分支和完成建议 | 临时只读工作区，允许宿主文献工具。CLI 可用原生研究后整理，跨复审通过项目状态衔接 |
| Explorer 探索 | 被选择的非综合分支。接收题目、本支笔记、父来源、相关卡片及缺口 | 提出继续、分叉、阻塞、候选或死路，允许同时提交其他建议 | 分支 `draft/` 可写。可用检索、Python、形式工具。原生 CLI 可续接同一分支会话 |
| Synthesizer 综合 | `epistemic_move=SYNTHESIS` 的分支，输入多个来源与依赖 | 对照已有结果，尝试新推导或指出不相容，返回与 Explorer 相同的输出类型 | 自己的分支工作区和会话。不会直接接管来源分支的原始会话 |
| Organizer 成果整理 | 原生 Director、Explorer、Synthesizer、Harvester 的报告归档后 | 从报告和文件清单提取对应角色的结构化结果。无独立晋升权 | 临时目录，复制该次快照。无宿主工具列表，跟随对应作者角色当前有效模型。每次消耗独立调用 |
| Critic 独立评审 | 目标为 L2 且复现通过。接收候选、脚本、运行结果与相关卡片 | 给出晋升、降级或拒绝，可请求一次显式反例实验及后续裁决 | 每次新建临时只读上下文，不延用作者会话。可请求 Python、Lean、Z3。可与作者使用同模型 |
| Harvester 成果回收 | 分支报告死路或 Director 剪枝时，读取该支节点、原因、私有笔记尾部与脚本名 | 提出可挽救的局部结果、失败边界或工具。也可返回空列表 | 使用对应分支目录，只读请求。候选仍走正常验证。CLI 原生结果也要整理 |
| Manuscript 论文写作 | 显式写作请求，接收选定黑板材料、图表和文献线索 | 写 `main.tex` 并根据编译反馈修订，能返回未编译的源文件 | 独立时间戳目录可写，允许本地文献和编译。单独启动，结束后恢复先前研究状态 |

**权限的真实边界。** `tools/registry.py::allowed_tools` 取角色允许列表、项目开关与机器能力的交集。`engine/prompts.py` 还会对整理和调研禁用宿主工具轮次。原生 CLI 另有自身的命令、搜索、MCP 和子代理能力。宿主列表不等于对 CLI 全部原生行为的强制阻断。Codex 传递 `read-only` 或 `workspace-write`，AGY 主要传入通用 `--sandbox`，HTTP 模型只看到被序列化的输入。普通 Agent 的调度决策通过宿主校验和提交，模型输出本身不直接执行 SQL。

### 3.1 一次研究可以有两层委派

```mermaid
flowchart LR
    R["项目调度器"] --> A["分支 A · 持久身份"]
    R --> B["分支 B · 持久身份"]
    A --> C["本次 CLI 研究调用"]
    C -.-> D["原生子代理 · 临时上下文"]
    C -.-> E["原生子代理 · 临时上下文"]
    D -.-> C
    E -.-> C
    C --> F["A 的归档报告"]
    F --> G["独立整理调用"]
    G --> H["宿主验证与提交"]
    B --> I["B 的独立执行路径"]
```

项目分支可以分配模型、保存检查点、出现在探索树中。CLI 内部子代理由提供方管理，部分活动可以显示，通常没有自己的项目分支 ID 或独立恢复记录。原生提示要求使用相同模型、推理强度和沙箱并等待子代理返回。Codex 还传入委派默认值，适配器检查可识别的模型与强度回报。未上报的内部行为没有端到端证明。配置 8 个分支槽位并不保证恰好只有 8 个进程、8 次模型调用或 8 个计费单元。

## 4. 从研究任务到一次提交

**[代码事实]** 主要调用链为 `Runner.run → _initialize → _explore → _claim → _step → _candidates → evaluate → _commit_cards`。恢复、调研、复审和写作有各自的分支。下图把可能重复的路径画成循环，不代表所有任务都经过所有角色。

```mermaid
flowchart TD
    INPUT["建项或显式恢复"] --> LOCK["取得项目锁并同步文件"]
    LOCK --> CHECK{"待续写作？"}
    CHECK -->|"是"| PAPER["恢复写作任务"]
    CHECK -->|"否"| VERIFY["校验模型策略与检查点"]
    VERIFY --> INIT{"已初始化？"}
    INIT -->|"否"| SURVEY["如有来源则调研"]
    SURVEY --> DIR["Director 建立 2 到 4 个根方向"]
    INIT -->|"是"| LOOP["调度循环"]
    DIR --> LOOP
    LOOP --> REST{"有未完工作？"}
    REST -->|"有"| RESUME["优先恢复既有步骤"]
    REST -->|"无"| WAKE["匹配需求与唤醒"]
    RESUME --> LOOP
    WAKE --> IDLE{"分支已收尾？"}
    IDLE -->|"是"| LIT["按条件补查文献"]
    IDLE -->|"否"| ADMIT["检查是否应停止补位"]
    LIT --> DUE{"到期复审或无待选分支？"}
    DUE -->|"否"| ADMIT
    DUE -->|"是"| REVIEW["指导复审与必要的成果回收"]
    REVIEW --> DEC{"结束、等待或继续"}
    DEC -->|"结束"| DONE["COMPLETED"]
    DEC -->|"同一步已复审且无工作"| WAIT["PAUSED"]
    DEC -->|"继续"| LOOP
    ADMIT --> RUN["在额度和并发上限内运行分支"]
    RUN --> STAGE["归档、校验、按需复现与评审"]
    STAGE --> COMMIT["事务提交本支结果与派生分支"]
    COMMIT --> LOOP
```

### 4.1 建项和初始化

1. CLI 或 Web 将 `Problem`、`ModelPolicy`、`Execution` 写入 `manifest.yaml`，建立项目目录和数据库，发出 `PROJECT_CREATED`。建项前的课题咨询是可选步骤，不占项目迭代。
2. `Runner.session` 获取 `.lock`，执行 `sync_capsule`。检查存储和路径，核对文件，导入允许编辑的草稿，更新参考索引。显式恢复写作时先处理 `manuscript_pending`。
3. 研究运行校验模型锁，迁移旧的单分支检查点，重新排队遗留的 `ACTIVE/INTERRUPTED`，清除活动列表和上次错误显示。未初始化的项目进入 `INITIALIZING`。
4. 满足检索条件时先完成调研。Director 收到 `AXIOM_INIT`。输出的 `initial_axioms`、`known_barriers`、`hidden_assumptions` 与原项目字段去重合并。`AxiomInitOutput` 要求 2–4 条根假设和至少两个不同的 `niche_tag`。初始方向不能引用尚不存在的综合来源。
5. 宿主在同一数据库事务中登记分支、写入初始化检查点、安排清单文件投影并记录初始化事件。用户提供的条件与模型补充项进入同一问题对象，当前缺少逐条字段的独立来源标记。

### 4.2 单次分支执行

```mermaid
sequenceDiagram
    participant R as Runner
    participant B as 分支 Worker
    participant M as 研究后端
    participant O as 整理调用
    participant V as 复现与评审
    participant D as 项目数据库
    R->>D: 认领分支，登记 ACTIVE 和步骤检查点
    R->>B: 创建独立 Context 与 Progress
    B->>D: 保存首次输入快照
    alt 原生 CLI 研究
        B->>M: 载入或新建分支会话
        M-->>B: 报告、文件或工具请求
        B->>D: 归档报告，再保存文件清单
        B->>O: 只提供本次报告、文件快照与可用标识
        O-->>B: 结构化结果
    else 结构化执行
        B->>M: JSON 契约与可用工具
        M-->>B: 结构化结果或工具请求
    end
    B->>D: 保存答案来源与私有笔记
    opt 存在目标为 L2 的候选
        B->>V: 依次检查依赖、复现、独立评审
        V-->>B: 每项候选的证据与裁决
    end
    opt 报告为死路
        B->>B: 调用 Harvester 并处理其候选
    end
    B->>D: 一次提交卡片、子分支、需求、统计与事件
    B-->>R: 唤醒调度循环
```

每个 Worker 第一次取得父节点和综合来源的标题、假设、摘要，连同问题、笔记、黑板与线索构造输入。`Progress.step.input` 固定这一快照，防止暂停后另一条路线的新进展悄悄改变当前步骤的前提。当前步骤后续的候选检查仍可能重新读取数据库中的依赖和相关卡片。

少数关键字段的精简类型如下。`?` 表示可选。主键、来源模型、提交序号及实际晋升等级由宿主决定。

```text
BranchProposal = {
  title, hypothesis, epistemic_move, niche_tag,
  merged_from: BranchID[], depends_on: CardID[], priority_score = 0.5
}
ExplorerOutput = {
  outcome: CONTINUE | SPAWN_CHILDREN | BLOCKED_NEEDS_WANT | DEAD_END | SUBMIT_CANDIDATE,
  candidate_cards: CandidateCard[], child_branches: BranchProposal[],
  want_items: WantProposal[], summary_markdown
}
CandidateCard = {
  tier: L1 | L2 | L_NEG, title, card_type, statement, assumptions[], scope_boundary,
  repro_script?, repro_script_uri?, depends_on: CardID[]
}
WantProposal = { title, formal_gap, known_context, keywords[] }
DirectorOutput = {
  completed: bool, branches: (BranchProposal + parent_id?)[],
  prune: BranchID[], priorities: (niche_tag, priority_score)[], summary_markdown
}
```

`models/verdicts.py` 对分叉、阻塞、提交候选分别要求有子提案、需求、候选。数组可以同时非空。即使 `outcome=CONTINUE`，宿主也能同时创建子分支、卡片和需求。由此可解释“父分支继续研究，子分支同时开始”。

### 4.3 状态不等于科学判定

| 输出或操作 | 现有分支状态 | 语义限制 |
|---|---|---|
| 认领 | `PENDING → ACTIVE` | 只代表开始执行一步 |
| `CONTINUE` | `PENDING` | 保留同一身份，下一次还要参与选支 |
| `SPAWN_CHILDREN` | `SOLVED` | 父步骤交出后续工作，未必证明了原假设 |
| `SUBMIT_CANDIDATE` | 有晋升为 `VERIFIED`，否则 `SOLVED` | 一个分支一项候选过关，不代表其全部主张通过 |
| `BLOCKED_NEEDS_WANT` | `HIBERNATED` | 最终一个未满足需求关闭后才可能唤醒。`BLOCKED` 是现有可接受状态，常规此路径写入的是 `HIBERNATED` |
| `DEAD_END` 或被复审剪枝 | `PRUNED` | 通常先调用回收角色。复审剪枝还会关闭该分支开放的 Want |
| 收尾或致命错误 | 活跃步骤回到 `PENDING` 或先记 `INTERRUPTED` | 续跑时优先处理已有检查点。计算中断不代表研究假设被证伪 |

## 5. 调度、并发与通信语义

**[代码事实]** `engine/runner.py::_explore` 负责并发控制，`engine/scheduler.py` 提供基于当前数据库快照的决策。项目内一次运行持有文件锁，分支任务在同一 asyncio 事件循环内并发。`dataclasses.replace` 产生独立的角色、结果归属和进度状态，仍共享项目清单、主连接、机器配置与预算。模型调用不跨越 SQL 写事务。工具可能用线程、子进程及单独连接写入实验记录，暂停端点也使用另一个连接。因此“单写入者”指一个研究运行所有者和串行化的业务提交，不代表进程只持有一条连接。

### 5.1 选支公式

对所有分支按 `niche_tag` 累计访问次数，包含已关闭分支。对每个待执行分支 i，令 `N` 为总访问次数，`n_i` 为本支次数，`n_g` 为同方向次数，`Q_i` 为历史收益均值，`p_i` 为优先级。实现等价于下式。

```text
L = ln(1 + N)
score(i) = Q_i
         + sqrt(2 * L / (1 + n_i))
         + sqrt(L / (1 + n_g))
         + tanh(p_i - 0.5)
         - 1{同一 niche 当前已有 ACTIVE 分支}

reward = 1{本步骤至少一张卡片升入 L2}
Q_i' = (n_i * Q_i + reward) / (n_i + 1)
```

先选每个方向的最高分，再从这些候选中选最高分。按创建时间和 ID 顺序扫描，分数相同保留先遇到的候选。活跃方向受惩罚，仍可能再次入选。每一步不论晋升几张卡，收益至多为 1。全局停滞计数在晋升时清零，否则加一，Director 复审完成也清零。

### 5.2 何时会等待

```text
若有首个硬错误，停止派发
若需收尾或预算到界，转入 Drain
若无活跃任务且存在未完的全局 review 或 literature，先续办
尝试匹配 Want，收集未由活跃任务占用的 inflight:<分支>
若无活跃任务且无待恢复分支，执行一次满足条件的集中调研
读取动态并发上限与剩余迭代名额
due = (floor(n/5) > floor((reviewed or 0)/5) 或 stagnation >= 4)
      且 reviewed != n
若无活跃任务、无待恢复分支，且 due 或无可选分支
    本步尚未复审则调用 Director，否则暂停等待
若 due 且无待恢复分支，停止补入新分支
若有待恢复分支，先按槽位恢复它们
其余情况按 score 补位，每创建一个 Worker 让出一次事件循环
等待任务结束或容量变化事件，回收已完成任务，重新计算
```

- `max_parallel_workers` 是机器偏好中每项目的分支上限，允许 1–128，默认值为 CPU 数一半向下取整后限制在 1–2。本机样本配置为 8，运行期间曾调整。调高会唤醒运行中的本工作台调度器，调低允许已启动的步骤收尾。多个项目没有统一的全机模型槽位。
- 有迭代上限时，活跃任务共同占用剩余名额。时长在准入点检查，不能据此保证所有在途调用到点即停。
- 普通阶段中，一个分支完成后即可补位。达到复审条件时，会暂停新派发，等待已有任务排空。大批并行提交可能越过第 5 步才进入首次复审。此时文献补查还可能先于 Director。
- `_review` 逐个回收符合条件的待剪枝分支，再在事务中写回卡片、剪枝、关闭需求、调整方向优先级、生成新分支、记录 `reviewed`。若 `completed=true`，写入 `COMPLETED`。当前没有逐条遍历验收标准的独立终止证明。

### 5.3 分支生成、逻辑依赖和唤醒

根分支获得 `B-001` 一类 ID，普通后代将数字后缀附在父 ID 上。`_spawn` 为后代继承父分支已有的 `branch_cards` 及父分支产出的 L2，再加入提案显式依赖。`parent_id` 只有一个，`merged_from` 可以有多个，综合来源不自动等价于所有来源卡片的逻辑依赖。

`resolve_lineage` 检查引用存在性及来源去重。若综合提案只剩一个其他来源且有直接父分支，父分支可以补为第二个来源。若只有直接父分支，保留任务内容，转换为 `DEEP_DERIVATION`。无直接父分支且不足两个不同来源时拒绝。发生转换时记录 `BRANCH_LINEAGE_RESOLVED`。

```mermaid
flowchart LR
    A["分支 A 提出缺口"] --> W["Want OPEN"]
    B["分支 B 提交 L2"] --> M{"时间窗与文本匹配"}
    W --> M
    M -->|"命中"| S["SATISFIED 并绑定卡片"]
    M -->|"未命中"| W
    S --> N{"A 尚有 OPEN 需求？"}
    N -->|"有"| H["保留下一条需求"]
    N -->|"无且 A 已休眠"| P["A 重新排队并提高优先级"]
    P -->|"若卡片来自其他分支"| X["另建综合分支"]
```

`match_wants` 仅检查已由 Critic 批准的 L2，时间下界为请求方创建需求前最近一次 `STEP_STARTED`，没有时取需求创建时间，以覆盖并发生产者先于需求提交的情况。匹配卡片标题和陈述中的完整缺口，或全部非空关键词。中文采用子串规则，其他文本有词边界约束。匹配与关联在事务中写入，真正唤醒休眠分支时优先级增加 2。该机制不会对关键词相符的结论再做一次“是否足以解决这个缺口”的独立语义验证。

## 6. 模型、调用协议、上下文和记忆

### 6.1 精确模型策略

**[代码事实]** `models/manifest.py::ModelPolicy.for_role` 返回不可拆分的 `(backend, model, reasoning_effort)`。以下为合法形状示例，模型名是占位符。已有分支才能经项目接口设置分支覆盖。

```json
{
  "strict_pin": true,
  "halt_on_error": true,
  "default": {"backend": "codex_cli", "model": "model-a", "reasoning_effort": "high"},
  "role_overrides": {
    "critic": {"backend": "http_api", "model": "model-b", "reasoning_effort": null}
  },
  "branch_overrides": {
    "B-002.1": {
      "explorer": {"backend": "agy_cli", "model": "model-c", "reasoning_effort": "medium"}
    }
  }
}
```

1. Organizer 使用 `organize_for` 指向的作者角色解析模型。先看本分支该角色的配置，再看项目角色配置，最后取项目默认。新子分支不继承父分支的特定模型。分支可覆盖自身 Explorer 或 Synthesizer、Critic、Harvester。全局角色没有分支覆盖。
2. `strict_pin` 和 `halt_on_error` 必须为真。Codex 可使用扩展推理强度，选择 `persistent` 需要至少一条非空验收标准。这里的推理档位与“持久会话”是两个独立概念。
3. 手动切换时，服务比较预期配置、磁盘清单、已有策略检查点和活跃内存策略。合法时保存原始策略、当前策略、清单投影和 `MODEL_POLICY_CHANGED` 事件，随后更新运行时。若数据库已提交但清单文件替换发生 I/O 错误，活跃内存采用已提交策略并请求收尾，接口返回 503。
4. 默认保留正在执行的调用和它的工具往返。首轮调用若在额度查询期间被改配，`Progress.admit` 识别过时模型，`Context.ask` 重新选择协议与预检。`restart=true` 会请求中断本项目的全部研究调用并续跑。变更落盘、中断、重启是连续动作，后两者没有与配置提交组成一个可回滚的跨过程事务。
5. 切换后的整理可以用新模型处理旧报告。`result_pins` 将成功产出与实际作者绑定，命中已保存答案时恢复原归属。卡片主字段主要保留后端和模型，评审证据、调用事件或检查点还可含推理强度。手工改清单造成锁定不一致时，恢复校验会拒绝推进。

### 6.2 两条执行路径

```mermaid
flowchart TD
    Q["Context.ask"] --> PIN["解析角色、分支与当前模型"]
    PIN --> MODE{"适用的执行协议"}
    MODE -->|"已归档原生报告"| ARCH["核对报告和文件快照"]
    MODE -->|"新原生研究"| NAT["CLI 自由研究"]
    MODE -->|"HTTP 或结构化角色"| STRUCT["按 schema 组织请求"]
    NAT --> TOOL{"工具请求或最终产物"}
    TOOL -->|"请求宿主工具"| T["检查权限并执行"]
    T --> NAT
    TOOL -->|"研究报告"| SAVE["先存 Markdown 后存文件清单"]
    TOOL -->|"论文源码"| TEX["写作专用流程"]
    SAVE --> ARCH
    ARCH --> O["Organizer 独立整理"]
    O --> STRUCT
    STRUCT --> CACHE{"已缓存合法答案？"}
    CACHE -->|"否"| CALL["调用模型并做格式检查"]
    CALL -->|"工具请求"| TOOLS["执行并追加受限工具历史"]
    TOOLS --> CALL
    CALL -->|"最终结果"| VALID["类型、来源、血缘与引用校验"]
    CACHE -->|"是"| RETURN["返回类型化对象"]
    VALID --> RETURN
```

- **原生研究。** `engine/native.py::enabled` 允许 Director、Explorer、Synthesizer、Harvester、Manuscript 在支持原生协议的 CLI 上自由研究。原生作者主要返回普通 Markdown，也可在中间回合请求宿主工具。写作直接处理 TeX。旧结构化步骤有兼容分支，已归档的报告即使切换为 HTTP 也优先走原报告的整理路径。
- **整理的输入边界。** `_organizer_input` 在新临时目录恢复校验过的文件，提供作者、任务类型、报告、清单、报告 URI 和至多 12 个文本摘录，每个至多 4,000 字符。部分角色另附当前和现有分支 ID。Organizer 不共享 A、B、C 的完整研究对话。它逐份把报告解释成决策对象，仍有遗漏、误提取和额外等待的风险。
- **提取校验。** `validate_extraction` 检查血缘、脚本来源及依赖。脚本 URI 必须出现在清单中，内联脚本需能在报告或相同脚本文件中找到。未能据此证明作者的科学主张正确。
- **结构化执行。** `engine/prompts.py::Context._ask` 通过 JSON Schema 和 Pydantic 处理最终对象。可用工具时允许先返回 `tool_call={name,input}`。调用历史按步骤保存，单个工具结果截取至 24,000 字符，结构化循环最多 12 轮，达到上限报错。原生研究的宿主工具循环使用最近 8 项结果，没有同一套 12 轮限制。工具结果与已有文献均按不可信材料处理。
- **缓存。** `Progress.call` 按顺序索引和 `SHA256(role, branch_id, schema 名, 规范化输入)` 命中，探索和综合对节点元数据及已增写笔记做归一化。失配截断后面的调用记录。缓存针对同一步骤恢复，不是跨课题的语义缓存。调度器可重用已经验证的回答，无法保证未返回的远程请求从未被计费。

### 6.3 后端差异

| 适配器 | 输入与会话 | 关键约束 |
|---|---|---|
| `backends/codex_cli.py` | 参数向量指定模型、强度、工作目录、沙箱，stdin 输入提示，读取 JSON 事件与最终文件。结构化调用提供闭合的 schema | 探索或综合的原生调用可按线程 ID 恢复，其余请求通常传 `--ephemeral`。原生模式设置默认子代理模型与强度 |
| `backends/agy_cli.py` | 探测帮助信息，按支持情况使用 stream-json、JSON Schema 和 conversation ID | 缺必要参数或指定强度能力时拒绝运行，结构化响应经本地解析校验。后端可见字段和权限能力不同于 Codex |
| `backends/http_api.py` | OpenAI 兼容 Chat Completions 或 Gemini generateContent，显式上下文、模型和响应格式 | 对连接、读取和远端协议类特定传输错误最多重试两次，保持同一模型，受请求时间限制。HTTP 状态错误、拒绝、空回复或协议不符分别处理 |
| `backends/mock.py` | 测试通过 Python 注入预置或动态响应 | 不可由项目清单选为用户后端。用于可重复状态机与故障场景测试 |

`backends/registry.py::invoke_pinned` 统一派发并核对结果。CLI 适配层还检查可见事件中的身份与强度。**本机增量**包括 Windows npm 安装的 Codex 优先通过匹配的 Node 入口启动，兼容 PowerShell 包装脚本的标准输入行为。

### 6.4 哪些信息进入下一次模型调用

| 接收者 | 默认材料与裁剪 | 潜在遗漏或混入 |
|---|---|---|
| Explorer / Synthesizer | 问题、本支记录、最近 10,000 字符笔记、直接父节点及综合来源摘要、显式关联卡片的传递依赖、额外最多 6 张全文命中卡、最多 3 条相关文献、全局最近更新的 12 条 OPEN Want | 12 条需求未按本支过滤。额外命中包含不同等级，默认卡片上下文去掉完整验证证据。必需依赖没有同样的 6 张上限 |
| Director 复审 | 问题、至多 5 条文献、各至多 16 张 L2 和 L_NEG、至多 96 条相关依赖、24 条 OPEN Want、48 个分支摘要，优先 PENDING 及近期更新 | 卡片列表不直接列 L1，分支摘要截断至 240 字符。未入摘要的发现可能无法影响本次计划 |
| Harvester | 分支状态、回收原因、最近 16,000 字符私有笔记、脚本文件名 | 在同一分支内可接触比一般跨分支消费者更多材料 |
| Critic | 候选、独立脚本、复现记录、相关卡片及必要依赖，后续可能带反例结果 | 没有作者会话。相同模型、相关前提和同一评价指标仍可能造成相关偏差 |
| Manuscript | 经审核的 L2、负面材料、选定依赖、关联图表、本地文献目录和至多 8 条线索 | 写作提示约束引用，缺少对最终每个句子的强制证据核对 |

`engine/native.py::_binding/_session` 把机器密钥、项目路径、项目 ID、分支 ID、模型组合、后端配置和明确会话 ID 绑定。校验不符时不开启旧会话，使用输入摘要、草稿和上次归档报告尾部（至多 24,000 字符）重建工作上下文。会话标识记录在检查点，本机绑定密钥保留在机器配置目录。提供方的会话历史和保存期限不受项目数据库完全控制。

## 7. 存储、恢复与错误边界

**[代码事实]** 项目目录承担便携封装。`state.sqlite` 保存运行事实，`manifest.yaml` 保存项目定义和执行配置，Markdown 兼有可读投影与有限编辑入口。模型策略还有检查点副本。不能只拿一个文件就重建整个项目。

```text
<课题>.arproj/
  manifest.yaml              课题、条件、模型策略、工具和预算
  state.sqlite               运行状态、事件、检查点、索引和关系
  .lock                      项目运行锁
  branches/<id>/
    brief.md  notes.md       分支说明与累积笔记
    draft/                   探索或综合的可写实验区
    research/<调用序号>/      report.md、files.json、普通材料副本
    scripts/  outputs/       按内容归档的探针、运行记录与输出
  branches/_director/        全局原生报告归档
  blackboard/{L1,L2,L-Neg,want_list}/
  references/                用户参考材料
  blobs/                     内容寻址的图表、矩阵等
  artifacts/literature/      检索批次
  artifacts/manuscript_*/    论文源文件、图表和可能的 PDF
```

### 7.1 数据表与一致性

```mermaid
erDiagram
    BRANCHES ||--o{ BRANCHES : parent
    BRANCHES ||--o{ BRANCH_CARDS : reads
    BLACKBOARD_CARDS ||--o{ BRANCH_CARDS : supplies
    BRANCHES o|--o{ BLACKBOARD_CARDS : originates
    BLACKBOARD_CARDS ||--o{ CARD_DEPENDENCIES : consumer
    BLACKBOARD_CARDS ||--o{ CARD_DEPENDENCIES : premise
    BRANCHES ||--o{ WANT_ITEMS : requests
    BLACKBOARD_CARDS o|--o{ WANT_ITEMS : satisfies
    BRANCHES o|--o{ BLOBS : produces
    BRANCHES {
        string id PK
        string parent_id FK
        string merged_from_json
        string status
        string niche_tag
        int ucb_visits
        float ucb_value
    }
    BLACKBOARD_CARDS {
        string id PK
        string tier
        string verification_status
        string verification_evidence_json
        string repro_script_uri
    }
    WANT_ITEMS {
        string id PK
        string requester_branch_id FK
        string status
        string satisfied_by_card_id FK
    }
```

- `storage/schema.sql` 还定义单行 `run_state`、`checkpoints(key,value)`、按序追加的 `events`、文献表、黑板和参考文献 FTS5 索引、`pending_files`。`merged_from_json` 在业务层校验，不是单独的多对多外键表。
- `storage/db.py` 启用 WAL、外键、`synchronous=NORMAL` 和 `BEGIN IMMEDIATE`。事件禁止常规 SQL 更新、删除。系统恢复依赖状态表、检查点和档案，日志本身不足以重放所有外部效果。
- `stage_write` 把待写文件按 URI 与内容放入 SQLite。事务提交后 `flush_files` 通过临时文件、刷新和替换投影，再删除完成项。下次连接会重放未完成投影。原生草稿、部分脚本、论文文件等也存在直接落盘路径，不能声称数据库和整个目录具备单一原子提交。
- 原生 CLI 的报告先于文件清单提交。Python 工具可通过独立连接先留下实验结果。分支步骤的最终事务才提交成组候选、依赖、Want、子节点和步数。中途出现私有报告或 blob 不意味着黑板已认可其结论。
- `storage/blackboard_fs.py` 检查依赖方向和环，L2 通过专用晋升入口写入，禁止覆盖已验证卡片或从 Markdown 导入新 L2。同步时从数据库修复其投影。允许导入编辑过的低等级草稿和符合规则的 OPEN 需求。草稿导入会清除原验证证据。关系类型支持 `USES/EXTENDS/REFUTES/SALVAGED_FROM`，常规候选路径根据 `depends_on` 建立默认 `USES`。
- `storage/blobs.py` 用 SHA-256 去重。`storage/capsule.py` 约束 `capsule://` 路径、校验数据库与 blob。导出在锁下同步并进行 WAL 检查点，排除锁、临时日志和 Git 元数据。导入检查单一根目录、路径、链接、大小与条目数，再从暂存位置落地。导出仍可能包含本地参考原件、研究草稿、事件和工具记录，不能当成已脱敏的公开包。

### 7.2 暂停、恢复和模型故障

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> INITIALIZING: 开始
    INITIALIZING --> RUNNING: 初始方向已提交
    INITIALIZING --> PAUSING: 请求收尾
    RUNNING --> PAUSING: 收尾或分支准入受阻
    PAUSING --> PAUSED: 保存状态或显式中断
    INITIALIZING --> PAUSED: 配额或预算门限
    RUNNING --> PAUSED: 无工作或全局门限
    RUNNING --> PAUSED_ON_ERROR: 后端或未处理错误
    INITIALIZING --> PAUSED_ON_ERROR: 初始化失败
    PAUSING --> PAUSED_ON_ERROR: 收尾期间失败
    PAUSED --> INITIALIZING: 显式恢复且未初始化
    PAUSED --> RUNNING: 显式恢复且已初始化
    PAUSED_ON_ERROR --> INITIALIZING: 修复并恢复初始化
    PAUSED_ON_ERROR --> RUNNING: 修复并恢复研究
    RUNNING --> COMPLETED: Director 复审判定完成
```

图覆盖研究主路径。写作使用额外检查点保存进入前状态。旧版曾把预算终止写成 `COMPLETED`，存在专门兼容恢复分支。

| 检查点 | 所存内容及作用 |
|---|---|
| `policy`、`original_policy` | 当前锁定组合和首次显式变更前的组合，用于校验与兼容旧结果 |
| `initialized`、`reviewed`、`elapsed`、`pause_reason` | 初始化进度、上次复审步数、累计运行秒数、暂停原因 |
| `inflight`、`next_action` | 初始化、调研或复审共用的全局步骤与待处理动作 |
| `inflight:<bid>`、`next_action:<bid>` | 独立分支快照、答案、工具历史、整理记录、笔记写入标志及恢复入口 |
| `native_session:<bid>`、`last_report:<bid>` | 原生会话绑定、上一份报告 URI 与摘要哈希 |
| `literature_state`、`literature_batch_*` | 调研游标、来源状态、已完成检索与结果 |
| `quota_*`、`manuscript_pending`、`before_paper_reason` | 额度读数、待续写作和写作前的研究状态信息 |

`Progress.check/admit` 在调用前检查停止信号、累计时间、迭代和订阅预留。Codex 根据可用标准窗口，AGY 按模型组判断。预留为 0 或 API 密钥方式时跳过相应订阅预检。启用预留时，未知读数或剩余量小于等于底线会触发 `Drain`。并行调用会同时消耗配额，预检没有预扣跨任务费用。

- **收尾。** 进入 `PAUSING` 后拒绝后续准入。已经返回的调用可保存或完成提交。还需要另一次调用的步骤可以停在中间检查点。显式中断会取消本工作台所属研究任务并等待 Worker 清理。阻塞工具可能需要先结束写文件。
- **硬错误。** 首个分支未处理异常触发 `halt`，记录错误种类、后端、模型、必要诊断和下一动作。其他活跃分支标为中断并取消对应任务，项目进入 `PAUSED_ON_ERROR`。不会自动切换提供方或降低推理强度。
- **恢复。** 显式恢复重新核对项目、策略及缓存。已保存报告可跳过重做原生研究。未返回调用、未确认工具效果或输入发生变化的工作仍可能重做。恢复写作是重新进入写作任务，不保证从上一次写作的精确 token 位置继续。
- **超时。** CLI 支持不限时、总时长、连续无活动。空闲计时只由识别的 CLI 活动事件刷新。无模式的旧配置用 900 秒推断不限时，其他自定义值推断总时长。HTTP 请求和实验有各自超时。无 CLI 时限的静默进程可以长时间占用槽位。

## 8. 文献、实验、成果与论文

### 8.1 两类检索

**[代码事实]** 集中调研和分支自己检索同时存在。前者需要有已索引的本地材料，或项目允许联网且存在可用的 Exa 配置。初始、出现新开放缺口或负面卡片、来源状态或本地文献变化时可能触发。无可用来源时跳过。不是每个分支每提交一次都启动全局调查。

`engine/literature.py` 的主要步骤如下。

1. 恢复未完成的 `survey`，或根据上次游标按事件顺序取最多 5 条新开放缺口及负面记录。收集近期检索词。`PLAN` 给出 1–3 个检索词，每词至多 180 字符。程序拒绝一批明显包含路径或地址的形式。
2. 宿主按查询顺序检索。单次集中查询取本地至多 3 段，Exa 至多 4 项，逐查询保存进度。原生 CLI 可另行搜索，宿主直接工具调用也有自己的参数。不同通道没有统一的查询去重账本。
3. 来源由检索器构造并赋来源 ID。存在片段时，再调用一次 `SYNTHESIZE`，最多 8 条发现，每条含类型、来源、引文和注释。校验要求引文在相应片段中原样出现。程序没有由此证明来源可靠、全文支持命题或注释解释正确。
4. 结果写 `artifacts/literature/` 和批次检查点。`brief` 从有限的近期批次选择线索。分支标题、假设词匹配和是否为该分支定向检索会影响排名。有发现时清除已有复审标记，影响后续调度。

本地索引支持 PDF、TeX、Markdown、TXT。pypdf 按页取文本，支持的文本格式按标题划分，每片最多 1,200 字符、重叠 160 字符。按 URI 和文件哈希识别变化，FTS5 以字面检索词和排名返回结果，部分中文无命中时再用子串查找。没有强制 OCR 或语义嵌入召回。Exa 无凭据或接口异常可以返回不可用状态及空结果，不能把“未取得结果”当作“文献不存在”。

**本机增量。** 默认 Exa 环境变量为空时，Windows 可读取用户级 DPAPI 保护的本机凭据，自定义变量名独立生效。服务端检测与实际在线检索分离。外部模型仍可能接触课题内容和资料摘录。

### 8.2 复现与独立评审

```mermaid
flowchart TD
    A["作者提出候选"] --> D{"依赖存在且合规？"}
    D -->|"否"| ERR["校验失败或项目暂停"]
    D -->|"是"| T{"目标为 L2？"}
    T -->|"否"| LOW["检查附带脚本来源或直接保存低等级候选"]
    T -->|"是"| R["解析脚本并校验来源"]
    R --> P{"复现通过且脚本哈希一致？"}
    P -->|"否或缺失"| NEG["L_NEG · INVALIDATED"]
    P -->|"是"| V["新上下文 Critic"]
    V --> X{"请求额外反例？"}
    X -->|"是"| TEST["运行反例探针并请求最终裁决"]
    TEST -->|"探针失败或重复请求"| NEG
    TEST -->|"已裁决"| C{"裁决"}
    X -->|"否"| C
    C -->|"拒绝"| NEG
    C -->|"降级"| ONE["L1 · SANDBOX_PASSED"]
    C -->|"晋升"| G["存储层复核可复现证据和依赖图"]
    G -->|"通过"| TWO["L2 · CRITIC_APPROVED"]
    V -.->|"模型调用异常"| ERR
```

`engine/runner.py::_candidates` 先核对依赖卡。目标 L2 只允许依赖 L2。`engine/critic.py::evaluate` 处理脚本和评审，`storage/blackboard_fs.py::promote_card` 再核对源分支、脚本路径、哈希、退出码、未超时、新上下文标记与通过裁决。任何一个模型均不能靠自报 `tier=L2` 获得晋升。

| 实验环境 | 实际执行方式 | 能证明和不能证明的事项 |
|---|---|---|
| Python 本地 | 临时目录写独立 `probe.py`，建立 `outputs/`。隔离解释器或冻结版子进程，限制环境、资源与普通 Python I/O。默认 120 秒、4096 MB，平台实现有差别 | 保存退出状态、截断输出、脚本哈希及成功产物。未完整复制研究草稿。Python 审计钩子为尽力约束，不能等同于强操作系统隔离 |
| Docker 可选 | 指定本机镜像、禁网、只读根、临时工作目录可写、黑板只读、限制 CPU、进程和内存，不自动切回本地 | 限制适用于该探针。不能由此推断 CLI 原生工具也在同一容器内 |
| Lean 4 | 独立源文件，拒绝若干占位语法与命令，编译时把警告当错误 | 检查给定形式化表达。表达与自然语言主张是否一致仍需判断 |
| Z3 | 以 SMT-LIB2 描述反例，求解器给出 `unsat` 才视为成功 | 受编码、前提与理论范围限制。`sat` 和 `unknown` 均不放行 |
| 反例探针 | Critic 可给出额外 Python 脚本。运行后在新上下文做第二次裁决 | 显式反例请求最多一轮。脚本运行成功本身不决定反例含义 |

Python 探针常规成功输出至多 128 个文件、合计 128 MiB，每路标准输出/错误捕获上限 65,536 字节。复现证据与输出可能独立于分支最终提交保存。当前没有要求每个退出码为零的脚本必须包含有辨别力的断言。`_reject` 也将部分运行失败、脚本缺失和反例复查未决转成失效的负面卡片。评审者应查看失败理由，不能把所有 L_NEG 解读为命题已被证伪。

### 8.3 论文生成的终点

写作由 `Runner.manuscript/_paper` 单独串行启动。论文材料来自 Critic 批准的 L2、L_NEG、二者间的依赖、这些卡片引用的图表、本地参考目录及文献线索。`engine/manuscript.py` 校验引用图表的内容哈希，复制允许的图片或 PDF。提示要求把 L2 作为正向依据，把 L_NEG 作为障碍，并检查文献。

模型可返回整份 TeX 或在目录写 `main.tex`。程序检测 Tectonic、XeLaTeX、pdfLaTeX 或托管编译器，在临时目录重新编译，排除旧的 `main.pdf`，检查输出文件。能将报错反馈给作者重试，编译不可用、源文重复或修订截止时间已到时可结束。修订循环用 `branch_timeout_seconds` 判断截止点，单次编译另受沙箱秒数限制。`MANUSCRIPT_READY` 表示产物过程返回，要另看 `compiled` 和 `pdf_uri`。程序没有强制 L2 非空、逐句核验主张、外部投稿或科学同行认可。

## 9. 证据账本、已知缺陷与误判边界

### 9.1 一个实际项目的日志

**[历史观测]** 同一项目的 SQLite 只读事件序列，时间均换算为 2026-12-22 UTC+8。选两个固定截点。H1 为序号 3641，即首次复审的 Director 调用开始。H2 为序号 3686，即之后出现的一次请求暂停。以下结果只描述这段历史，不代表发文时项目实时状态。

| 区间或事件 | 可核对的观察 | 不能据此推出的结论 |
|---|---|---|
| 6、12、286、3454 | 两次 Literature 子进程失败，一次 B-001 探索超时，一次 B-002.1 格式校验异常，均出现 `RUN_HALTED_ON_ERROR` | 这四次均不能作为科学路线失败的证据。缺少诊断时不能把子进程失败归为某一种凭据问题 |
| 截至 H1 | 39 次 `AGENT_STARTED`，其中文献 9、Director 2、Explorer 14、Organizer 14。另有 34 条 `AGENT_FINISHED` | 启动与结束不是一一对应的计费凭证，中断和仍在途会产生缺口 |
| 截至 H1 | 11 次分支步骤提交，状态均为 PENDING。累计建 32 个分支，其中 4 个根。10 条不同分支发出 43 条需求。新增 17 张 L1、13 张 L_NEG，未见 L2 晋升 | 43 条需求不等于 43 个休眠分支。也不能仅据没有 L2 断言研究没有价值 |
| 截至 H1 | 10 个不同探索分支出现 312 条原生 `web_search` 活动事件 | 其中可能含同一次操作的多次更新，不能当作独立查询数或已核实文献数 |
| 截至 H1 | 11 次成功分支整理，耗时中位数 123.843 秒，合计约 1,358.8 秒 | 多个分支并行，不能把累计时间直接当作改造后节省的墙钟时间 |
| 3613 → 3641 | 恢复后约 632 秒才调用 Director。期间续办旧调研并归档一批新调研，含预检、检索和调度 | 不是完整项目等待时长，也不是可以直接消除的净时延 |
| 截至 H2 | `PAUSED`，11 步，32 条 PENDING，43 条 OPEN。`inflight.kind=review`，下一动作是一个 Harvester 调用，尚未见该次 `DIRECTOR_REVIEW` 最终提交 | 不能把 Director 模型已返回解释为剪枝已经生效，也不能写成项目已经完成 |

复核口径如下。中位数采用排序后中间值。`duration` 是本地调用追踪器记录的秒数。开始次数按事件计，时间差用事件时间戳精确值计算。H2 的状态来自同时读取的表和检查点，不从 H1 的事件倒推。

```sql
SELECT actor_role, count(*) AS started
FROM events WHERE seq <= 3641 AND event_type = 'AGENT_STARTED'
GROUP BY actor_role;

SELECT seq, branch_id, json_extract(payload_json, '$.duration') AS seconds
FROM events
WHERE seq <= 3641 AND event_type = 'AGENT_FINISHED'
  AND actor_role = 'organizer' AND branch_id IS NOT NULL
  AND json_extract(payload_json, '$.error') IS NULL
ORDER BY seconds;
```

### 9.2 测试与诊断

**[验证记录]** 在本轮整理前的开发和打包过程，含本机增量的工作区运行过 295 项 Python 测试，独立提交导出目录运行过 287 项，均通过。两者测试集合不同。另有 TypeScript、前端生产构建、离线交互测试、打包后端双分支模型设置与恢复，以及本机版桌面启动检查。测试用例中存在模拟模型、受控替身进程与真实本地存储组合。这些结果没有测量科学发现率、长期费用、真实多提供方可靠性或目标架构收益。本轮没有重新运行科研任务。

在旧提交 `d574efe` 的隔离复现中，曾观察到旧额度查询覆盖新模型意图、失败的整理重试提前改写作者、清单投影失败时内存与检查点分歧、翻页后慢任务结束丢失显示。对应修复已进入 `72cf5d1`。这些是回归保护的来源，不应列为当前仍可稳定复现的四个缺陷。

三个已存在的测试可以帮助外部读者区分“代码能走通”和“真实科研任务达标”。

| 仓库测试 | 受控条件与断言 | 结论范围 |
|---|---|---|
| `tests/integration/test_loop.py::test_wake_synthesis_and_harvest` | 预设模型回答，执行真实本地探针。要求 4 步结束，依次出现需求、晋升、匹配、唤醒，另有回收与复审。最后有 1 张 L2、1 张负面卡和 1 张依赖该 L2 的 L1 | 验证宿主能够完成该条控制流。批评模型的判断已预设，无法从中估计误判率 |
| `tests/integration/test_parallel_tree.py::test_batch_agent_pins_route_parallel_branches_and_their_reviews` | 三条分支在同步条件下并行，一条走原生报告与整理，一条遇到死路并回收，另一条继承项目角色配置。检查调用模型、额度查询和卡片归属 | 验证模型路由与数据隔离的几个重要条件。不能保证每个外部 CLI 的全部原生子代理行为 |
| `tests/integration/test_manuscript.py::test_only_agent_supplies_source_without_compiler` | 模拟作者且禁用编译器。断言不把 L1 猜想放入材料，保留负面材料，保存作者提供的 TeX，返回未编译且 PDF 为空 | 验证输入筛选和源文件路径。没有测量文章质量或独立复现能力 |

### 9.3 尚存的结构性风险

**[实现推论]**

| 风险 | 机制 | 需要保护或观测的量 |
|---|---|---|
| 格式故障扩大 | 原生报告与整理分两次调用，Worker 的首个未处理错误可中断全项目 | 报告已存但未提交的比例、因非科研错误取消的兄弟任务数 |
| 方向责任断开 | 树边记录来源，派生子任务的父节点可进入 SOLVED，没有持续的收件人 | 关键子任务回报无人处理的时长 |
| 复审等待和信息过时 | 全局步骤需要收尾，调研与复审共用检查点，剪枝回收逐个执行 | 发现到首次决策的延迟、空闲槽位、等待原因 |
| 信号偏差 | 收益主要取决于是否有 L2，负结果价值和排除的搜索空间未独立计量 | 重复失败率、有效反例被采纳率、对验收条件的贡献 |
| 信息过多与缺失并存 | 全局 Want 主动注入，复审摘要固定截断，领域相关性依赖词项 | 未读反证、无关上下文、引用完整度 |
| 终止与可复现性不足 | 项目结束由模型判断，脚本哈希不能覆盖完整数据、工具链和隐式假设 | 终止时仍开放的关键条件、异机重放差异、论文无依据陈述 |
| 资源边界较粗 | 分支槽位不覆盖原生子代理，旧请求可能已被计费，额度查询不是资源预留 | 真实消耗与报告消耗差距、长尾时延、未知费用 |
| 旧成果缺少撤回机制 | 已晋升卡片不可覆盖，未建立贯穿所有派生主张和论文的失效协议 | 反证出现后仍被当作有效前提的引用数 |

第一部分结论是现有系统已解决许多执行与存证问题，最薄弱的环节在于把材料变成及时、范围明确、可以纠正的研究决策。

---

<a id="to-be"></a>

# 第二部分　独立设计的目标架构（To-Be）

## 10. 设计立场与候选路线

**[设计提案]** 全自主纵深科研的核心需求是在证据不完备、实验可能失败、推理成本有限的条件下，持续选择最值得澄清的不确定性，执行有区分力的测试，并允许后来证据纠正先前决定。中止、恢复或更换模型之后，仍应能回答五个问题。

1. 正在检验什么可被推翻的主张，在哪些条件下成立？
2. 当前这一步预期区分哪些解释，为什么值得消耗资源？
3. 谁需要结果，谁有权据此改变研究方向？
4. 已经知道什么，哪些只是猜测，哪些失败是工具或执行造成的？
5. 即使现在停止，还能交付哪些可以审查或独立复核的材料？

**优先顺序。** 不能虚构证据和越权执行优先于吞吐量。恢复后保持身份、证据和决策一致优先于最快重启。有效反例、排除一组解释、证明目前数据不足，都可以构成进展。增加分支数或卡片数本身不算进展。

### 10.1 三个内部候选设计

这些是同一产品的可选设计空间，均未经对照实验。

| 候选 | 运行方式 | 选择理由与代价 | 适用边界 |
|---|---|---|---|
| A · 单一事件驱动 Planner | 保留一个 Director，所有重要结果进入它的收件箱。Worker 可直接交接 | 改动少，跨方向一致性容易检查。大量并发结果会挤占同一模型上下文，规划调用可能成为串行瓶颈 | 小项目、迁移第一阶段、全局耦合极强的问题 |
| B · 分层责任与证据依赖分离 | 每个已委派的研究范围有一个可恢复的负责人。方向内自主决策，跨方向由共同上级协调 | 降低无关上下文，允许局部失败后立刻调整。需要收件、版本校验、权限和责任转移协议 | **推荐的长期默认**，适合多条并行路线、不同试验周期和共享前提 |
| C · 黑板驱动的自主认领 | 公开可领取问题与证据，Worker 按能力和收益主动认领，控制器管预算及验收 | 有利于大量可独立复现的小任务和意外复用。难保障高成本难题有人接手、失败有明确责任人，易出现重复认领 | 仅作为 B 中可选的公共验证任务池，先验证公平性与去重 |

我选择 B，同时允许一个只有全局负责人的项目自然退化为 A。不会在每个树节点永久运行一个 Planner，也不会默认让所有分支自由订阅全部内部讨论。开辟新方向需要足以改变决策的分歧和预算。一次短查询、一次参数复核通常只需工具调用。

### 10.2 四项最重要的设计贡献

这里的“贡献”指对本系统的设计判断，不主张学术首创。

- **把责任树、证据图和执行依赖分开。** 一次综合可以依赖多条路线，却只能有一个最终接收者负责决定后续。探索树形状不决定谁有权变更证据。
- **一份作者交接，多个消费视图。** 研究者留下观察、解释、失败边界及建议。宿主从同一记录产生私有档案索引、上级回报、全局事件和可选的公开候选。正常路径不需要第二个模型重新解释全部工作。
- **允许提前通知，推迟不可逆判断。** 新证据可以立即送达。剪枝、发布与项目验收必须依据仍然有效且覆盖必要前提的快照。用程序核对版本、依赖和权限。
- **把失败变成可查询的条件约束。** 记录被排除的条件组合、仍可复用的部分和重开条件。新任务若只换措辞却重复相同的实验条件，需先说明新增信息。

## 11. 目标系统拓扑和责任

**[设计提案]** 初版继续使用单机、一个项目一个运行所有者、SQLite 和项目目录。模型只产出有限动作提议。为防止并发规划者同时改写同一事实，所有影响科研状态的写入，包括实验结果登记，统一经过项目提交组件。耗时检索、推理、编译或计算在事务外进行。

```mermaid
flowchart TB
    USER["用户目标、授权与停止规则"] --> ROOT["全局 Planner"]
    ROOT -->|"委派、预算、约束"| A["方向 A 负责人"]
    ROOT -->|"委派、预算、约束"| B["方向 B 负责人"]
    A --> W1["A.1 执行者"]
    A --> W2["A.2 执行者"]
    B --> W3["B.1 执行者"]
    W1 --> CMD["授权、版本检查和命令入口"]
    W2 --> CMD
    W3 --> CMD
    A --> CMD
    B --> CMD
    ROOT --> CMD
    CMD --> WR["项目提交组件"]
    WR --> DB[("SQLite · 状态、证据索引、收件箱、待投递项")]
    WR --> OBJ["不可变实验档案"]
    DB --> DIS["任务派发与资源准入"]
    DIS --> POOL["研究、检索、实验、复核、写作执行池"]
    POOL -->|"结构化结果与证据引用"| CMD
    DB --> MSG["按责任与依赖投递事件"]
    MSG --> ROOT
    MSG --> A
    MSG --> B
    MSG --> UI["工作台与人工介入"]
    DB --> KNOW["黑板、文献库、验收视图"]
    KNOW -.->|"显式引用或按需读取"| POOL
```

图中 A、B、执行者表示逻辑身份，底部执行池承载这些身份实际申请的工作。多种角色可以共享受限的模型资源池。`提交组件`、`投递器`、`准入器` 首版都是同一服务内的程序模块，不要求另外部署服务。

### 11.1 三种关系与单一决策所有者

```mermaid
flowchart LR
    subgraph OWN["责任树"]
        R["全局负责人"] --> A["方向 A"]
        R --> B["方向 B"]
        A --> A2["任务 A.2"]
        B --> B1["任务 B.1"]
    end
    subgraph DATA["证据图"]
        E1["A.2 观测"] --> H["候选主张 H"]
        E2["B.1 对照"] --> H
        X["反例 X"] -.->|"质疑"| H
    end
    subgraph WAIT["执行依赖"]
        T1["独立复现完成"] --> F["决定能否发布 H"]
        T2["反例裁决完成"] --> F
    end
    A2 -.-> E1
    B1 -.-> E2
    H -.-> F
```

- **责任树**回答谁能派发、追加问题、改变路线或关闭任务。`owner_scope_id` 指定负责范围，`requested_by` 保留最初派单者。责任转移必须记录旧负责人、新负责人、当前版本和未决收件。已有子任务不会因父模型调用结束而失去接收者。
- **证据图**回答一条主张依赖哪些观测、文献、代码、环境和前提。上图的实线方向是证据到使用者。存储中可反向记录 `claim depends_on premise`。支持边必须无环。质疑、反驳和历史替代作为单独关系处理，不混入证明前提的拓扑排序。
- **执行依赖**回答哪个任务正在等哪些必要结果。支持“全部必要证据”“任一可替代证据”“可延后补充”三种规则。新建硬依赖前做环检测，拒绝循环等待。若所有可替代来源都失败，给负责人发不可满足事件，由其缩小目标、换方法或报告证据不足。

### 11.2 决策权限

| 决策 | 发起者 | 执行与限制 |
|---|---|---|
| 选工具、做局部实验、报告发现 | 当前执行者 | 只能在任务授权、模型锁和可用资源内执行，不能直接写正式黑板或任意指定接收者 |
| 补相同试验、另开对照、搁置子路、结束局部假设 | 方向负责人 | 仅修改所属范围。记录替代方案、依据、消耗上界、重开条件。已完成证据保留 |
| 改方向之间的优先级、调拨预算、裁决共享假设冲突 | 最近共同上级，必要时全局 Planner | 只能在用户总授权内调整。影响范围超出本级时上报，不得擅自增加总预算 |
| 升级证据、标记争议、撤回可用性 | 独立复核角色提出，验证程序执行 | 基于特定版本证据。作者没有自我晋升权。争议保留历史，不原地重写 |
| 更换模型、开启新数据外发范围、放宽硬限制 | 用户或预先明确授权的策略 | 默认只接受用户明确操作。模型可申请，不能自行修改策略 |
| 结束课题和出具成果 | 全局 Planner 提案、验收程序核对 | 验收支持、依赖有效、重大反证已处置、预算结算完成后才可宣布相应终态。稿件和对外发布另行授权 |

负责人是一段可恢复的职责和状态。A.2 首次分叉时，可为其创建受限子范围，由原研究者在新决策上下文中承担负责人职责。只有跨尝试记忆、下级任务数或局部决策复杂度值得单独规划时才创建该范围。深度、活跃负责人数和范围预算分别受限。对同一范围同一时刻至多运行一个改变计划的决策调用。

## 12. 作者直接交接与失败记忆

**[设计提案]** 新任务开始前明确 `question`、`hypothesis_version`、`what_would_change_the_decision`、必要证据、允许工具、截止与资源上界。研究者可自由选择方法，最终交回简短机器可读的结果及可选长报告。对于无法预先规定指标的理论任务，可将“构造反例或给出适用边界”作为可判定的本次目标。

### 12.1 最小交接对象

以下为受理后保存的示例对象。宿主补齐身份、权限、模型来源、序号和档案 ID。作者只提交 `result` 及任务中获得授权的产物引用，不可自填权威字段。

```json
{
  "schema": "research-result/v1",
  "task_id": "T-A2",
  "attempt_id": "T-A2-03",
  "owner_scope_id": "S-A",
  "hypothesis_ref": "H-peak@2",
  "input_snapshot": "snapshot-81",
  "policy_version": 7,
  "author_call_id": "call-124",
  "result": {
    "outcome": "inconclusive",
    "attempted": "固定水平位置，仅比较单高度峰值",
    "observations": ["两组不同参数在该高度产生相同峰值"],
    "interpretation": "现有观测不能唯一确定深度",
    "scope": "给定简化正演式、已扣除背景且源强未知",
    "failure_class": "non_identifiable_measurement",
    "artifacts": ["evidence-212", "evidence-213"],
    "uncertainties": ["多高度观测在噪声下是否稳定"],
    "suggested_action": "在相同源强下增加第二高度，比较误差区间",
    "requests": [],
    "candidate_claims": ["claim-peak-ambiguous@1"]
  }
}
```

此例对“能否定位”给出未决结果，同时为“单高度不唯一”提交可验证的负面主张。任务结果和被验证主张的极性彼此独立。档案索引另存文件摘要、输入版本、运行环境、可见范围及复现实验参数。

### 12.2 从作者到负责人

```mermaid
sequenceDiagram
    participant W as 执行者 A.2
    participant G as 结果入口
    participant S as 持久存储
    participant A as A 的负责人
    participant R as 全局 Planner
    participant V as 验证执行者
    W->>G: submit_result，提交观察和档案引用
    G->>S: 保存原始材料，校验完整性
    alt 字段缺失或引用无效
        G->>S: 标记需要补充，保留可用材料
        G-->>W: 只请求缺失字段
    else 身份与版本有效
        G->>S: 事务写回结果、候选、接收者与待投递事件
        G-->>W: 返回已提交的结果 ID
        par 局部决策
            S-->>A: 子任务回报到达
            A->>G: 建议复试、拆分、等待或停止
        and 全局可见
            S-->>R: 方向状态、依赖影响与证据索引
        and 独立验证
            S-->>V: 验证候选及其前提
            V->>G: 复核记录或争议
        end
    end
```

默认使用结构化返回、明确的结束工具或工作区结果文件，按适配器能力选择。长文、图和脚本保留在档案中。缺项优先用程序校验后由原作者补全，设定补交次数与成本上界。只在旧检查点、无结构化能力或显式要求时提供独立提取服务。提取结果保留原文位置，无法确定的字段标为未知。作者和提取者不能混记。

### 12.3 失败分类直接影响后续动作

| 失败或观察 | 证据处理 | 默认后续 |
|---|---|---|
| 在给定范围内找到可复核反例 | 生成反例候选，说明能推翻哪条命题及其量词 | 优先复核，通知相关负责人。复核前不得自动撤回全部同主题结论 |
| 方法未成功、样本不足、参数不可辨识 | 保存试验条件、观测与残余不确定性 | 改条件、补测或重新设计。允许单独验证“此条件不足”的结论 |
| 实现错误、依赖缺失、环境或设备故障 | 记录工程失败及环境指纹，不生成科学否定 | 有界修复或重新调度，经确认后重试 |
| 模型输出格式不完整 | 原文与已有档案先持久化 | 局部补交，不能凭缺字段重做整个昂贵实验 |
| 额度、鉴权、模型锁冲突、数据授权异常 | 记录控制层原因，阻止无授权派发 | 默认保持现有严格暂停策略。不自动换后端或放宽授权 |
| 外部调用结果不明、用户中断、版本过期 | 保留迟到结果和费用状态，不将其立即用于当前决策 | 对账、请求重新评估，必要时需要人工确认 |

失败记忆以“命题版本、假设集合、数据和环境版本、方法、终止条件”为键，记录什么改变后值得再试。自动去重只针对相同可验证条件。语义相似只提供提示，以免提前排除真正的新方法。

## 13. 实时规划、并发决策与可靠投递

**[设计提案]** “实时”分三段计量。`t_recorded` 是可信阶段结果被持久化的时刻，`t_visible` 是接收范围的收件或摘要视图可读取的时刻，`t_decided` 是新动作通过校验的时刻。对仅有最终文本的后端，第一段受真实工具回传能力限制。推理中尚未外显的发现不属于已观测事件。

### 13.1 事件种类与触发规则

| 类别 | 示例 | 持久化和唤醒 |
|---|---|---|
| 运行遥测 | 命令开始、阶段文本、心跳、使用量 | 供页面和看门狗使用，按任务合并，不放进每个 Planner 的提示 |
| 局部结果 | `FindingReported`、`AttemptFinished`、`EvidenceRequested` | 上级定向收件，全局视图立即更新计数和可查索引。普通事件可以合并处理 |
| 依赖变化 | `EvidenceReady`、`PremiseChallenged`、`DependencyFailed` | 只送相关消费者。影响关键验收的反例同时送全局，优先于普通扩展 |
| 控制信号 | 暂停、撤销授权、配额底线、租约失效、策略版本更新 | 宿主立即更新准入状态，无须等待模型解释 |
| 验收信号 | 必要条件齐备、重大争议未解、预算不足 | 提交带证据版本的终止或缩小范围建议，进入独立验收 |

每份真实事件记录 `event_id, seq, project_id, kind, scope_id, task_id, attempt_id, object_version, causation_id, occurred_at, payload_ref, visibility`。序号用于项目内排序，因果 ID 指明触发来源。接收者由权限和当前订阅规则计算。不同消费者可以收到不同裁剪视图，不能靠猜测事件 ID 获取原始材料。

**规划者的调用策略。** 空闲时收到高优先级事件即可调度一次。忙时将新消息持久化，在下一次模型请求前或本轮返回后补读。若本轮决定已经过期，Runner 拒绝应用并提供变化摘要。普通进展只合并，不因每个 Token 新建规划调用。暂停时继续接收允许落盘的结果，恢复前不派新活。不支持运行中注入消息的 CLI 只能在安全边界应用指令，不能承诺即时改变正在执行的远端推理。

### 13.2 持久数据与幂等性

以下是建议的逻辑表，展示身份、唯一约束和用途，非现有 SQL。每个表位于对应课题的数据库内。

```text
scopes(scope_id PK, parent_scope_id, owner_id, version, mandate_ref, status)
tasks(task_id PK, owner_scope_id, requested_by, hypothesis_ref,
      state, version, priority, input_snapshot, completion_rule, budget_id)
attempts(attempt_id PK, task_id, attempt_no, status, lease_epoch,
         deadline, policy_version, pin, submitted_at, provider_request_id)
         UNIQUE(task_id, attempt_no)
results(result_id PK, attempt_id, submission_id, payload_hash,
        artifact_set, outcome, accepted_as, created_seq)
        UNIQUE(attempt_id, submission_id)
artifacts(artifact_id PK, digest, kind, uri, visibility, availability, provenance)
claims(claim_id, revision, statement, scope_ref, polarity, grade, validity)
       PRIMARY KEY(claim_id, revision)
evidence_edges(subject_ref, relation, object_ref, source_event_id)
task_dependencies(task_id, required_ref, predicate, mode, status)
subscriptions(scope_id, subject_ref, event_filter, permission_ref)
inbox(recipient_id, event_id, seq, state, delivered_at, decision_id)
      PRIMARY KEY(recipient_id, event_id)
outbox(event_id, recipient_id, delivery_state, retry_at, attempts)
       PRIMARY KEY(event_id, recipient_id)
decisions(decision_id PK, owner_scope_id, basis_versions, read_events,
          action, reason, stop_rule, idempotency_key UNIQUE)
reservations(reservation_id PK, attempt_id, pool_id, reserved, settled, state)
```

复用原有 `events.seq` 和文件投影机制，增加业务事件版本。每个收件人保留独立确认记录。若优先处理新到的紧急事件，不能简单把游标跳到最大序号，否则前面未读消息会消失。可用逐项确认配合连续已处理前缀压缩旧记录。

```text
accept_result(envelope):
    verify identity, scope, allowed artifact paths, schema and digests
    stage immutable objects, or mark incomplete material as private
    begin short transaction
        if same (attempt_id, submission_id) exists:
            same payload_hash → return original receipt
            different hash → record conflict and quarantine
        compare attempt lease_epoch, task version and cancellation state
        if stale:
            archive as late evidence, emit LateResultRecorded
            do not change current task or dispatch children
        else:
            persist result, provisional claim references and task transition
            append events and local inbox entries, create outbox records as needed
            settle known usage, retain unknown charges for reconciliation
    commit
    signal scheduler and eligible recipients
```

大文件先写临时对象，算摘要、校验并以不可变名称入库。数据库只引用已可用对象，未完成投影显式标记为待补。失败后允许存在尚未被引用的对象，延迟清理并尊重保留期。收件箱作为本地可靠来源，内存唤醒只用于降低时延。外部投递按至少一次设计，消费者按事件 ID 去重。不能承诺外部模型请求、付款或物理实验天然只发生一次。

### 13.3 两份先后到达、决策相互重叠的报告

```mermaid
sequenceDiagram
    participant A as 方向 A
    participant R as 项目提交组件
    participant P as 全局 Planner
    participant B as 方向 B
    A->>R: 提交 E41，支持 H 第 2 版
    R-->>P: 摘要更新，H 当前版本为 2
    P->>P: 考虑将 H 用作下一阶段前提
    B->>R: 提交 E42，发现影响 H 的反例
    R->>R: 标记 H 争议并推进相关版本
    R-->>A: 通知相关依赖方
    P->>R: 提交基于旧版本的计划
    R-->>P: 拒绝受影响动作，返回差异 E42
    P->>R: 创建独立复核任务，保留无关工作
    R-->>B: 确认复核已派发
```

Planner 动作必须携带 `decision_id`、作用范围、读过的对象版本、涉及的任务、预算与理由。提交时仅校验受影响的对象和依赖集。B 无关的日志更新不会使 A 的复试计划过期。若要关闭一个方向，还必须复核该范围的未处理关键事件、活跃子任务和未清偿预算，防止在读取快照后新增的子任务被遗漏。单次提交中的相互依赖动作应一起通过或拒绝。

## 14. 上下文边界、长期记忆与知识流转

**[设计提案]** 默认按明确依赖分发，临时需要更多信息时按权限查询。首版不用训练专用记忆模型，也不要求引入向量库。长期事实以稳定记录和证据引用为准，模型会话仅用于保持工作连续性。

| 存储层 | 内容、可见范围 | 更新策略 |
|---|---|---|
| 尝试私有档案 | 原始输出、草稿、脚本、工具日志、输入与环境清单。限本尝试和有明确权限的复核者 | 关键材料不可变，新尝试另存。可清理无引用临时文件 |
| 方向记忆 | 局部目标、已试方法、失败条件、待检验差异、直接下级回报 | 负责人提交增量。摘要携带原记录序号、生成版本与遗漏标志 |
| 共享候选 | 可复用线索、负面观察、待复核结论，限制适用范围和读者 | 标明不确定性及来源，默认不能成为已验收前提 |
| 验证知识 | 版本化主张、证据包、评审决定、反证与撤回关系 | 原始版本不可覆盖，可用状态通过新事件变化 |
| 全局规划视图 | 各方向目标与状态、重大变化、预算、验收缺口和冲突 | 由结构化数据投影，按需调取证据。默认不携带分支全部对话 |

### 14.1 上下文装配与回忆

令每次调用可用输入空间为后端可用上下文减去预留输出、工具定义与安全余量。首先放入不可丢失的约束，再按证据预算选择材料。

```text
必需 = 当前任务与禁止事项 + 已声明前提的版本和状态
     + 当前范围的关键反证 + 本次要回答的交接问题
增量 = 尚未采纳的直接回报 + 阻塞项的最新证据
可选 = 本方向失败摘要 + 相关公开资料 + 可复用先例
若必需内容超出预算，缩小任务或显式拆分证据集
若可选内容超出预算，保留可回查的 ID，记录裁剪原因
```

`recall(ref, purpose, max_bytes)` 只在权限允许的记录中查指定证据，返回匹配片段与来源指针。跨分支综合任务默认读取共享摘要和明确授权的产物。读取未公开档案需要相应授权。权限需在服务端、工具入口和工作目录隔离三处一致执行，只在提示词中声明权限不足以隔离。

长会话达到上下文阈值或与当前策略不兼容时，归档当前任务和未决事项，用新的工作包重建。失败摘要应保留反例、适用边界、证据 ID 和被否定的量词。不得只保存支持当前计划的材料。过期文献和已撤回前提保留历史，但从默认可用集合中排除。

### 14.2 证据升级、争议和撤回

```mermaid
stateDiagram-v2
    [*] --> Proposed
    Proposed --> Checking: 接受候选
    Checking --> Qualified: 复核通过且范围充分
    Checking --> Limited: 仅有局部证据
    Checking --> Unresolved: 工具或证据不充分
    Checking --> Refuted: 反证有效
    Qualified --> Contested: 出现针对性反例
    Contested --> Qualified: 独立复核解除争议
    Contested --> Withdrawn: 证据推翻原版本
    Limited --> Checking: 新证据到达
    Unresolved --> Checking: 条件修复
    Withdrawn --> [*]
    Refuted --> [*]
```

图描述同一主张版本的**可用性**。主张极性、验证等级、当前可用性和执行成功分别记录。负面命题也能被严格验证。例如“在条件集 S 下存在二义性”可以具备高质量证据，同时使“在 S 下唯一”不可用。两条主张不能只靠一个正负标签表达。

每个新反例先记录为质疑。对明确涉及同一假设与范围的关键质疑，先冻结相关晋升和最终发布，独立复核后再恢复、限缩范围或撤回。依赖图逆向找出受影响的派生卡、计划和论文段落，标成待复核。历史版本和旧稿保留，后续修订生成新版本。范围重叠无法判断时保留争议并升级给负责人，不能自动全局淘汰一个方法。

## 15. 按需文献检索与自主工具使用

**[设计提案]** 文献工作保留专业能力，把固定启动时机改成显式请求。Global Planner 可提前申请全景综述，但只有确实依赖综述的工作才等待。不能联网时仍可使用授权的本地材料。

```mermaid
flowchart TD
    Q["研究者提出一个具体问题"] --> AUTH["检查外发范围、工具和余额"]
    AUTH --> HIT{"有权限且缓存仍适用？"}
    HIT -->|"有"| READ["返回来源片段及有效期"]
    HIT -->|"无"| SIZE{"是否需要多步调查？"}
    SIZE -->|"一次查证"| DIRECT["本支直接查本地索引或获准网络来源"]
    SIZE -->|"多来源或反例搜索"| JOB["创建检索任务并返回任务 ID"]
    JOB --> BG["隔离检索上下文"]
    JOB --> CONT["本支继续不依赖答案的工作"]
    BG --> SRC["来源、引文、条件、未决点"]
    DIRECT --> SRC
    READ --> SRC
    SRC --> CHECK["程序核对来源与引用位置"]
    CHECK --> DELIVER["通知请求方及获准订阅者"]
    DELIVER --> NEED{"是否满足该项依赖？"}
    NEED -->|"只需事实线索"| NEXT["重评本支下一步"]
    NEED -->|"需要实验或形式验证"| PROBE["排入验证队列"]
```

短任务可以直接使用 `search_local`、`search_public`、`read_source`。长任务用 `request_search` 创建一项单独计费、持久化和可取消的任务。输入至少包含要区分的命题、已查事实、排除路径、需要支持还是寻找反证、许可来源、截止条件与预算。输出包含来源 ID、原始位置、检索时间、摘录、支持范围、矛盾证据和未覆盖问题。私有摘要不直接用作外部查询。

**结果复用。** 用项目、权限范围、来源集合、规范化查询、限定条件、本地索引版本和时效要求构造复用键。相同在途请求共享执行，保留各自订阅者和预算归属。单方取消只撤销该方订阅。缓存命中保留原查询时间，用户要求最新材料或索引变化时重查。相似查询只能推荐复用，不能自动合并不同适用条件。来源不可达、无命中和结论为否分别记录。

**研究途中如何主动交付。** 为可交互后端提供受限的 `report_finding`、`request_search`、`submit_result`、`recall` 与 `check_updates`。也可由宿主收取写完并原子发布的版本化结果文件。无此能力的 CLI 只保证在本次结束或下个工具交互点收件，明确标注最大可见粒度。不能从一般进度文本推断研究结论。需要独立追踪的子研究必须经宿主注册，原生子代理只做本次授权内的局部工作。

## 16. 资源管理、调度与长期自主运行

**[设计提案]** 首版用两级资源限制。机器级控制并发、模型账户组、CPU、内存和网络请求。项目级控制课题总额度、方向预算和每次尝试上界。所有实际执行者都需要准入凭证，优先安排可解除关键依赖的复核，防止派出大量探索任务后没有资源确认结果。

### 16.1 如何决定下一项工作

1. 过滤所有硬约束。包括暂停、授权、依据版本、硬依赖、重复任务、模型可用性、预算及执行环境。
2. 为已到期的收件处理、验证和必要收尾留资源。验证和决策任务也要消耗预算。没有可验证的交接容量时，对新方向施加背压。
3. 从具备执行资格的方向中进行加权公平选择。权重由明确的用户目标和已批准计划给出。等待过久的方向逐渐获得优先级，防止长任务和冷门路线永久饥饿。
4. 在方向内比较对验收条件的贡献、区分竞争解释的能力、解除阻塞的数量、失败重复风险和预计成本。初期采用可解释的分级排序，沿用当前 UCB 作为同等候选的探索排序。不能用模型自报置信度直接兑换资源。
5. 每次派发记录选中与暂缓理由、资源预留和下次复查条件。对跨方向竞争同一检索额度的任务，在明确的决策窗口内按优先级与公平性分配，不能长期由最快返回者独占。

**[待验证]** 单纯用 L2 数量当收益可能低估有效反证。建议分别记录经复核解决的验收项、经核实排除的错误假设和实际解除的关键依赖。试运行中先展示这些量，比较对后续有效决策的预测力，再决定是否合并评分。不给未经核实的“重大突破”自动加权。

### 16.2 预算示例与硬边界

下表只演示一台允许并发 8 个宿主模型请求的机器。这个限制属于新设计，与现有的 8 个分支槽位不同。

| 用途 | 示例策略 | 空闲与紧张时的行为 |
|---|---|---|
| 研究和综合 | 通常 5 个请求 | 可借用空闲份额，借用到下次合法边界归还。不能强抢已经计费的请求 |
| 规划和消息处理 | 预留 1 个 | 避免所有槽位都在等待上级答复。纯程序投递无须模型槽位 |
| 证据验证 | 预留 1 个 | 若有关键验证积压，优先于低价值新分叉 |
| 长检索 | 预留 1 个 | 本地 FTS 查询不消耗模型槽位，网络检索和模型归纳分别计量 |

CPU 探针和外部编译器有独立资源池。等待检索或上级决策时释放计算槽，保留任务与证据。若同一提供方的实际额度只够两次请求，机器还有余量也不能越过账户组限制。规划、整理兼容路径、检索摘要、复核、重试、论文均入账。

```text
可派发余额 = 授权上限 - 已结算消耗 - 未结算预留 - 恢复与关闭保留量
准入条件 = 所有适用资源维度满足约束，并且策略版本未变
派发前 = 在一个短事务里预留、写尝试号、锁定模型、登记租约
完成后 = 按可得用量结算并释放余量
未知费用 = 保留不确定预留，直到对账、到达保守上限或人工处置
```

不同单位分账，不能把订阅剩余百分比、Token、货币和 GPU 秒直接相加。若后端只返回大致比例，系统只能做保守准入。需要严格费用上限时，只接受有可执行硬上界的适配器和工具配置。无法计量或约束的原生委派应在该模式禁用。机器级额度器首版可由同一服务内统一持有，独立 CLI 若不接入同一额度器，则只能给出各自上界，不能宣传全机上界。

### 16.3 任务状态、租约与恢复

```mermaid
stateDiagram-v2
    [*] --> Ready
    Ready --> Leased: 原子预留与租约
    Leased --> Running: 启动确认
    Running --> Waiting: 发出硬依赖请求
    Waiting --> Ready: 条件满足
    Running --> Reported: 作者提交
    Reported --> Closed: 负责人确认处置
    Reported --> Ready: 新尝试获批
    Running --> Uncertain: 失联或效果不明
    Leased --> Uncertain: 启动状态无法确认
    Uncertain --> Reported: 找回并核对结果
    Uncertain --> Ready: 确认重做安全
    Running --> CancelRequested: 有权撤销
    CancelRequested --> Cancelled: 确认结束并结算
    CancelRequested --> Uncertain: 无法确认
    Cancelled --> [*]
    Closed --> [*]
```

任务是可跨多次尝试存在的逻辑对象。每次回到就绪后再派发时创建新 `attempt_id`，历史尝试只追加记录。租约带单调递增的 `lease_epoch`。租约过期首先进入“结果未知”，旧执行者不能再改变当前任务状态。若外部系统支持幂等请求或按请求 ID 查询，优先取回结果。昂贵或不可逆副作用在结果不明时不得自动重发。

**重启顺序。** 先取得项目所有权与新运行代次，核对清单、授权和不可变对象。随后重放待投影文件，重建未确认收件和依赖索引。核对未清算费用与仍可能存活的外部执行，再恢复可派发队列。用户暂停和硬错误是持久控制状态，重启不能绕过。自动重启只对用户授权的无人值守模式开放。

**长期运行的限制。** 设定每方向最大重复次数、可同时打开的假设数、最长无可验证进展时段、存储上界与复核频率。巡检只检查活性和一致性，通常不调用 LLM。若连续多轮没有新证据，先检查任务是否重复、评价标准是否失效、依赖是否成环。可缩小主张、请求新观测、保留可复现实验包后停止。不得为了维持运行而持续扩树。

### 16.4 暂停和故障域

暂停项目后禁止新模型准入，允许现有授权范围内的结果落盘。新设计中增加单任务取消、追加提示与按方向暂停。尚未开始的动作可撤销，在途操作记录撤销请求并等确认。没有单独取消能力的提供方需明确显示“已请求，尚未确认”。

科学反例只影响相关主张。普通工具故障先限定在当前尝试。严重的存储不一致、项目身份冲突、权限违反和明确违反模型锁定触发项目级保护。未经用户重新定义规则，当前 `halt_on_error=true` 仍约束真实的模型后端错误。若未来要按账户组冻结，需要单独设计策略版本与授权流程，不能在迁移时静默改变。

## 17. 研究质量、证据链与最终交付

**[设计提案]** 每个拟验证主张必须先标注论断类型、范围、可接受的检验和潜在反例。复现检查、独立评审和项目验收处理三种不同问题。

| 论断 | 最低证据形态建议 | 不应自动推导 |
|---|---|---|
| 数值现象 | 固定输入、环境、种子策略、原始输出、误差与必要的重复试验 | 有限样本证明任意条件下成立 |
| 算法优于基线 | 明确基线、预算、数据划分、指标及不确定性，独立评估数据 | 在搜索期间反复使用同一验证集仍能代表泛化能力 |
| 解析或形式化结论 | 定义、前提、可复核推导和适用边界，必要时形式化检查 | 数值脚本运行成功即证明普遍命题 |
| 反例与负面结论 | 被否定命题的量词、可复现见证、条件与实现检查 | 某次求解失败等于原命题为假 |
| 文献事实 | 来源、版本、章节或页码、原文片段、解释及反面证据 | 检索摘要等于独立复现或原创结果 |

作者提交候选时固定证据包，记录输入数据哈希、代码、执行环境或镜像标识、依赖版本、硬件摘要、命令规范、种子、终止条件和产物索引。历史实验若缺字段，明确标注缺失。独立执行者从干净环境复跑，Critic 检查论断范围、竞争解释、统计方法与反例。必要时可申请不同模型或第二评审，需满足用户模型策略。使用同一个模型的两个会话只能宣称上下文分离。

### 17.1 验收契约和停止条件

建项时把用户目标分解为带稳定 ID 的保真条件。不能量化的原创性、解释充分性和现实有效性可声明为需要人工判断。Planner 有权建议修订，不能自行降低指标来完成任务。目标变更需新版本及显式授权。

```text
验收条目 = (用户原文, 版本, 需要的证据类型, 判定规则,
           必要输入, 排除条件, 关联主张版本, 检查结果, 未决争议)
可以宣布目标满足 =
    所有必需条目均有有效支持
    且所有被依赖证据仍可用
    且没有未裁决的关键反证
    且活动任务和未结费用已有处置方案
    且要求人工判断的条目已获确认
```

建议分别输出“目标已满足”“限定条件下有结果”“原假设在给定范围被否定”“证据不足”“预算或权限受限”“用户停止”。项目可以有价值地结束而没有正向突破。写作读取固定的验收快照。每项主要论断指向主张版本和证据，每个图表指向原始数据与生成脚本。发布前检查是否有新质疑、撤回或过期来源。产出包括研究报告、反例与局限、复现清单、开放问题和可选 TeX/PDF。系统没有自主向外部提交论文的默认授权。

## 18. 设计来源与独立判断

**[外部依据]** 以下只说明本方案借鉴的机制及其证据边界。工程文章、公开源码、会议论文和预印本的证据强度不同。未将其他系统的性能数字转写为 AutoResearch 的成绩。

| 来源与时间 | 直接启发 | 我在本系统中的取舍 |
|---|---|---|
| Cursor 工程记录，[Towards self-driving codebases](https://cursor.com/blog/self-driving-codebases)，2026-02 | 递归规划、Worker 在独立工作区完成任务后向派单者交接 | 采用责任范围与逐级反馈。科研上保留主张版本和独立验证，不能用代码任务完成代替科学验收 |
| [AIRA₂: Overcoming Bottlenecks in AI Research Agents](https://arxiv.org/abs/2603.26499)，2026-03，预印本 | 异步工作池和分离的实验评价 | 复用动态补位思想。只在存在可比较的评价规则时做候选排序，避免用单个标量跨学科比较 |
| [SearchSwarm](https://arxiv.org/abs/2606.09730)，2026-06，预印本 | 用明确任务说明和有出处的简报隔离委派上下文 | 将为什么要查、已排除什么、要交付哪些来源写入任务说明，不要求复现其训练方法 |
| [DAGent](https://arxiv.org/abs/2609.39154)，2026-09，12 月修订，预印本 | 根据已有证据渐进扩图，传递依赖摘要，按需召回。[直接依赖摘要实现](https://github.com/hanwenliu6825/DAGent/blob/d44110922f5a87ff554f45299b5bb1e7e6a0c63c/agents/dagent.py#L326-L342) | 采用受权限约束的摘要与回查。按实际必要证据等待，不要求所有并行节点组成同一批次 |
| [The Scheduler Is a Hidden Retriever](https://arxiv.org/abs/2610.26310)，2026-10，预印本 | 相同证据的到达次序可能改变后续搜索内容 | 关键检索要有明确所有权和公平分配，验收需考虑迟到反证。固定计划下的分析不直接覆盖动态科研树 |
| [Async-RBench](https://arxiv.org/abs/2610.32429)，2026-10，预印本 | 在任务状态变化、重复到达和子任务失败时测试系统响应 | 设计事件顺序置换和重复投递测试。该基准报告的九个受测 Agent 平均成功率在异步和批量协议下分别为 26.0% 与 29.7%，不能据此认定异步必然更优 |
| LangChain 工程实践，[Agents Are Going Async](https://www.langchain.com/blog/agents-are-going-async)，2026-11 | 空闲父级可被唤醒，忙时在下一调用边界读取更新。[唤醒实现](https://github.com/langchain-ai/deepagents/blob/189ccb850c82c66cf11f2f3e5c781bbe3ac25f6b/libs/deepagents/deepagents/middleware/async_subagents.py#L714-L747) · [调用边界实现](https://github.com/langchain-ai/deepagents/blob/189ccb850c82c66cf11f2f3e5c781bbe3ac25f6b/libs/deepagents/deepagents/middleware/async_subagents.py#L1708-L1729) | 在本地 SQLite 中实现可恢复收件，保留暂停与审批，兼容只能返回最终文本的后端 |
| [YouRA: A Persistent-State Architecture for Evidence-Traceable Autonomous Research Agents](https://aclanthology.org/2026.aacl-short.26.pdf)，AACL-IJCNLP 2026，[代码](https://github.com/PrayPrey/Your-Research-Agent) | 将假设、证据、关卡、失败经验外置，通过独立控制选择修复或重设范围 | 把失败条件和重开条件编入任务历史，扩展为可局部撤回的依赖图 |
| [From Delegation to Coordination](https://arxiv.org/abs/2611.17041)，2026-11，预印本 | 在直接检索与隔离委派间动态选择，核对局部证据和最终结论 | 将检索变成具有预算、时效和权限的任务，将重要证据复核和一般检索分级 |

**[设计提案]** 我保留全局规划权，但限制它修改局部事实的权限。允许中央观察、局部决策和独立证据复核并存。这里最关键的设计取舍是让“谁有权决策”和“谁的证据相关”使用两套不同关系，并用第三套执行依赖决定何时等待。仅靠更强的总结提示词无法提供这个保证。

## 19. 未解决的问题与可否证假设

**[待验证]** 本文没有目标架构的生产数据。每项预测都应允许失败。

| 假设 | 应观察到什么 | 什么结果会推翻或约束它 |
|---|---|---|
| 作者直报能够降低交接成本 | 每个可用交接的总调用数和首次可决策时延下降 | 补交率、漏掉重要反证的比例和作者额外输入成本抵消收益。此时保留复杂任务的独立整理 |
| 分层责任比单一 Planner 更适合纵深研究 | 在相同预算下，局部任务的处置更快，关键冲突没有增加 | 多级摘要使全局负责人遗漏否定证据，或同一决策反复上报。此时合并层级 |
| 按需检索能改善时效性 | 减少等待无关文献的时间，关键问题获得相关证据的时间下降 | 多分支重复检索、选择性寻找支持性证据、漏掉共同先验。此时增加明确的综述任务与反证检查 |
| 显式失败记忆能减少无效重复 | 相同失败条件下重做率下降，重要反例跨步骤保留 | 错误归类使有效的新变体被误杀。相似度去重应降为建议 |
| 事件驱动能提高决策质量 | 同样证据集合在不同送达顺序下仍满足必要约束，局部决策时延下降 | 系统过度响应最先到达的证据，过期命令或计划反复回滚。应扩大局部决策窗口 |
| 更多验证能够减少无依据主张 | 在独立复核下，错误通过率与论文无依据陈述下降 | 相同模型产生相关偏差，额外评审只提高一致性而不提高正确性。应引入异构方法或人工抽检 |

仍未解决的基础问题包括如何衡量“值得继续研究”、如何验证跨领域的自然语言论断、如何在长期任务中识别评价指标被优化过度、如何防止罕见但重要的反例被摘要丢弃，以及如何对闭源后端的真实模型身份、完整成本与内部委派做强保证。没有可重复的外部测量或人工判断时，系统必须允许给出“证据不足”。

---

<a id="evolution"></a>

# 第三部分　架构演进

## 20. 组件变化、代价与风险

**[设计提案]** 难度为工程相对判断。“低”指可独立追加的接口或视图，“中”涉及多模块契约和恢复路径，“高”涉及持久状态机、多并发主体或验证语义。收益均为预期，尚无上线效果数据。

| 现有组件或行为 | 演进动作 | 动机与预期收益 | 新成本与风险 | 难度 |
|---|---|---|---|---|
| 本地课题目录、SQLite、文件投影 | 保留并扩展版本和迁移记录 | 延续便携性和低部署成本 | 状态表增多，事件与对象清理更复杂 | 中 |
| Runner 直接组织全流程 | 保留项目运行锁，拆为命令校验、提交、准入、派发和投递 | 统一生效点，减少跨任务竞争 | 写入拥塞、队列恢复、双重记账 | 高 |
| 现有异步分支池 | 保留动态补位，增加跨类型、跨账户资源限制 | 预留决策、验证和检索能力 | 需要处理公平性、空闲借用与不透明费用 | 高 |
| 阶段性 Director | 重新定义为全局 Planner，周期复审只作兜底 | 提前响应重大反证、预算和依赖变化 | 事件风暴、过度规划、陈旧命令 | 高 |
| 纯父子谱系 | 新增可恢复的方向负责人和收件箱 | 子任务结束后有人决定下一步 | 层级过多、责任转移失败 | 高 |
| Explorer 与 Synthesizer | 保留研究能力，增加任务说明、显式交接及定向依赖 | 减少重复解释，能记录新旧尝试差异 | 后端契约不一致、模型过早承诺结论 | 中 |
| 强制 Organizer | 从新任务常规路径删除，保留旧报告兼容与受限修复 | 降低重复推理和辅助错误影响 | 作者可能遗漏结构化字段，需补交与抽检 | 中 |
| 每次死路或剪枝必经回收 | 改为先保存失败记录，另按价值申请 Harvester | 让局部结束与长回收分离 | 可能漏掉有价值的副产物 | 中 |
| 全局集中调研 | 移除常规全局前置等待，保留显式综述与旧步骤恢复 | 搜索贴近具体问题，释放无关任务 | 网络调用增多、来源冲突、凭据和资料边界 | 高 |
| 全局最新 Want 注入 | 改成定向订阅、公共检索与明确硬依赖 | 降低无关上下文，区分线索与真正阻塞 | 漏掉意外关联，需要周期性广域回顾 | 中 |
| 仅按 L2 晋升计量 UCB 收益 | 保留为基线，增加反证与依赖解除指标 | 让有信息价值的失败得到认可 | 指标容易被操纵，需要经过复核 | 中 |
| Critic、沙箱与形式工具 | 保留独立验证，增加证据包、环境记录和争议处理 | 可判别工程故障与科学反例 | 存储、复跑和异构评审成本提高 | 高 |
| 黑板等级与依赖 | 增加主张修订、有效性、撤回与反向索引 | 历史保留且能阻止过期结论继续传播 | 受影响对象多，需防止误撤和遗漏 | 高 |
| 模型策略及作者来源 | 保留三层优先级，新增策略版本、执行快照和提取者标识 | 异步返回仍可追溯具体作者 | 旧记录归属不全、在途版本变化 | 中 |
| 项目级暂停和检查点 | 保留全局停止，新增独立任务租约、取消与对账 | 缩小非致命故障影响 | 重试可能重复收费，任务取消能力不统一 | 高 |
| 活动页面、WebSocket | 保留观测渠道，新增决策原因、被阻塞事项和责任范围视图 | 区分已汇报、已读、已决定与已生效 | 事件量上升，用户可能误解暂定内容 | 中 |
| Manuscript | 保留 TeX 作者，增加证据快照、论断索引与发布前检查 | 定位失效引用，记录可交付边界 | 逐项校验成本，仍需人工学术判断 | 中 |

## 21. 低风险迁移、兼容与回退

```mermaid
flowchart TD
    B["冻结旧版本行为与历史样本"] --> O["影子收件和时延观测"]
    O --> H["双读兼容和作者直报试点"]
    H --> J["独立检索任务与资源隔离"]
    J --> P["全局 Planner 增量决策"]
    P --> S["方向负责人获得局部授权"]
    S --> V["主张修订与独立终止验收"]
    O -.->|"漏投或顺序不一致"| B
    H -.->|"补交与遗漏超限"| O
    J -.->|"重复检索或计费异常"| H
    P -.->|"决策冲突频繁"| J
    S -.->|"责任链失效"| P
```

**[设计提案]** 图中回退指关闭新增行为并保留可读状态。涉及新数据语义时，不允许让旧版可执行程序直接接管未知格式的项目。

### 21.1 迁移顺序

1. **记录基线。** 固定任务、模型、工具、预算及输入版本。优先重放现有事件，整理重复通知、格式错误、硬中断、旧版项目和配额边界样本。没有原始返回的历史调用只能评估控制流，不能补造模型内容。
2. **只观察。** 从已有事件生成任务、负责人、收件与状态投影，不发模型请求，不做新决策。按原事件序号和对象 ID 核对是否漏报。此阶段最先交付“关键回报是否已经有人负责”的可见性。
3. **试点作者直报。** 只对新建尝试和支持契约的后端启用。保留原始 Markdown、档案清单、原生会话绑定与旧 Organizer 读取器。抽样双路径对齐提案，不允许两个路径都提交副作用。输入禁止重复传给未授权的额外供应商。
4. **拆出检索任务。** 先把全局 `inflight` 中的调研、复审及其调用索引分开，再允许后台调研。每个任务单独保存查询完成度、归纳状态、模型来源和订阅者。现有同一个 `Progress.step` 不能被两个并发协程共享更新。
5. **开放有限规划权。** 先让 Planner 提供建议，再允许对明确范围做小额、可逆的复试或派单。使用对象版本和依赖检查，原阶段复审负责兜底。跨方向暂停和项目终止最后开放。
6. **加入方向授权和撤回传播。** 先限制为一个子层级，验证责任交接、预算与停机语义，再逐步扩大深度。验证器和论文读取器全部支持争议标记后，才启用正式撤回流程。

### 21.2 旧项目怎样继续运行

- 迁移前取得独占锁并生成经校验的完整项目副本，记录版本、最后事件序号和策略摘要。迁移在副本演练，通过后在授权窗口内升级。数据库与清单格式需要同步版本标识。旧版 `storage/db.py` 拒绝更高的数据库用户版本，应利用这一行为阻止不兼容写入。
- 旧 `branches.id` 作为谱系 ID 保留。新建范围、任务和尝试 ID，通过映射表关联。旧记录没有明确负责人时先由全局范围接管，不能仅凭点号层数推断哪次调用应负责。
- `SOLVED`、`PRUNED`、`VERIFIED` 转换时保留原值及支撑证据，不批量推断“假设为真或为假”。历史 L2 标明使用旧验证规则，缺环境字段不补造。对高影响依赖优先安排复验。
- 旧 `inflight:<bid>` 和全局 `inflight` 有合法答案或原生报告时优先原协议续完。旧同步复审已经进入回收阶段时，先完成或明确终止该复审，不能再另起一个有写权限的全局 Planner。
- 生成首个收件快照时区分“历史已处理”和“仍待处置”。不把多年日志全部作为新消息触发。回滚前停止新派发、结算外部请求、保留新制证据。若需要恢复旧项目副本，明确切换点之后新增结果的只读归档及再导入规则。恢复副本无法撤销外部调用或返还费用。

## 22. 实施验证与可观测性

**[设计提案]** 任何方案先满足以下正确性要求，再讨论是否更快。

| 可重复测试 | 预期不变量 |
|---|---|
| A.2 失败，B 运行很久 | A 可以在 B 返回前收到并处置消息。除非有明确依赖，B 不被取消 |
| 同一交接重复投递，投递后尚未确认即崩溃 | 至多生成一份有效结果和一组派生命令。重启后仍能查到原收据 |
| 同一个提交 ID 返回不同内容 | 保留冲突证据，不静默覆盖，不产生第二组副作用 |
| 反例早到、晚到、与验收同时到 | 关键前提过期时验收不能生效。不同顺序可产生不同推理，但所有必要约束仍成立 |
| 两个负责人同时申请最后一份额度 | 原子预留只允许合规的一方成功，另一方收到可解释的等待原因 |
| 检索超时、未命中或仅一个订阅者取消 | 不把未取得结果解释成反证。其他订阅者和无关分支可以继续 |
| 切换模型时预检尚未完成，或第一轮已经发出 | 前者重选并重新预检，后者保留原调用和工具往返的归属。投影失败时不回写旧策略 |
| 补交失败、脚本错误、评审后端异常 | 不颠倒研究成败。未满足验证条件的记录不能被正式晋升 |
| 租约过期后旧执行者返回 | 旧结果可回查，不能覆盖新尝试。外部费用仍需对账 |
| 运行中移机、暂停后重开、存储投影失败 | 不误续其他会话，不绕过用户暂停，不发布缺少必要文件的结论 |
| 一个已验证前提被撤回 | 受影响主张与论文段落可枚举，验证前禁止继续作为当前有效支持 |
| 所有队列等待且无可满足依赖 | 产生带原因的停止或升级事件，不无限轮询，不自行降低验收条件 |

**[待验证]** 评估采用四层证据。先做确定性事件回放，再用脚本化后端注入时延和故障，再对同一研究任务做同预算多次独立运行，最后由不知道产生路径的独立评审者检查主张与复现实验。控制模型版本、推理强度、允许工具、数据、网络语料时间窗与成本。若只更改一个组件，即可区分提速来自去掉整理、改变检索，还是调整并发。

| 指标 | 计算口径 |
|---|---|
| 消息可见时延 | 按关键事件计算 `t_visible − t_recorded`，报告中位数和第 95 百分位，以及未送达数 |
| 首个有效决策时延 | 从事件入库到首个通过版本检查且引用该事件的决定。无决定单列，不能丢弃长尾 |
| 无关等待 | 任务可执行且资源可用，却因无依赖关系的全局步骤未完而不能派发的时间 |
| 交接成本 | 每份可用回报的作者增量、整理、补交、验证调用及费用。单独记录未知用量 |
| 研究质量 | 独立复验通过的关键主张占比、重要反例漏报率、错误晋升率、被撤回前提的残留引用 |
| 有效进展 | 同预算下已解决的验收项、经核实排除的假设、解除的关键依赖和新增未决风险，分别报告 |
| 长期可靠性 | 故障恢复后重复派单、丢失回报、授权越界、费用无法对账和过期提交的数量 |

硬性验收要求是在覆盖的确定性故障测试中没有越权写入、重复生效、未经验证的正式晋升或用户暂停后违规派发。性能与科研质量阈值需要先用基线确定，未测量前不承诺加速倍数或正确率提升。

---

<a id="case-study"></a>

# 第四部分　运行实例

## 23. 真实历史片段与同题推演的界线

**[历史观测]** 真实样本是一项海底电缆探测与定位研究。这里仅使用可复核的控制流数据，按第 9 节的 H1 和 H2 截点展开。原始任务陈述、私有笔记、真实研究结论与凭据均未复制。该片段没有已完成的论文或 L2 产出可供展示。

```mermaid
sequenceDiagram
    participant D as Director
    participant R as Runner
    participant B as B-002
    participant C as B-002.1
    participant O as Organizer
    participant L as Literature
    D-->>R: 初始化产生四个根方向
    R->>B: 开始探索
    B-->>O: 报告完成
    O-->>R: 结构化提案
    R->>R: 登记两张卡、三个孩子与四条需求
    par 递归深入
        R->>C: 新子分支开始
    and 父路线继续
        R->>B: 父分支继续排队执行
    end
    C-->>R: 3379 报告归档，3382 材料保存
    R->>O: 3384 请求整理
    O-->>R: 3453 格式校验错误
    R->>R: 3454 项目异常暂停
    R->>O: 恢复后 3463 再次整理原报告
    O-->>R: 3485 该步骤完成提交
    R->>R: 3595 累计 11 步
    R->>L: 进入文献补查，后续发生模型变更与恢复
    L-->>R: 3621 第一批续办完成
    R->>L: 3623 再次调研
    L-->>R: 3639 归档
    R->>D: 3641 阶段复审开始
    D-->>R: 3645 返回指导报告
    R->>O: 3649 整理复审报告
    R->>R: 逐个回收待剪枝分支，3686 应请求暂停
```

- **探索树实际演化。** 事件 49–52 为四个根节点。事件 965–966 添加两张卡，967–969 建立 B-002.1、B-002.2 和 B-002.3，970–973 创建四条需求，974 以 PENDING 提交父步骤，975–978 三个孩子和父路线都开始后续工作。这说明现有探索并发和递归机制已经发挥作用。
- **一次有价值的恢复。** B-002.1 在整理失败前已经归档，恢复时再次调用 Organizer，之后完成提交。这里无需重复作者的全部工作。目标设计保留“先存材料再处置”的优点。
- **一次完整的等待窗口。** 23:26:31 从检查点恢复，23:29:34 续完一批调研，23:29:38 开始下一批，23:36:59 归档，23:37:03 开始复审。这一段没有其他分支步骤提交。之前的长时间停顿包含恢复操作，未计入 632 秒。
- **回复已经返回，决策仍未提交。** 23:46:37 Director 完成本轮调用。整理后依次处理 B-001.1.1 和 B-001.1.2 的回收。3681 收到暂停请求，3685 保存答案，3686 记录请求暂停，此时下一动作指向 B-001.1.4 的 Harvester。当前复审业务状态还没有整体提交。

**[实现推论]** 即使把一次全局复审提前，也不一定能立即释放新工作。复审内部的整理与逐个回收仍在同一决策的提交路径上。因此需要同步改变交接、回收和生效边界。

## 24. 同一个可复核的复杂任务

**[示例推演]** 接下来两节使用相同的构造输入。研究目标是评估一种线状目标的深度反演方法，解释单高度测量的失败，设计更有判别力的测量，并说明哪些实际条件必须额外确认。该模型专为检验架构的决策逻辑构造，不是实测电缆模型或部署建议。

### 24.1 任务与可接受结论

令深度 `h > 0`，横向中心 `x₀`，测量相对高度 `z ≥ 0`，有效源强 `K > 0`，背景 `b_z`。规定玩具正演关系

$$
y_z(x)=b_z+\frac{K(h+z)}{(x-x_0)^2+(h+z)^2}+\epsilon_z(x).
$$

先假设横向中心已知、背景已扣除，两次测量共享 K。令 `a` 为高度 0 的真实中心峰值，`c` 为高度 Δ 的真实中心峰值。用带帽符号表示观测值。设每项峰值的总误差绝对值至多 0.1。距离以米计，信号采用示例单位。研究者只能用给定观测作推断。出题者给出的构造真值 `h=2, K=10` 只用于核对推演。

| 验收项 | 要求 | 不能接受的替代 |
|---|---|---|
| G1 可辨识性 | 给出单高度单峰能否唯一确定深度的证明或反例 | 只报告优化器收敛 |
| G2 设计选择 | 在允许的 Δ 为 1 或 2 的两个候选中，找到一个使该组观测的可行深度区间宽度不超过 0.50 米的方案，或给出无法达到的依据 | 只比较无噪声点估计 |
| G3 适用范围 | 检查源强变化、背景未校正和峰值位置不准的影响 | 把共享源强假设写成已经实测验证 |
| G4 可交付材料 | 提供推导、输入表、复核脚本设计、反例、失败记录和仍需采集的证据 | 用生成的论文代替原始证据 |

### 24.2 解析参考结果

**[解析计算]** 下列数值直接由题设推导，无需假定任何 Agent 已运行。它们为两套系统提供相同的核对标准。

在中心且背景已扣除时，`a = K/h`。若 `a=5`，`(h,K)=(2,10)` 和 `(4,20)` 都符合。更一般地，所有 `K=5h` 都符合。这个反例否定“只用一个峰值就能唯一确定未知深度与源强”，没有否定整条测线的价值。

第二高度提供 `c=K/(h+Δ)`，若两次源强相同且 `a>c>0`，可消去 K。

$$
h=\frac{\Delta c}{a-c}.
$$

对正的 c，该表达式随 a 增大而减小，随 c 增大而增大。若 `â−δ > ĉ+δ` 且 `ĉ−δ>0`，则对独立的有界误差盒有

$$
h_{\min}=\frac{\Delta(\hat c-\delta)}{(\hat a+\delta)-(\hat c-\delta)},\qquad
h_{\max}=\frac{\Delta(\hat c+\delta)}{(\hat a-\delta)-(\hat c+\delta)}.
$$

当两峰可能相等时，不能用同一推导声称存在有限上界。这里的区间是与误差界相容的确定性可行集，不是统计置信区间。

| 构造观测 | 无噪声点估计 | 误差界 δ = 0.1 时的可行区间 | 宽度与 G2 |
|---|---:|---:|---|
| `Δ=1, â=5, ĉ=10/3` | 2 米 | `[97/56, 103/44]`，约 [1.732, 2.341] 米 | 约 0.609 米，未通过 |
| `Δ=2, â=5, ĉ=5/2` | 2 米 | `[16/9, 52/23]`，约 [1.778, 2.261] 米 | 约 0.483 米，通过限定算例 |

**意外之处。** 第二个高度更高、峰值更弱，算例中的深度区间却更窄。原因在于两峰之差也增大。这个比较只覆盖两个候选和相同的绝对误差假设，不能推出高度越大越好。

**竞争解释。** 若源强能随测量改变，`Δ=2` 时 `h=4, K₀=20, K₂=15` 也会产生峰值 5 和 2.5。因而即使 G2 达标，仍然需要独立的源强稳定性证据。背景误差若未计入 0.1 的误差盒，或横向位置有偏差而没有在中心取值，同样不能直接沿用区间保证。作为独立交叉检查，在理想无噪声、背景已校正的完整剖面上，半峰值点满足 `|x−x₀|=h+z`，可尝试用半高宽提供另一种观测。离散采样下的误差界需另行推导。

### 24.3 两条路径共享的检查脚本设计

**[示例推演]** 以下为可转成测试的伪代码。实际项目接收的 Python 脚本需自包含且含有效断言。没有在此文档编写过程中提交探针或调用真实模型进行该实验。

```text
以有理数计算，避免在边界上比较近似小数
assert peak(2, 10, 0) == peak(4, 20, 0) == 5
for (Δ, ĉ) in [(1, 10/3), (2, 5/2)]:
    验证每组允许误差的分母严格为正
    用单调性求出两个极值，并用四个角点独立核对
    assert 区间包含出题者的构造真值 2
assert 第一组宽度 > 1/2 and 第二组宽度 <= 1/2
assert 不同源强的第二组替代解释同样符合观测
构造一个误差盒覆盖 a=c 的例子，断言程序拒绝给出有限上界
```

## 25. 同题在当前架构下如何运行

**[示例推演]** 下述顺序是当前状态机允许的一次构造执行。分支 A、B、C 为易读别名，和第 23 节的真实分支不建立对应关系。假定启用了有来源的集中调研、使用原生 CLI，且预算充足。模型可能给出其他策略和裁决。

```mermaid
flowchart TD
    D["初始调研和 Director"] --> A["A · 可辨识性"]
    D --> B["B · 两高度反演"]
    D --> C["C · 校准与稳定性"]
    A --> A1["A.1 · 研究整条剖面"]
    A --> A2["A.2 · 单峰估计失败"]
    A2 --> O["整理后的负面候选和 Want"]
    O --> H["A.2 休眠"]
    B --> T["拟合值正确，误差区间过宽"]
    T --> T2["调整第二高度并验证区间"]
    T2 --> K["B 产生范围明确的 L2"]
    K --> W["按文本条件匹配并唤醒 A.2"]
    H --> W
    W --> S["建立新的综合路线"]
    C --> N["发现源强漂移的替代解释"]
    N --> F["全局调度边界"]
    S --> F
    F --> J["按需集中补查，再由 Director 复审"]
    J --> M["若判定结束，由用户另行触发论文"]
```

**阶段一，分解。** Literature 提出检索词，宿主查本地材料与允许的网络来源，返回有片段支持的线索。Director 建立 A、B、C。A 产生 A.1、A.2。如果它输出 `SPAWN_CHILDREN`，A 进入 SOLVED。此时 A 依然是谱系父节点，但没有等着接收 A.2 回报的独立负责人。

**阶段二，失败。** A.2 找到两组相同峰值的参数。原生作者写报告、脚本和图，归档后 Organizer 再生成结构化结果。设该结果为 `BLOCKED_NEEDS_WANT`，同时附一张负面候选和一个要求“两高度、区间界”的 Want。提交完成后，该支休眠。若模型选择 `DEAD_END`，则会先经过 Harvester 再剪枝。若模型选 `CONTINUE`，也可以自己接着研究。这里谁决定下一步主要取决于作者输出、整理提取和全局复审。

**阶段三，独立推进。** B 先得到正确点估计，却发现第一组区间宽度超标。它可以在本次研究中直接继续，也可下一步调整 Δ。设 B 对两组区间提交一个明确限定条件的 L2 候选。宿主复现数值，Critic 核对误差假设、单调性和分母接近零的情形。假设通过，只把“共同源强条件下两组区间的计算”提升为 L2。

**阶段四，知识复用。** 假定 B 的卡片产生时间落在允许窗口，标题和陈述命中 A.2 的需求关键词，且没有其他 OPEN 需求，A.2 被唤醒。因证据来自另一分支，也可能创建 A.2 与 B 的综合分支。若术语不一致，自动匹配可能失败，之后需要通过模型再发现关联。

**阶段五，条件被质疑。** C 给出可变源强的反例。可以作为 L_NEG 共享，或将“存在相同观测的替代解释”提交为待验证的精确命题。已经开始的 B 和综合路线使用其输入快照，未必马上看到 C 的结果。当前实现缺少强制从该反例追踪到所有受影响结论的协议。

**阶段六，收尾与写作。** 到达复审条件后等待在途分支收尾，可能先补查文献。Director 从有限摘要判断是否应新增源强校准实验、剪枝或结束。假设它选择仅交付条件结论并结束，用户发起写作。Manuscript 可以生成限定于玩具模型的推导和失败说明，再尝试编译。若 B 只有 L1，当前论文材料筛选不会把这张卡作为已验证的正向成果。

**本路径的能力上界。** 如果模型正确识别限制、卡片表达清楚且证据恰好进入摘要，当前系统也能得出谨慎的结论。弱点是这一结果依赖信息是否被及时选中、解释和采纳，程序没有强制完成 G1–G4 所有检查。

## 26. 同题在目标架构下如何运行

**[示例推演]** 保持问题、输入与测量预算不变。以下是按因果关系描述的逻辑顺序，没有假设目标系统能在某个秒数内完成。观察、模型解释、审核状态与项目决策分别记录。

```mermaid
sequenceDiagram
    participant R as 全局 Planner
    participant A as 方向 A
    participant W as A.2
    participant B as 方向 B
    participant C as 方向 C
    participant Q as 定向检索
    participant V as 验证与黑板
    R->>A: G1 单峰是否唯一
    R->>B: G2 比较两种高度
    R->>C: G3 检查隐含假设
    A->>W: 寻找识别条件或反例
    par A.2 回报
        W-->>A: 提交相同峰值见证和假设边界
        W->>V: 请求验证不唯一命题
        A-->>R: 单峰路线受限，已安排查证
        A->>Q: 查找峰值定位与整剖面测量的条件差异
    and B 独立实验
        B->>V: 提交两组区间与分母边界检查
    and C 检查共同前提
        C->>V: 提交源强变化的替代解释
        C-->>R: 共同源强必须独立确认
    end
    V-->>R: 仅有条件区间获得支持
    Q-->>A: 返回来源与未决点
    A-->>R: 提议以横向剖面作独立交叉检查
    R->>C: 申请稳定性证据，限制外推
    C-->>R: 题设未提供真实校准资料
    R->>V: 核验四项验收状态和待处理反证
    V-->>R: 允许条件报告，拒绝现场达标主张
```

### 26.1 分支演化与意外发现

| 时点 | 发生的事 | 负责人如何改变计划 | 保留下来的知识 |
|---|---|---|---|
| T0 | 建立 G1–G4。A、B、C 各有独立责任范围 | 全局只限制问题、额度和必要证据，不规定全部方法 | 共同源强、已校正背景、峰值位置已知三项写成显式前提 |
| T1 | A.2 用单峰定位失败，记录两个等价参数组合 | A 收件后停止重复拟合同一峰值，保留 A.1 的完整剖面研究 | 失败条件、反例、可继续方向与实验输入 |
| T2 | A 需要补查适用条件 | 发起后台检索，A.1 继续通过半高宽推导。B、C 不等待 | 检索结果带来源，默认只回投 A。资料不足也形成明确结果 |
| T3 | B 得到相同点估计，发现弱峰算例反而有更窄可行区间 | B 申请集中复核两组区间和分母为零边界 | 观测与解释分离。第二高度的优越性仅限本算例 |
| T4 | C 发现放松源强约束时存在另一种目标深度 | 全局冻结“现场必然达标”的准备动作，允许限定命题继续复核 | 限定命题与无条件命题分成两个不同版本 |
| T5 | 定向检索较迟返回 | A 只核对新材料是否改变既有假设。对旧版本提出的派单不得覆盖最新计划 | 已晚到但仍有价值的引用留在资料库 |
| T6 | 题设缺少现实校准和独立实测资料 | 停止重复模拟。给出限定结论与补测计划，不认证现场精度 | 验收矩阵、证据包、停止理由及可重开条件 |

**若 C 在 B 之后才返回。** 当 B 的结论明确限定共享 K，C 的反例只推翻把结果扩展到可变 K 的计划。系统保留 B 的数学结果，拒绝不当外推。若某份在写稿件已经作了无条件表述，则将相应段落标记为待修订。仅凭主题相同而撤回整条 B 方向会损失有效知识。

### 26.2 可交付结果的样子

**[示例推演]** 以下是验收视图示意，状态依据第 24 节的手算和设计中的预期处置。无真实模型评审、仪器记录或实际编译结果。

| 条目 | 能支持的文字 | 仍缺什么 |
|---|---|---|
| G1 | 单个中心峰值在未知源强时存在参数二义性 | 若扩大到整条测线，需另作论证 |
| G2 | 共同源强且给定误差盒下，第二个高度设计在本组数据上满足宽度目标 | 真实噪声、背景、仪器性能和独立输入上的检验 |
| G3 | 可变源强会破坏上述消元依据。位置偏差和背景残差尚未被当前界覆盖 | 同步标定、中心定位误差、背景独立估计 |
| G4 | 可提供推导、算例输入、检查清单、反例和后续检验方案 | 正式运行时需附实际脚本哈希、环境、复跑结果和审核记录 |

建议产物包括 `report.md` 或 `main.tex`、`claims.json`、`evidence-index.json`、`reproduce/`、`negative-results.md` 和 `open-questions.md`。这些是目标输出格式示意，并非本轮生成的科研文件。最终摘要应写成“限定算例支持第二种高度设计，未知源强漂移时仍不能确认现场定位精度”。若用户要求现场达标才能结束，终态为“证据不足”，后续可在收到校准数据时重开。

### 26.3 真正需要验证的区别

| 决策点 | 现有架构 | 目标架构 |
|---|---|---|
| A.2 失败的第一接收者 | 原生路径先整理，后续行为由结构化结果及复审决定 | 作者直接回到派单范围 A，关键影响同步全局 |
| A 已经结束当前步骤 | 父节点可能 SOLVED，缺少主动收件机制 | A 的责任仍在，空闲可唤醒，忙时保留消息 |
| A 缺文献，B 还有实验 | B 可在普通探索期继续。全局补查和复审会形成等待边界 | 只有显式依赖检索答案的决策等待，B 受资源上限约束 |
| C 返回反例 | 通过卡片、摘要或后续检索影响计划 | 按被质疑的主张版本通知，拒绝过期动作，限定结论保留 |
| 启动论文写作 | 汇集符合等级条件的材料，依靠作者约束论断 | 基于带版本的验收视图，逐段绑定证据，发布前检查新争议 |
| 评价两套方案 | 可观察既有运行和调用成本 | 仍需实际对照运行。目标是缩短无关等待并保持证据质量，不预设较快的结果一定更正确 |

---

<a id="evidence-index"></a>

# 附录 A　实现追溯索引

**[代码事实]** 以下行号按审阅时工作区计，后续变更时以符号名为准。前缀 `core/autoresearch/` 在表中省略。正文已给出机制，外部评审无需访问这些文件。

| 问题 | 文件与关键符号 |
|---|---|
| 项目、工具开关、三层模型策略 | `models/manifest.py:29–130` 的 `RoleOverrides`、`ModelPolicy.for_role`、`Execution`、`Manifest`，`config.py::MachineConfig` |
| 角色与分支契约 | `models/tree.py::research_role`、`BranchNode`，`models/verdicts.py::AxiomInitOutput`、`ExplorerOutput`、`DirectorOutput`、`CriticVerdict` |
| 项目执行所有权与恢复 | `engine/runner.py:595–714` 的 `Runner.session/run/_paper`，`server/routes_engine.py::_start` |
| 建树与唤醒 | `engine/runner.py:50–169` 的 `_spawn/_wake/_initialize`，`engine/scheduler.py:14–115` |
| 探索和复审 | `engine/runner.py:175–285`、`305–574` 的 `_candidates/_harvest/_review/_step/_explore` |
| 输入裁剪和任务排序 | `engine/scheduler.py::select_branch/relevant_cards/director_digest`，`engine/runner.py::_step` |
| Agent 会话与协议 | `engine/prompts.py:94` 起的 `Context`，`engine/native.py::_session/_archive/_organizer_input/_research/execute` |
| 准入、预算、暂停与归属 | `engine/progress.py::Progress.check/admit/call/save/pause`，`engine/guardrails.py::verify_policy/Budget/halt` |
| 手动模型与并发变更 | `server/routes_engine.py:94–195`，`server/routes_system.py::update_preferences`，`web/src/components/AgentModelEditor.tsx`、`ModelSwitcher.tsx` |
| 文献与实验 | `engine/literature.py:38–372`，`storage/references.py`，`tools/registry.py`、`exa_search.py`、`python_sandbox.py`、`_sandbox_worker.py`、`formal_verifiers.py` |
| 验证与论文 | `engine/critic.py:85` 起的 `evaluate`，`storage/blackboard_fs.py:72–101`，`engine/manuscript.py::write_manuscript`，`tools/latex_runner.py` |
| 存储、投影与移机 | `storage/schema.sql`、`storage/db.py::stage_write/flush_files/transaction/emit`、`storage/blobs.py`、`storage/capsule.py::sync_capsule/pack_capsule/unpack_capsule` |
| 后端和额度 | `backends/base.py`、`registry.py`、`cli_utils.py`、`codex_cli.py`、`agy_cli.py`、`http_api.py`、`codex_models.py`、`agy_quota.py` |
| 活动与界面 | `engine/activity.py::CallTrace`、`engine/live_activity.py`、`server/activity.py::history`、`server/ws.py`、`web/src/components/ResearchActivity.tsx` |
| 测试例证 | `tests/integration/test_parallel_tree.py`、`test_native_research.py`、`test_drain.py`、`test_literature.py`、`test_critic.py`、`test_loop.py`、`test_manuscript.py`，`tests/e2e/test_projects.py`、`test_activity.py`，`tests/unit/test_board.py`、`test_portability.py` |

# 附录 B　给独立评审者的设计问题

1. 在节点被关闭、负责人退出或上级重新划分研究范围后，是否仍有唯一可追踪的主体处理每个关键结果？
2. 当支持和反对证据以相反顺序到达，哪些决策必须相同，哪些研究路径允许不同？有无旧决策绕过版本核对的情况？
3. 哪类实验必须等全部结果，哪类可以增量判断？现有依赖表达是否足以描述共享仪器、数据泄漏和同源模型偏差？
4. 若方向内的失败经验错误，机制如何允许一项真正不同的假设重新进入队列？
5. 若模型调用已计费但无回复、凭据已变或旧 Worker 仍存活，是否既能保留证据又能阻止重复执行？
6. 假设没有 L2，但有经严格复核的重要反例，系统该在何种验收约定下将其视为成功？
7. 哪些新增控制机制应先通过历史回放证明价值，哪些只有真实长期科研对照试验才能回答？

**文档结论。** 我建议首先实现可观察、可回放、可追责的交接协议，再提高负责人自治程度。只有当未决证据、权限、费用和停止语义都能被程序识别时，扩大自主运行范围才有可验证的基础。
