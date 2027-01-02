# Orange：本地运行的学术研究 Agent

[English](README.en.md) · [使用教程](docs/user-guide/zh-CN.md) · [更新日志](CHANGELOG.md) · [技术规划 v0.3](docs/Orange-规划-v0.3.md)

Orange 是一个在你自己电脑上运行的学术研究助手，面向 CS/AI、数据科学和计算类理工科。你给出一个研究方向，
它会帮你澄清方向、扫描领域、长时间自动寻找研究点，用文献和多个模型的推理来验证每个点，再按你的目标期刊
或期刊等级给出如实的分级结论。拿不准的地方，它会把问题放进收件箱问你，而不是自己猜。

> **当前版本 v0.1.0：早期版本，源码已公开，还没有发布正式安装包。** 研究点引擎（M1a 节点 1、2）与写作、引用、审稿（M1b）已可用。
> Orange 不运行实验：你在自己的电脑或服务器上跑实验，再用 `orange run import` 导入结果。见下方“当前状态”。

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

M0、M1a 节点 1 和 2，以及 M1b 的写作、引用与审稿，代码都已完成，演示模式能走完整个流程。**真实模型只小规模试过研究点部分**：
2026-12-27 用 3 个方向生成 23 个研究点，其中 11 个按旧规则做了推理审查，没有一个通过。新推理检查规则、写作、审稿和引用检查的效果都还没有用真实模型实测，请把结果当作草稿对待。

**Orange 不运行实验**——这是设计决定，不是缺口：
你在自己的电脑或服务器上跑实验，用 `orange run import` 把结果导入证据账本，论文里的数字、图表都从账本引用。
分步教程见[使用教程](docs/user-guide/zh-CN.md)。

**研究方向与探索**
- 方向澄清（6 项清单）、领域扫描选子方向；按轮次自动探索：想法卡去重、文献新颖性粗筛、评审团打分、UCB 选点验证，有时间 / 预算 / 轮数止损，结束生成探索报告。
- 每次探索先复查选定研究点的新文献（撞车就标记过期）；作业记录验收标准与回执，全机并发作业数有上限。
- 学习你的判断：归档时写理由，可选「不再提出」；新研究点可以先盲评、再看 Orange 的看法。理由作为提示交给下次探索（启动前能看到原文，可逐条不传或关闭），不改变评分。

**研究点与验证**
- 添加研究点先起草卡片（可附论文、PDF，或从笔记批量导入想法），你确认后才验证。快速、标准、深入三档都可以做推理检查。标准和深入档可在致命缺陷成立或无法判定时自动修订符合条件的智能体研究点一次。
- 投稿格式检查：编译后统计正文页数，指出超出版面的内容、过小或过糊的图；可以添加期刊或会议的官方 LaTeX 模板，与页数上限比较；匿名投稿时不印作者姓名，并列出论文里还有哪些地方会暴露身份。
- 实验计划书：为研究点写下指标、基线、数据集、随机种子数、成功与止损标准，在运行之前定稿并记录日期。导入结果后，Orange 列出还缺哪些、哪些和计划不同。它只写计划，不运行实验，也不生成脚本。
- 实验证据来自你导入的运行：选定指标、方法组与基线组后，由代码按固定规则（种子数、是否稳定、显著性）算出证据分 E，严谨性清单由你确认。
- 完整状态机：选定后进入工作阶段、完成、归档、彻底删除；可重评分、复核分歧分数、`point.md` 双向同步；提问收件箱（可选系统通知）。

**期刊评估**
- 15 个等级画像 + 3 个具体期刊 / 会议画像；选定后评审团模拟审稿做精细评估，每条结论附可审计的判断记录。
- 自建期刊、会议或分级画像（例如「本校 A 类」）：网页表单填写，或从现有画像复制、从 OpenAlex 查询起步；每个数字可注明来源与核对日期。
- 导入你手里的分级名单（JCR、中科院、SJR、Scopus、CSSCI 等 CSV），按需下载 CCF / DOAJ 公开名单（CCF 官网常拒绝自动下载，可以导入你在浏览器里保存的 PDF）；画像数据带有效期与来源。

**文献与参考文献库**
- 检索 OpenAlex、Crossref、arXiv、dblp、OpenReview、Europe PMC；DOI 交叉核验、撤稿检查、各 API 限流状态可见。
- 参考文献库：按标识符添加并核验、无法核验的条目手动确认、从研究点带入文献；获取开放获取全文（去除隐藏文字）供智能体检索。
- 导入知网、万方、EndNote、NoteExpress、Zotero 导出的文献列表：先预览再入库，核验或手动确认之前不能引用。

**知识库与 Skill**
- 知识库分层（项目 / 用户 / 内置，另有文献全文层），自动索引改动文件；关键词检索之外，配嵌入 / 重排模型后可按语义检索。
- Skill 分阶段提供给各智能体；内置 Skill 可覆盖、对比差异、跟随更新；`ORANGE.md` 与记忆笔记为每个智能体提供背景。

**写作、引用与审稿**
- 论文项目：大纲（你确认）→ 逐节写作 → 安全 LaTeX 编译（中英文模板）；账本数值 `\ov{}`、`lint-numbers`、引用闸门、AI 使用披露。
- 导出 Word：用你自己装的 Pandoc 把论文导出成 .docx（参考文献按 GB/T 7714；编号、引用、子图和表格尽量与 PDF 一致），并列出与 PDF 不同的地方；只能导出，在 Word 里的修改不会读回来。
- 引用支撑检查：逐句核对被引文献的原文（没有全文时用摘要）是否支持论文里的说法，并给出原文引文。
- 投稿前自查：方法 + 引用两位审稿人读 PDF 可见文字，修改后再审；可选多模型审稿团 + 领域主席汇总（默认关闭）；也可在本机审阅别人的稿件（默认只用本地模型，先去除隐藏文字）。

**实验数据（导入）、图表与复现包**
- `orange run import` 导入在别处算好的结果（溯源、指标、日志），标记 for_paper / void；数据集登记 + SHA-256 清单。
- 从证据账本一键生成图 / 表（每个数字可溯源）；导出复现包（运行、配置、环境锁、代码快照、数据清单，不含数据文件）。
- 计算服务器可登记并测试 SSH 连接（`orange compute`），但 Orange 不在其上启动作业。

**模型、预算与隐私**
- 16 个服务商预设、models.dev 目录快照、三级路由（任务 / 项目 / 全局）；评审团与备用模型可在网页 / CLI 编辑，单个作业可临时指定模型。
- 预算账本与成本报告，超支暂停、追加后继续；数据流报告、仅本地 / 零数据保留模式、对话助手权限与审批；零遥测。
- 演示模式（`ORANGE_RUNTIME=demo`）：不需要任何 API 密钥，离线跑完整流程。

**工作空间、安装与更新**
- 一个文件夹一个项目，事件日志为准；导出 / 导入换机、版本历史与回滚、缓存可移到本机、格式迁移先备份。
- 安装脚本按 `uv.lock` 的 sha256 校验每个包；`orange self check / update / backup`（从不自动更新）；可选组件（本地嵌入 / 重排模型、MinerU、GROBID、TeX Live 镜像）按需下载、哈希锁定。

**Web 界面**
- 完整中英文界面、明暗主题；页面见下文「Web 界面」。

**尚未实现**（部分属 M2）：

- 运行实验（设计决定，见上）；Docker / SSH 实验执行器、Snakemake 流水线、MLflow。
- Elo 锦标赛式想法排序；从 Word 读回修改（Word 只能导出）；Zotero 同步。
- Electron 桌面壳、交互式对话终端（TUI）、原生 Windows（请用 WSL2）；插件 API、ACP。
- 正式安装包（GitHub release）：还没有发布（从源码目录、git 或版本文件安装，见「安装」）。

**已知未尽事项**：

- 真实模型只试过研究点的生成与审查（3 个方向，生成 23 个、审查 11 个）。新的推理检查规则用其中 8 个点重测过：4 个值得做的都通过，4 个不值得做的只拦下 1 个（2 个通过，1 个没测完），所以“未发现致命缺陷”不等于值得做；写作、审稿团和引用支撑检查的效果待实测。
- 文献导入只用手写样例测过，还没有真实的知网、万方、NoteExpress 导出文件。
- 期刊等级评测集只有 CCF 部分（18 条）；OpenReview 部分（24 条）需要登录 OpenReview 才能收集。
- 3 个具体期刊 / 会议画像的字段还没有经过人工核对；等级画像里的证据门槛是 Orange 的估计值。
- NeurIPS 与 ICLR 的 OpenAlex 源 id 待确认。

质量门槛：约 12,100 个自动化 Python 测试 + Web 测试；CI 覆盖 ubuntu 与 macOS；触及提示词 / 评分的 PR 都跑离线评测门槛；硬编码界面字符串检查与伪语言布局截图；真实模型评测由维护者在本机手动运行，不进 CI。

## 安装

**要求**：macOS（arm64 / x86_64）或 Linux（x86_64 / aarch64），Windows 请在 WSL2 里使用。不需要预装 Python
和 Node：安装脚本会在需要时下载固定版本的 [uv](https://docs.astral.sh/uv/)，uv 再下载 Python 3.12。

| 方式 | 命令 | 适合 | 说明 |
|---|---|---|---|
| 已发布的版本（推荐，发布之后可用） | `curl -LsSf https://github.com/BennettL569/Orange-agent/releases/latest/download/install.sh \| sh`，或 `sh packaging/install.sh`（GitHub release v0.1.0） | 普通使用 | 包含 Web 界面 |
| 自己构建或别人给你的版本文件 | `scripts/build_release.sh`，再运行 `sh packaging/install.sh --source dist` | 自己打包 | 构建 Web 需要 pnpm；安装时不需要 |
| 源码目录 | `sh packaging/install.sh --source /path/to/Orange-agent` | 跟踪本地代码 | 只用 uv 构建；源码目录运行过 `scripts/build_web.sh` 才有 Web 界面 |
| git | `sh packaging/install.sh --source git+https://github.com/BennettL569/Orange-agent[@REF]` | 开发者 | 用 git 克隆（仓库已公开，不需要登录），再像源码目录一样构建：**不含 Web 界面**（构建产物不提交到 git） |

无论哪种方式，安装结果都一样：Orange 有自己的运行环境 `~/.orange/runtime/env`（它的 Python 在
`~/.orange/runtime/python`），每个第三方软件包都按 `uv.lock` 记录的 sha256 校验，`orange` 命令链接到
`~/.local/bin`。系统里的其他东西都不会被改动。

**目前还没有发布 GitHub release。** 默认来源是 GitHub release v0.1.0，它还没有发布。在此之前，
`sh packaging/install.sh` 会停下来并列出其他安装方式：源码目录或版本文件（`--source`）。详见
[packaging/README.md 的「Installing without a published release」](packaging/README.md#12-installing-without-a-published-release)。

**国内网络**：加 `--mirror cn`，uv、Python 解释器和 Python 包都改从国内镜像下载（清华 TUNA PyPI、npmmirror），
校验和照常核对；镜像设置会被记住，下次升级时沿用。也可以用 `--pypi-mirror`、`--python-mirror`、`--uv-mirror`
单独指定。详见[使用教程 1.1 节](docs/user-guide/zh-CN.md#11-国内网络使用镜像)。

```sh
sh packaging/install.sh --mirror cn --source <dist 文件夹或源码目录>
```

**更新**：Orange 从不自动更新。`orange self check` 查看有没有新版本（默认 stable 通道，`--beta` 包括预发布版本）；
`orange self update` 先询问，然后备份 `~/.orange` 和你的工作空间，用该版本经过校验和核对的安装脚本安装新版本，
再迁移工作空间。更新失败时，已安装的 Orange 保持原样。自动检查默认关闭（`orange config set --app updates.auto_check true`
让本地服务大约每天检查一次）；检查发现新版本时会提醒你。详见[使用教程 16.5 节](docs/user-guide/zh-CN.md#165-更新-orange)。

**卸载**：删除 `~/.orange/runtime/` 和链接 `~/.local/bin/orange`。`~/.orange` 里的其他内容是你的设置、工作空间
登记表和备份，按需保留。2026-12 之前的安装（uv tool 方式）用 `uv tool uninstall orange-cli` 删除。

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
orange model set --app orchestrator        dashscope:deepseek-v4.1-flash
orange model set --app direction_clarifier dashscope:deepseek-v4.1-flash
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3        # 最好与 explorer 不同家族
orange model set --app venue_assessor      dashscope:qwen-max
```

同一个模型在不同服务商那里的 id 可能不同：DeepSeek V4.1 Flash 在百炼是 `deepseek-v4.1-flash`，在 DeepSeek 官方接口是
`deepseek-flash`。请以 `orange model list --provider <服务商>` 列出的 id 为准。

**评审团（judge）** 至少需要 3 个模型，且来自至少 2 个家族：

```sh
orange config set --app models.panels.judge '["dashscope:deepseek-v4.1-flash", "moonshot:kimi-k3", "dashscope:qwen-max"]'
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
| `orange init [路径] [--name] [--locale en\|zh-CN] [--no-git] [--download-ccf]` | 创建工作空间 |
| `orange direction set [文本] [-f 文件] [-e]` / `show` / `scan` / `select 1,3` | 设置方向、查看清单和子方向、领域扫描、选择子方向 |
| `orange explore start [--hours] [--budget] [--max-rounds] [--depth quick\|standard\|deep] [--follow]` | 开始一个自动探索窗口 |
| `orange explore status [--job] [--follow]` / `pause` / `resume` / `cancel` / `report [作业]` / `orphaned` | 查看进度、控制探索、阅读报告、处理孤立作业 |
| `orange point add "一句话想法" [--title --hypothesis --method --dataset --paper DOI\|arXiv\|标题\|PDF路径 --venue] [--yes] [--no-wait] [--no-draft]` | 添加研究点：Orange 起草卡片，你确认后才核验 |
| `orange point confirm P0011,P0012` / `edit P0007 [--hypothesis …]` | 确认卡片草稿、修改卡片字段 |
| `orange point import 笔记.md\|论文.pdf\|- [--venue] [--max N]` | 从笔记或 PDF 批量导入研究想法（去重后成为草稿） |
| `orange point list [--status] [--origin agent\|user] [--all] [--sort]` / `show P0007` | 列出、查看研究点 |
| `orange point verify P0007 …` / `select P0007 --venue …` / `archive` / `restore` / `pin` / `unpin` | 验证、选定、归档、恢复、置顶 |
| `orange point fix P0007 D3 [--undo]` | 勾掉推理检查列出的一条待修正项（只改数量，不改结论） |
| `orange point rate [P0007]` / `orange point archive P0007 --reason "…" [--never-again]` / `orange point judgement` | 盲评或评价研究点、带理由归档、查看会告诉探索者的内容 |
| `orange exp plan P0007` / `edit` / `lock` / `check` / `assign R0001 …` / `metric P0007 accuracy --is acc` / `verdict` / `export` | 实验计划书：起草、定稿、与导入的结果对照、说明某次运行或某个值是什么、写下结论、导出 |
| `orange point start P0007` / `stage` / `complete` / `pause` / `resume` / `purge` | 选定后的工作阶段、完成、暂停、彻底删除已归档的点 |
| `orange point rescore [P0007 …] [--budget] [--yes]` / `review-score P0007 C --note …` / `assess P0007 --venue …` | 按当前评分规则重评、复核分歧分数、按期刊精细评估 |
| `orange point sync P0007` | 导入你对 `points/P0007-*/point.md` 的修改 |
| `orange inbox [--all]` / `orange answer Q0003 [文本] [--option N]` | 查看并回答问题 |
| `orange venue list [--kind tier\|venue] [--search]` / `show ID` | 期刊 / 等级画像 |
| `orange venue profile new` / `edit` / `check` / `copy` / `delete` / `export` / `import` | 自建画像 |
| `orange venue import 名单.csv --system … --edition …` / `rank 查询` / `download ccf\|doaj` / `facts 查询` / `data` | 导入分级名单（留在本机）、离线查等级、按需下载公开名单、OpenAlex 信息 |
| `orange venue target add ID [--priority primary\|secondary\|fallback]` / `remove ID` / `list` | 管理项目的目标期刊 |
| `orange ref list` / `show` / `add` / `import 文件` / `verify` / `from-point` / `confirm` / `remove` / `check-retractions` / `fetch` / `text` | 参考文献库：添加并核验、导入文献列表、手动确认、撤稿复查、开放获取全文 |
| `orange kb add 路径 [--scope project\|user]` / `list` / `status` / `refresh` | 知识库包与文件、索引状态、立即为改动文件建索引 |
| `orange skill add 路径 [--scope project\|user]` / `list` / `override` / `diff` / `keep` / `check` / `confirm` | Skill：安装、覆盖内置 Skill、对比差异、确认脚本 |
| `orange paper new` / `list` / `show` / `values` / `lint-numbers` / `cite-check` / `build` / `mark` | 论文项目：账本数值、数字检查、引用闸门、安全编译、状态管理 |
| `orange paper write` / `outline` / `refs` / `accept-ref` / `dismiss-ref` / `progress` / `report` | 写作任务：大纲确认、逐节写作、推荐文献、进度与报告 |
| `orange template add 文件.zip` / `list`；`orange paper format W1` | 添加官方模板；设定论文的投稿目标、模板、页数上限、是否印作者姓名 |
| `orange paper export-word W1 [--reference-doc 模板.docx] [--csl 样式.csl]` | 导出 Word（.docx）：用你自己装的 Pandoc（3.1 或更新），列出与 PDF 不同的地方 |
| `orange paper cite-support W1 [--estimate \| --show]` | 引用支撑检查：先看预计调用次数，再开始 |
| `orange paper review [--panel]` / `reviews` / `accept-review` / `review-external` / `pack` | 投稿前自查、审阅别人的稿件、导出写作包 |
| `orange lint-numbers W1` | 同 `orange paper lint-numbers`：找出不是来自证据账本的数字 |
| `orange run import 结果文件夹` / `list` / `show` / `mark` | 导入在别处算好的实验结果，查看并标记 for_paper / void |
| `orange data import` / `register` / `list` / `show` / `edit` / `rehash` / `remove` / `manifest` | 数据集登记（来源、许可、版本）与 SHA-256 清单 |
| `orange figure chart` / `redraw` / `register` / `list` / `show`；`orange table generate` / `list` / `show` | 从证据账本生成图表；记录在别处做的图的来源 |
| `orange repro export (--paper W1 \| --run R1 …) [--out] [--zip] [--no-code]` | 导出复现包 |
| `orange compute list` / `add` / `remove` / `test` / `default` | 登记计算服务器、测试 SSH 连接（不在其上启动作业） |
| `orange budget [--by role\|stage\|point\|model\|day]` / `budget report` / `budget raise 金额 [--job]` | 查看花费、成本报告、追加预算 |
| `orange provider list [--policy]` / `add` / `key` / `test` / `self-hosted` / `zdr` | 模型服务商与 API 密钥；自托管、零数据保留标记 |
| `orange model list [--provider]` / `set 角色 服务商:模型 [--app]` / `panel` / `fallbacks` / `routing` | 模型目录、角色路由、评审团与备用模型 |
| `orange api list` / `add` / `enable` / `disable` / `test` | 文献等非模型 API（OpenAlex、Crossref、Unpaywall、Semantic Scholar 等） |
| `orange config show [键] [--app]` / `set 键 值 [--app]` / `reload` | 查看或修改项目 / 全局设置；重新读取手改的 `orange.toml` |
| `orange chat list` / `show` / `rename` / `delete` | 与网页共享的对话会话 |
| `orange privacy dataflow [--all]` / `crash-reports`；`orange permissions show` / `mode` / `reviewer` / `rule add\|remove` | 数据流报告、本地崩溃报告；对话助手权限 |
| `orange component list` / `status` / `install` / `cancel` / `remove` | 可选组件：本地嵌入 / 重排模型、MinerU、GROBID、TeX Live 镜像 |
| `orange history [-n N]` / `orange rollback 版本 [--yes]` | 版本历史与回滚（先保存当前状态） |
| `orange export [-o 路径] [--include-git]` / `orange import 压缩包 [文件夹] [--new-id] [--no-git]` | 导出工作空间 zip（不含缓存、PDF 和实验代码）/ 从压缩包恢复 |
| `orange cache show` / `move [--back]` | 查看 / 移动工作空间缓存（同步盘、外接盘时放本机） |
| `orange workspace list` / `remove 项目 [--yes]` | 查看项目列表；把项目移出列表（不删除、不改动项目文件） |
| `orange workspace new-id [文件夹] [--yes]` | 给复制出来的项目文件夹换一个自己的 ID，使它成为独立的项目 |
| `orange web [--no-open]` | 打开 Web 看板（使用一次性登录链接） |
| `orange server start` / `stop [--force]` / `status` | 管理本地服务 |
| `orange doctor [--rebuild]` | 检查安装、工作空间和服务；`--rebuild` 从事件日志重建状态 |
| `orange migrate [--dry-run] [--all]` | 检查并迁移工作空间格式版本（先备份） |
| `orange self check` / `update [--beta] [--version V] [--dry-run]` / `backup` | 查看有没有新版本 / 备份、安装新版本并迁移工作空间（先询问）/ 备份 `~/.orange` 和工作空间 |

## Web 界面

`orange web` 会在需要时启动本地服务，然后用一次性登录码打开浏览器。登录码换成 HttpOnly cookie 后立即失效，
token 不会出现在 URL 或日志里。`orange web --no-open` 只打印链接。

页面：工作空间列表、概览、研究点（看板与详情）、论文（列表与每篇详情）、文献库、数据与图表、实验数据（运行列表与
详情）、收件箱、探索面板、研究方向、对话、版本历史、设置。界面语言可在中英文之间切换，支持浅色 / 深色主题，
数据通过 SSE 实时更新。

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
├─ experiments/       导入的实验运行记录
├─ results/           figures/、tables/
└─ papers/            论文项目与写作包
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
  研究方向和研究点的内容只会发给你配置的模型服务商。只有在你要求时（`orange self check|update`、网页上的“立即检查”）
  或打开 `updates.auto_check` 后，Orange 才会读取版本发布列表，请求里不带任何关于你的信息。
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

Orange 采用 [Apache-2.0](LICENSE) 许可证。所有依赖都按“与 Apache-2.0 兼容”的标准挑选，并由
`scripts/check_licenses.py` 在 CI 里检查（规则见 [docs/dev/CI.md](docs/dev/CI.md)）。从其他项目移植的代码和内容保留各自的
许可证，记录在 `third_party/` 和 [docs/porting/](docs/porting/) 中。模型目录数据来自 [models.dev](https://models.dev)（MIT）。
