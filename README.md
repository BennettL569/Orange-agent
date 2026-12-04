# Orange：本地运行的学术研究 Agent

[English](README.en.md) · [使用教程](docs/user-guide/zh-CN.md) · [更新日志](CHANGELOG.md) · [技术规划 v0.3](docs/Orange-规划-v0.3.md)

Orange 是一个在你自己电脑上运行的学术研究助手，面向 CS/AI、数据科学和计算类理工科。你给出一个研究方向，
它会帮你澄清方向、扫描领域、长时间自动寻找研究点，用文献和多个模型的推理来验证每个点，再按你的目标期刊
或期刊等级给出如实的分级结论。拿不准的地方，它会把问题放进收件箱问你，而不是自己猜。

> **当前版本 v0.1.0：个人自用的早期版本。** 研究点引擎（规划 M1a 节点 1）已可用，实验、写作、审稿还没有做，
> 见下方“当前状态”。

## 目录

- [设计原则](#设计原则)
- [当前状态](#当前状态v010)
- [安装](#安装)
- [快速开始](#快速开始)
- [命令一览](#命令一览)
- [Web 界面](#web-界面)
- [工作空间结构](#工作空间结构)
- [隐私与安全](#隐私与安全)
- [架构概览](#架构概览)
- [开发](#开发)
- [许可](#许可)

## 设计原则

- **流程由确定性代码控制，只有“判断”才调用 LLM。** 轮次、去重、选点、门槛、状态迁移都写在代码里。
- **评估如实。** 新颖性和期刊适配只给“分级结论 + 证据 + 差距清单”，不给录用概率；模型引用的文献如果不在
  实际检索结果里，会被直接丢弃。
- **不清楚就问。** 是否阻塞由代码规则决定，不由模型决定；一个研究点上的问题只阻塞这个点，其他点照常推进。
- **一个文件夹就是一个项目。** 结构化状态以追加式事件日志（`.orange/events/*.jsonl`）为准，查询数据库随时可以重建。
- **一个本地服务，多个客户端。** CLI 和 Web 都通过 HTTP 连接同一个只监听 127.0.0.1 的本地服务。
- **长任务可恢复。** 探索、验证、扫描都是 DBOS 持久化作业：断电或重启后从最后完成的步骤继续，已经付过费的
  模型调用不会重复执行。

## 当前状态（v0.1.0）

已经完成：

- **M0 技术验证**（自动化测试）：DBOS 崩溃恢复（P0-2）、运行时契约测试（P0-3）、Web 骨架（P1-6）、本地服务安全自测（P1-8）。
- **M1a 节点 1：完整的 CLI 流程**
  - 研究方向：设置 → 6 项澄清清单（领域、问题、方法、数据、指标、算力）→ 宽泛方向做领域扫描并选子方向，
    具体方向逐项提问补全。
  - 自动探索：按轮次推进。三个视角的探索者生成想法卡，经过去重、文献粗筛（新颖性评审）、评审团打分，
    再用 UCB 选出 top-k 进入验证；有时间窗、预算、轮数和“连续无新点”止损；结束后生成探索报告。
  - 快速验证：扩展文献检索、新颖性复核，再由至少两个模型家族做推理验证。
  - 期刊评估：内置 15 个期刊等级画像（CCF A/B/C、SCI 一/二区等）和 3 个具体期刊/会议画像，按保存规则判断是否保留。
  - 研究点管理：完整状态机，支持添加、验证、选定、归档、置顶，以及 `point.md` 双向同步。
  - 提问收件箱、预算与费用账本。
  - Model Registry：16 个服务商预设、models.dev 模型目录快照，三级路由（任务 / 项目 / 全局），评审团多样性规则。
  - 演示模式（`ORANGE_RUNTIME=demo`）：不需要任何 API key，离线跑完整流程。
- **部分节点 2 功能**：Web 看板（研究点看板、研究点详情、收件箱、探索面板、方向页、设置、对话）、完整的中英文界面、
  期刊等级画像、探索报告。
- 打包：Web 构建产物放在 wheel 里（用户不需要 Node），提供一行安装脚本，以 `uv tool` 方式安装。
- 可选组件（`orange component install`）：本地嵌入和重排模型（Qwen3-0.6B）、MinerU PDF 解析、GROBID（PDF 标题）、
  TeX Live 镜像，按需下载，版本和哈希锁定。本地模型和 MinerU 装好后离线运行；GROBID 在本机的 Docker 中运行，联网查询关闭。

**尚未实现**（规划中，属于 M1b / M2）：

- 实验执行：最小验证实验（MVE）运行器只有本地子进程的 `RunSpec` 骨架。标准 / 深入验证目前会退回推理验证，并记录原因。
- 论文写作与 LaTeX 排版、Word 通道、引用核验流水线。
- 审稿（方法审稿、引用审稿、多模型审稿团）。
- Docker 和 SSH 远程 GPU 执行器。
- Elo 锦标赛式的想法排序、Zotero 集成。
- 知识库检索接入本地嵌入和重排模型（`embedder` / `reranker` 角色已可指定，知识库目前仍按关键词检索）。
- 桌面壳、交互式对话终端（TUI）、原生 Windows（目前请用 WSL2）、`orange self update` 的自动下载
  （目前只打印升级方法，Orange 永远不会自动更新）。

## 安装

**要求**：macOS（arm64 / x86_64）或 Linux（x86_64 / aarch64），Windows 请在 WSL2 里使用。不需要预装 Python
和 Node：安装脚本会在需要时下载固定版本的 [uv](https://docs.astral.sh/uv/)，uv 再下载 Python 3.12。

| 方式 | 命令 | 适合 | 说明 |
|---|---|---|---|
| 发布版 wheel（推荐） | `sh packaging/install.sh`（默认安装 GitHub release v0.1.0） | 普通使用 | 包含 Web 界面；依赖版本与 `uv.lock` 完全一致 |
| 本地构建的 wheel | `scripts/build_release.sh`，再运行 `sh packaging/install.sh --source dist` | 自己打包 | 构建 Web 需要 pnpm；安装时不需要 |
| 源码目录 | `sh packaging/install.sh --source /path/to/Orange-agent` | 跟踪本地代码 | 只用 uv 构建；源码目录运行过 `scripts/build_web.sh` 才有 Web 界面 |
| git | `uv tool install --python 3.12 --exclude-newer 2026-11-20T00:00:00Z "git+https://github.com/BennettL569/Orange-agent@v0.1.0#subdirectory=packages/orange-cli"` | 开发者 | CLI 和 API 完整可用；**不含 Web 界面**（构建产物不提交到 git）；仓库私有时需要 git 凭据 |

默认的发布版来源要等 GitHub 上发布了 v0.1.0 release（附带 `dist/` 里的全部文件，见
[packaging/README.md](packaging/README.md)）之后才能用；在此之前请用 `--source` 指定 dist 文件夹、源码目录或 git 地址。
安装脚本也可以单独托管，用 `curl -LsSf <地址>/install.sh | sh -s -- --source <来源>` 一行安装。

**国内网络**：加 `--mirror cn`，uv、Python 解释器和 Python 包都改从国内镜像下载（清华 TUNA PyPI、npmmirror），
校验和照常核对；镜像设置会被记住，下次升级时沿用。也可以用 `--pypi-mirror`、`--python-mirror`、`--uv-mirror`
单独指定。详见[使用教程 1.1 节](docs/user-guide/zh-CN.md#11-国内网络使用镜像)。

```sh
sh packaging/install.sh --mirror cn --source <dist 文件夹或源码目录>
```

**更新**：Orange 不会在后台自动更新。升级时带 `--force` 重新运行安装脚本（例如
`sh packaging/install.sh --force --version 0.2.0`）。`orange self update` 只会打印升级方法。

**卸载**：`uv tool uninstall orange-cli`，然后删除 `~/.orange/runtime/`。`~/.orange` 里的其他内容是你的设置
和工作空间登记表，按需保留。

打包细节（为什么只发 wheel、Web 产物怎么进 wheel、依赖如何锁定）见 [packaging/README.md](packaging/README.md)。

## 快速开始

### 1. 演示模式（不需要 API key）

演示模式下，所有模型调用都由离线脚本代替，文献检索使用内置样例，生成的内容都标有 `[DEMO]`。

```sh
mkdir my-research && cd my-research
export ORANGE_RUNTIME=demo           # 必须在本地服务启动之前设置
orange init --name "我的研究"
orange direction set "面向低资源语言的检索增强生成"
orange direction scan                # 方向较宽泛时，先扫描领域并提出子方向
orange direction show                # 查看澄清清单和子方向
orange direction select 1,3          # 选择要探索的子方向
orange explore start --hours 0.2 --max-rounds 2 --budget 5 --follow
orange point list
orange explore report
orange web                           # 在浏览器里打开看板
```

本地服务会在第一次需要时自动启动。如果之前已经有一个非演示模式的服务在运行，请先 `orange server stop`。

### 2. 接入真实模型

先退出演示模式：

```sh
orange server stop
unset ORANGE_RUNTIME
```

**添加服务商。** API key 只保存在系统钥匙串里，配置文件里只记录 key 的 id。`--key-stdin` 从标准输入读取，
key 不会出现在命令行历史中。

```sh
orange provider add deepseek  --preset deepseek  --key-stdin    # 粘贴 key，回车，再按 Ctrl-D
orange provider add moonshot  --preset moonshot  --key-stdin
orange provider add dashscope --preset dashscope --key-stdin
orange provider test deepseek
orange model list --provider deepseek                            # 查看可用的模型 id
```

可用预设：`openai`、`anthropic`、`google`、`deepseek`、`moonshot`、`dashscope`、`zai`、`minimax`、`volcengine`、
`siliconflow`、`openrouter`、`xai`、`mistral`，以及本地的 `ollama`、`vllm`、`lmstudio`。

**为每个角色指定模型**（`--app` 表示全局默认，不加则只对当前项目生效）：

```sh
orange model set --app orchestrator        deepseek:deepseek-v4-pro
orange model set --app direction_clarifier deepseek:deepseek-v4-pro
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3        # 最好与 explorer 不同家族
orange model set --app venue_assessor      dashscope:qwen-max
```

**评审团（judge）** 至少需要 3 个模型，且来自至少 2 个家族：

```sh
orange config set --app models.panels.judge '["deepseek:deepseek-v4-pro", "moonshot:kimi-k3", "dashscope:qwen-max"]'
orange model routing                 # 检查每个角色的路由，评审团不满足条件时会报错
```

**文献 API 与目标期刊**：

```sh
orange api add openalex --kind openalex --mailto you@example.com   # OpenAlex / Crossref 的礼貌访问池
orange venue list --kind tier
orange venue target add tier/ccf-b-ai-ml-conf --priority primary
orange venue target add neurips --priority secondary
```

然后像演示模式一样设置方向，并用 `orange explore start --hours 2 --budget 30 --follow` 开始探索。
预算的单位是项目货币（默认人民币）；预算用完时探索会暂停，可以用 `orange budget raise 20` 追加后继续。

完整的分步教程见 [docs/user-guide/zh-CN.md](docs/user-guide/zh-CN.md)。

## 命令一览

全局选项：`-w/--workspace 路径或id`、`--json`（机器可读输出）、`--lang en|zh-CN`、`--version`。每个命令都支持 `--help`。

| 命令 | 作用 |
|---|---|
| `orange init [路径] [--name] [--locale en\|zh-CN] [--no-git]` | 创建工作空间 |
| `orange direction set [文本] [-f 文件] [-e]` / `show` / `scan` / `select 1,3` | 设置方向、查看清单和子方向、领域扫描、选择子方向 |
| `orange explore start [--hours] [--budget] [--max-rounds] [--depth quick\|standard\|deep] [--follow]` | 开始一个自动探索窗口 |
| `orange explore status [--job] [--follow]` / `pause` / `resume` / `cancel` / `report [作业]` | 查看进度、控制探索、阅读报告 |
| `orange point add "一句话想法" [--title --hypothesis --method --dataset --paper DOI\|arXiv\|标题\|PDF路径 --venue] [--yes] [--no-wait] [--no-draft]` | 添加研究点：Orange 起草卡片，你确认后才核验 |
| `orange point confirm P0011,P0012` / `edit P0007 [--hypothesis …]` | 确认卡片草稿、修改卡片字段 |
| `orange point import 笔记.md\|论文.pdf\|- [--venue] [--max N]` | 从笔记或 PDF 批量导入研究想法（去重后成为草稿） |
| `orange point list [--status] [--origin agent\|user] [--all] [--sort]` / `show P0007` | 列出、查看研究点 |
| `orange point verify P0007 …` / `select P0007 --venue …` / `archive` / `restore` / `pin` / `unpin` | 验证、选定、归档、恢复、置顶 |
| `orange point sync P0007` | 导入你对 `points/P0007-*/point.md` 的修改 |
| `orange inbox [--all]` / `orange answer Q0003 [文本] [--option N]` | 查看并回答问题 |
| `orange venue list [--kind tier\|venue] [--search]` / `show ID` | 期刊 / 等级画像 |
| `orange venue target add ID [--priority primary\|secondary\|fallback]` / `remove ID` / `list` | 管理项目的目标期刊 |
| `orange budget [--by role\|stage\|point\|model\|day]` / `budget raise 金额 [--job]` | 查看花费、追加预算 |
| `orange provider list` / `add` / `key` / `test` | 模型服务商与 API key |
| `orange model list [--provider]` / `set 角色 服务商:模型 [--app]` / `routing` | 模型目录与角色路由 |
| `orange api list` / `add` / `test` | 文献等非模型 API（OpenAlex、Crossref、Unpaywall、Semantic Scholar） |
| `orange config show [键] [--app]` / `set 键 值 [--app]` | 查看或修改项目设置（`orange.toml`）或全局设置（`~/.orange/config.toml`） |
| `orange kb add 路径 [--scope project\|user]` / `list` | 知识库包 |
| `orange skill add 路径 [--scope project\|user]` / `list` | Skill |
| `orange web [--no-open]` | 打开 Web 看板（使用一次性登录链接） |
| `orange server start` / `stop [--force]` / `status` | 管理本地服务 |
| `orange doctor [--rebuild]` | 检查安装、工作空间和服务；`--rebuild` 从事件日志重建状态 |
| `orange migrate [--dry-run]` | 检查并迁移工作空间格式版本 |
| `orange export [-o 路径] [--include-git]` | 导出工作空间 zip（不含缓存、PDF 和实验代码） |
| `orange self update [--beta]` | 显示升级方法（不会自动更新） |

## Web 界面

`orange web` 会在需要时启动本地服务，然后用一次性登录码打开浏览器。登录码换成 HttpOnly cookie 后立即失效，
token 不会出现在 URL 或日志里。`orange web --no-open` 只打印链接。

页面：工作空间列表、概览、研究点看板、研究点详情（结论、评分、期刊适配、最接近的工作）、收件箱、方向页（清单与
子方向）、探索面板（实时进度、暂停 / 继续 / 取消、报告）、设置（模型路由、服务商、API、预算、目标期刊）、
对话（由 orchestrator 角色驱动）。界面语言可在中英文之间切换，数据通过 SSE 实时更新。

## 工作空间结构

```
my-research/
├─ orange.toml        项目设置：语言、目标期刊、验证策略、探索与预算上限、项目级模型路由
├─ ORANGE.md          写给 agent 的项目说明（AGENTS.md 是它的别名）
├─ .orange/events/    权威事件日志（按月分文件的 JSONL，纳入 git）
├─ .orange/skills/    项目级 Skill
├─ .orange-cache/     state.db 等缓存（git 忽略，可删除，会自动重建）
├─ direction/         direction.md（你写的方向）、clarifications.md、scan.md、reports/<作业>.md
├─ points/            研究点的生成视图：P0007-<slug>/point.md 等（改完用 orange point sync 导入）
├─ references/        参考文献：pdf/、parsed/（默认不进 git）、notes/
├─ knowledge/         项目级知识库
├─ data/              raw/（只读）、processed/
├─ experiments/       实验（M1b）
├─ results/           figures/、tables/
└─ papers/            论文（M1b）
```

全局目录 `~/.orange`（可以用 `ORANGE_HOME` 改到别处）里有：`config.toml`（全局设置，不含 key）、`durable.sqlite`
（DBOS 作业状态）、`server.json`（权限 0600：端口、token）、`workspaces.json`（工作空间登记表）、`skills/`、
`knowledge/`、`runtime/`（安装脚本下载的 uv 和 wheel）。

## 隐私与安全

- **零遥测。** 不上报任何数据；DBOS Conductor、OpenTelemetry/Logfire、HF Hub、LanceDB 等依赖自带的遥测在启动时
  统一关闭，`orange doctor` 会检查。
- **只监听 127.0.0.1。** 服务会校验 Host 和 Origin 头，修改状态的请求必须带 `X-Orange-Client` 头。CLI 使用
  `~/.orange/server.json`（0600）里的 token，Web 使用一次性登录码换来的 cookie。
- **API key 只放在系统钥匙串里。** 没有钥匙串的 Linux 服务器上，会改用口令加密的 `~/.orange/secrets.enc`；
  CI 中可以用 `ORANGE_SECRET_<ID>` 环境变量提供 key。子进程使用干净的环境变量启动，不继承 key。
- **对外发送的内容。** 文献检索默认只发送关键词（`literature.external_search = "keywords_only"`，也可设为
  `off` 或 `full`）。如果项目里有未发表的想法，可以设置 `privacy.local_models_only = true`，只允许使用本地模型。
  研究方向和研究点的内容只会发给你配置的模型服务商。
- **文件访问。** 文件接口先解析真实路径，只允许访问工作空间内部的文件。

## 架构概览

```
 ┌─────────────┐   HTTP + SSE（127.0.0.1，token / cookie）  ┌──────────────────────────────────────────┐
 │ orange CLI  │ ─────────────────────────────────────────▶ │ orange-server（FastAPI）                  │
 │ Typer+Rich  │                                            │  REST /api · SSE 事件流 · AG-UI 对话       │
 └─────────────┘                                            │  安全基线 · Web 静态文件（static/）        │
 ┌─────────────┐                                            │  DBOS 持久化作业：explore / verify /       │
 │ Web 看板    │ ─────────────────────────────────────────▶ │  scan / analyze（每次模型调用 = 一个步骤） │
 │ React+Vite  │                                            └──────┬───────────────────────┬───────────┘
 └─────────────┘                                                   │                       │
                                                                   ▼                       ▼
            ┌──────────────────────────────────────┐   ┌──────────────────────────────────────────┐
            │ orange-core（领域层，不依赖框架）       │   │ orange-runtime（唯一导入 pydantic_ai）      │
            │ 工作空间 · 事件日志与投影 · 研究点     │◀──│ AgentRuntime 实现 · 模型适配 · 对话         │
            │ 探索流水线 · 提问 · 期刊 · 文献 · 预算 │   └──────────────────────────────────────────┘
            │ 模型目录与路由 · 知识库 · Skill · i18n │   ┌──────────────────────────────────────────┐
            └──────────────────────────────────────┘◀──│ orange-capabilities（与框架无关的工具定义） │
                         │                              └──────────────────────────────────────────┘
                         ▼
     工作空间文件夹（.orange/events/*.jsonl 为准）  ·  ~/.orange（设置、DBOS 数据库、钥匙串引用）
```

各包之间的依赖边界由 import-linter 强制检查。工程契约见 [docs/dev/ARCHITECTURE.md](docs/dev/ARCHITECTURE.md)，
探索流水线的设计见 [docs/dev/EXPLORE-PIPELINE.md](docs/dev/EXPLORE-PIPELINE.md)。

## 开发

```sh
uv sync --all-packages                         # 安装全部 Python 包和开发依赖
uv run orange --help                           # 直接从源码运行
uv run pytest -q -m "not slow and not live"    # 测试（不联网，不调用 LLM）
uv run ruff check packages && uv run lint-imports
uv run python -m orange_core.i18n.check        # 中英文词条与占位符一致性
scripts/check_all.sh                           # 与 CI 相同的全部检查（见 docs/dev/CI.md）

pnpm --dir web install && pnpm --dir web dev:mock   # 用浏览器内的模拟后端开发 Web
scripts/build_web.sh                           # 构建 Web 并复制到 orange_server/static/
scripts/build_release.sh --smoke               # 构建 5 个 wheel，并在沙箱里做一次安装冒烟测试
```

测试和手动试用时请设置临时的 `ORANGE_HOME`，不要动真实的 `~/.orange`。

## 许可

Orange 目前仅供个人自用，尚未选定开源许可证。所有依赖都按“与 Apache-2.0 兼容”的标准挑选，并由
`scripts/check_licenses.py` 在 CI 里检查（规则见 [docs/dev/CI.md](docs/dev/CI.md)）。从其他项目移植的代码记录在
`third_party/` 和 [docs/porting/](docs/porting/) 中。模型目录数据来自 [models.dev](https://models.dev)（MIT）。
