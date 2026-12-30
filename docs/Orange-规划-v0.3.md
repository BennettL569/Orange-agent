# Orange 学术研究 Agent：技术规划 v0.3

> 日期：2026-11-27
>
> **v0.3 更新内容**：根据你的决定，确定了四件事：基座采用自建 Pydantic AI；CLI 采用“子命令 + Web 为主”；学科范围定为 CS/AI + 数据科学 + 计算类理工科；M1 先做研究点引擎。另外新增 D1′“移植与参考重构清单”（基座可以大改，其他项目的优点可以移植），并按以上决定重排了路线图。
>
> 依据（共 27 个子 agent 参与）：
> - 第一轮：6 个方向的技术调研，每份调研都由一个独立 agent 对照 GitHub、PyPI、官方文档等一手来源核查。
> - 第二轮：对 7 个入围基座浅克隆源码，逐条核对需求，再由 3 位评审从不同视角交叉打分。
> - 第三轮：3 位审查员从“需求覆盖”“与证据是否一致”“工程可行性”三个角度审查本文，v0.2 已吸收审查意见。
> - 第四轮：v0.3 改为以 Pydantic AI 为基座后，又由 2 位审查员复核前后一致性和移植清单的证据，55 处修正已全部吸收。
>
> 说明：版本、日期、许可均以 2026-11-27 为准。标注“未核实”的内容，动手前需要再确认。

---

## 0. 一页结论

**推荐的总体形态**
1. **基于 Pydantic AI v2 和 Harness 的 agent 能力（MIT）自建 Orange，基座可以大改，其他 agent 的长处可以移植。** 不从零写 agent 循环，也不整体照搬某个“AI 科学家”项目。研究点、期刊评估、实验证据账本、知识库、7 阶段流水线这些 Orange 独有的状态和逻辑，都放在 **Orange 自己的领域层（orange-core）**，通过 `AgentRuntime` 接口与运行时隔开。OpenScience、DeerFlow、Hermes、OpenCode、AgentScope、EvoSkills 等项目的优点，按许可分别直接移植或参考重构，见 D1′。
2. **一个本地服务（Server），多个客户端。** CLI 和 Web UI 都连接同一个本地服务，桌面壳放到以后再做。
3. **一个项目对应一个文件夹。** 结构化状态以 `.orange/events/` 下的追加式事件日志为准；查询用的 `state.db` 是由日志生成的数据库，可以随时重建。各类文件以谁为准，见 5.1 的“文件权威性规则”。
4. **评估要如实，不能夸大。**
   - 新颖性和期刊适配只给“分级结论 + 证据 + 差距清单”，不给录用概率。
   - 论文里的每个数字都必须能追溯到某次实验运行，每条引用都必须通过存在性核验。
   - 这是 2026 年学术界的硬约束：ICLR 2026 直接拒收含幻觉引用的投稿，ICLR 2027 强制要求单独的 AI 使用披露章节。
5. **先做研究点引擎，再做全流程（已确定）。** 按自下而上估算，全量 MVP 约需 47–72 人周。拆成 M1a（研究点引擎，约 28–40 人周，其中节点 1 约 12–16 人周就能先用起来）和 M1b（实验与写作，约 19–32 人周；与 M1a 相加等于 47–72 人周），见第 6 节。

**决策一览**（✅ 为已确定。详见第 4 节；第 8 节是完整问题清单，没回答的题按推荐默认值推进）

| # | 决策 | 结论 / 推荐 |
|---|---|---|
| D1 | 基座 | ✅ **自建：Pydantic AI v2 + 部分 Harness 模块 + DBOS**，可以大改，并移植其他项目的优点（D1′） |
| D2 | 改造深度 | ✅ 不整仓分叉。Pydantic AI 和 Harness 以库方式依赖；需要大改的模块拷进 `third_party/` 后自由魔改，其他项目的优点按 D1′ 移植 |
| D3 | 领域层用什么语言 | ✅ Python（随 D1 选 C 确定） |
| D4 | GUI 形态 | ✅ CLI 用子命令；以本地 Web 端为主，以后再加 Electron 桌面壳；交互式对话终端（TUI）放到 M2 |
| D5 | 长任务持久化 | ✅ DBOS（Python，SQLite，系统库放在本机），使用它和 Pydantic AI 的官方集成；后台提问通过收件箱和 `DBOS.recv()` 实现 |
| D6 | 模型接入层 | 自建 Model Registry：原生适配器和兼容适配器，加 models.dev 模型目录 |
| D7 | 实验执行 | M1 支持本地环境（uv，R/Julia 用 pixi，MATLAB 用本机许可，或改用 Octave）和 SSH 远程 GPU；Docker 和开源仿真软件放到 M2 |
| D8 | 知识库 | 文件是事实来源，索引可以重建；通过 Orange 自己的 `Retriever` 接口检索 |
| D9 | 期刊分级数据 | 只内置开放数据；受版权保护的榜单由用户导入；每个字段都标明来源和版次 |
| D10 | 论文源格式 | 以 LaTeX 为主，另设 Word 通道 |
| D11 | 评估粒度 / 审稿方案 / AIGC 立场 | 粗筛加精评两层都做 / M1 先做方法审稿和引用审稿，M2 升级为多模型审稿团 / 透明优先（另有两个选项供你选） |
| D12 | Orange 自身的许可 | 先自用，但所有依赖都按“和 Apache-2.0 兼容”的标准挑选 |

---

## 1. 需求解读与边界

### 1.1 需求到模块的映射

| 需求 | 主要模块 | 备注 |
|---|---|---|
| R1 内置与用户自管的知识库、Skill | Skill 加载器、知识库包、`Retriever` | 分 4 层：内置、组织、用户全局、项目 |
| R2 长时间自动寻找研究点 | 探索任务（持久化长任务）、多个子 agent、小实验执行器、推理验证 | 按轮次推进，有预算和止损，能断点续跑，提供探索面板和报告 |
| R3 按目标期刊或等级做判断 | 期刊画像知识库、期刊评估 agent（Venue Assessor） | 给出分级结论和差距清单；保存条件是“任一所选目标达到要求”，见 5.4 |
| R4 研究点管理 | 研究点状态机、看板、CLI 子命令 | 删除默认是软删除；支持一句话添加研究点 |
| R5 用户添加的点自动或手动验证 | 状态机 `unverified → queued`，由设置控制 | 支持批量验证；验证深度分快速 / 标准 / 深入三档 |
| R6 不清楚就问，不乱猜 | 类型化问题对象、提问收件箱、写死在代码里的阻塞判定规则 | 只阻塞相关的那个研究点；设置项 `ask_policy` 控制提问的严格程度 |
| R7 7 阶段流水线 | 流水线引擎（确定性代码） | 阶段和迁移规则写在代码里，不依赖对话历史 |
| R8 多个子 agent | 基座的子 agent 能力，加 Orange 的编排层 | 每个角色对应一种任务类型，每种任务类型对应一个模型 |
| R9 CLI 与 GUI；工作空间初始化 | Orange Server、`orange init` | 目录见 5.1；CLI 命令见 5.2.1 |
| R10 API 与模型管理 | Model Registry（模型目录、Provider、角色路由），以及非模型类 API 的凭据 | 三级覆盖：应用默认、项目、任务 |
| R11 英文为基础，完整中文化 | 共用的 ICU 词条、三个独立的语言设置 | 界面语言、agent 输出语言、论文语言分开设置 |

你说的“agent 项目缓存、数据、论文、实验文件（模型、代码）、参考文献”几个文件夹，对应关系如下：
- agent 项目缓存 → `.orange-cache/`（可以删除）。另有 `.orange/` 存放项目状态，不能删除。
- 数据 → `data/` 和 `results/`
- 论文 → `papers/`
- 实验文件 → `experiments/`
- 参考文献 → `references/`

### 1.2 我对需求的理解，以及需要你确认的地方
- **R2 的“推理或小型实验验证”**
  - 计算类研究点可以真跑小实验。小实验的默认上限见 5.3。
  - 做不了廉价实验的点（比如需要大规模训练），以及理论类、方法论类的点，走“推理验证”：文献证据链、理论推导、反例搜索，再由多个模型家族各自列出缺陷、互相核对致命缺陷。界面上写明“推理未发现致命缺陷；待修正 n 项”，和“已验证（实验）”区分开。
  - 湿实验、临床、问卷类研究，agent 只能做到“设计并论证”，没法真正执行。
  - ✅ **首发学科：CS/AI + 数据科学 + 计算类理工科**，后者包括数值仿真、计算力学、计算物理和化学、信号与控制、优化、统计建模等。计算类理工科的小实验会用粗网格、小体系或更少的时间步，把规模压进上限。需要商业软件（COMSOL、ANSYS 等）或长时间仿真的点，先走推理验证，并附上“升级成实验验证需要的最小实验”。
- **R3 的“最低期刊标准”**
  - CCF、JCR 分区、北大核心、中科院分区是互相独立的评价体系，彼此之间没有统一的高低顺序，所以没法定义一个“全局最低等级”。
  - 因此规则是：研究点只要在**任一**所选目标上达到“边缘”或以上（设置里可以改成“达标”），就会被保存。只有同一体系内的等级（比如 CCF-A 和 CCF-B）才比较高低。完整规则见 5.4。
- **R3 的判断不可能很精确。** 目前公开的最好的自动审稿系统，在 NeurIPS 类数据上也只有约 69% 的平衡准确率，而且只有 ML 会议有公开数据可以用来校准。所以界面上只给分级结论，并标明置信度。
- **R6 的严格程度**
  - 哪些缺口算“阻塞”，由**写死在代码里的规则**判定，不交给 agent 自己决定，见 5.6。
  - 你可以选 strict 模式，让所有缺口都必须提问。
  - agent 不允许写入没有依据的假设。

---

## 2. 2026 年 11 月影响决策的技术现状（已核查，个别处标注“未核实”）

**Agent 生态**
- **Agent Skills（SKILL.md）已成为通用标准。** Anthropic 于 2026-10-22 把它捐给了 Linux 基金会下的 Agentic AI Foundation（AAIF）。几乎所有基座和框架都支持 SKILL.md，所以“是否支持 Skill”已经拉不开差距。Orange 的 Skill 一律采用这个标准格式。
- **MCP 规范 2026-07-28 版**：核心改为无状态，新增多轮往返请求 MRTR（用于工具执行中途向用户提问），Tasks 成为扩展，Sampling、Roots、Logging 被弃用。各基座对 MRTR 和 Tasks 的支持情况**未核实**，所以不能把主协议押在这些新特性上。
- **ACP（Agent Client Protocol）**：当前为 v1.22.0，v2 已进入 beta。接入方有 Zed、JetBrains、Obsidian、Zotero 插件等。
- **框架普遍“harness 化”**：Deep Agents、Pydantic AI Harness、Strands、MAF、AI SDK 7、ADK 2.0 都内置了规划、文件系统、记忆、子 agent 和上下文压缩。
- **供应链事件频发**：LiteLLM 在 2026-03-24 和 2026-10-21 两次被投毒；Microsoft Agent Framework 在 2026-11-17 被上传了带窃密代码的恶意版本，仓库已暂时下线。所以**所有依赖都要哈希锁定、延迟升级**。
- **停更和许可陷阱**：
  - 停更：Roo Code 已归档；Continue 停止维护；Daytona 已闭源并归档；Gemini CLI 于 2026-06-18 停止个人用户服务，转向 Antigravity CLI（后者是否闭源未经一手核实）。
  - 许可：Crush 用 FSL；Open WebUI 带品牌条款；LobeHub 的派生作品需要商业授权；Cherry Studio 是 AGPL；Claude Code 是专有软件。

**AI 科研系统**
- **领先系统转向调度编码 agent。** 2026 年领先的 AI 科学家系统已经不再自己写 LLM 循环，而是**把编码 agent 当作执行者来调度**，例如 Sakana AI-Scientist-v3（2026-10，Apache-2.0）、DeepScientist、InternAgent-1.5。
- **真实成功率很低。**
  - DeepScientist：约 2 万 GPU 小时、约 10 万美元的投入，最后只有约 2% 的“已验证想法”真正带来进展。
  - “想法到执行”差距研究：LLM 想法被执行后，得分下降明显多于人类想法。
  - RINoBench：LLM 的新颖性判断不可靠。
  - 因此 Orange 的评分**要看重证据，不能只看“听起来新”**。
- **许可在收紧，有些项目只能借鉴设计、不能拷代码**：
  - Sakana v1/v2 改用 RAIL 类许可，要求 AI 生成内容必须披露，并且这项义务会传递给下游；
  - CycleResearcher 禁止一切商用；
  - DeepReviewer 的模型权重单独使用受限许可；
  - Denario 是 GPL-3.0。

**学术出版环境**
- **期刊分级数据**：
  - 中科院期刊分区表从 2026 年起停止发布，2025 版是最终版；平台和 API 已于 2026-09-30 关闭。
  - 第三方的“新锐期刊分区表 2026”于 2026-03-24 发布，但各高校认不认、认哪套并不统一。
  - CCF 推荐目录第 7 版于 2026-03-31 发布；JCR 2026 于 2026-06-17 发布。
- **幻觉引用被严格追责**：
  - ICLR 2026 直接拒收确认含幻觉引用的投稿；
  - ACL 2026 在定稿检查中发现 100 多篇已录用论文引用了不存在的文献（后来改为要求按常规流程重新提交）；
  - arXiv 于 2026-05 宣布：有确凿证据并经分区主席确认后，最多封禁一年，可以申诉。
- **AI 披露要求在分化**：
  - ICLR 2027 强制要求单独的 AI 披露章节；
  - Elsevier 要求投稿时另附 AI 声明；
  - IEEE 和 Springer Nature 对“仅用于润色”有不同程度的豁免。
  - 所以**披露规则要做成可以更新的数据，不能写死在代码里**。
- **文献 API 在收紧**：
  - OpenAlex：免费 key 每天 1 美元额度（约 1000 次搜索）；不带 key 每天约 0.1 美元；语义搜索在所有档位都限制为每秒 1 次。
  - Crossref：公共池从 2025-12-01 起降速。
  - arXiv：约 3 秒才能发 1 次请求。
  - Semantic Scholar：许可只允许非商业的研究和教育用途。
  - 所以通宵跑的自动探索必须有缓存、本地镜像和预算控制。

---

## 3. 总体架构

```
┌──────────────────────────── 客户端 ─────────────────────────────┐
│ orange CLI │ Web UI（浏览器）│ 桌面壳（以后）│ 可选：通过 ACP 接入 Zed / Obsidian / Zotero │
└──────────────┬──────────────────────────────────────────────────┘
               │ Orange 自己的 API：REST（OpenAPI）+ 事件流（SSE：AG-UI 聊天事件 + OrangeEvent 领域事件）
┌──────────────▼──────────────────────────────────────────────────┐
│ orange-server（每台机器一个进程，只监听 127.0.0.1，可同时打开多个工作空间）│
│  ├─ 流水线引擎：7 个阶段 + 研究点状态机（确定性代码，状态迁移写成纯函数）│
│  ├─ 持久化作业（DBOS）：探索、验证、实验、写作、审稿                     │
│  ├─ 提问收件箱（R6）│ 预算账本 │ 机器级资源调度（GPU / 并发 / 限流）      │
│  ├─ Model Registry（R10）│ API 凭据管理（只存在系统钥匙串里）            │
│  └─ orange-runtime：AgentRuntime 接口 ── Pydantic AI v2 + Harness 实现   │
│        （Orange capability、子 agent、Skill、AskUser、AG-UI、DBOS 官方集成）│
├────────────── orange-core 领域层（Python，不依赖任何基座）───────────────┤
│ 文献检索 │ Retriever/知识库 │ 新颖性检查 │ 期刊评估 │ 实验执行器 │ 证据账本 │
│ 写作/编译 │ 引用核验 │ 审稿 │ 图表 │ Zotero 同步                          │
├────────────── 执行层（RunSpec 接口）────────────────────────────────────┤
│ 本地 uv 环境 + OS 沙箱 │ SSH 远程 GPU │ Docker（M2）│ Slurm/SkyPilot/Modal（M3）│
└────────────── 工作空间：一个项目 = 一个文件夹（见 5.1）───────────────────┘
```

**核心原则**
1. **领域状态归 Orange，执行交给基座。** 基座里的 agent 只能通过工具读写领域状态。对话历史不算状态。
2. **流程用确定性代码写，判断交给模型。** 阶段迁移、预算检查、阻塞判定、门槛判断都写在代码里；只有“这个点新不新”“这一段怎么写”这类判断才交给 LLM。
3. **防编造是硬约束。**
   - 论文里的数字只能来自证据账本（另有正文数字扫描，见 5.10）；
   - 引用只能来自已核验的文献库；
   - 图表只能由代码根据数据生成。
4. **运行时隔离**：只有 `orange-runtime` 能 import pydantic_ai 和 pydantic_ai_harness，用 import-linter 在 CI 里强制检查。领域层只依赖 `AgentRuntime` 接口和契约测试。这样 Harness 的 0.x 变动、Pydantic AI V3 的变动都只影响一个包；以后想换别的运行时，也只改这一个包。

**协议细节**
- 流式事件用 JSON Schema 定义（`schemas/events/`），由它生成 TS 和 Python 的类型代码。
- 每个事件带递增的 `seq` 序号。客户端断线重连后，用 `Last-Event-ID` 补齐漏掉的事件。
- 客户端连接时先请求 `GET /api/version`。服务端返回 `api_version` 和 `min_client_version`；版本不兼容时，提示用户升级。
- 研究点等可编辑对象带有 `revision` 字段，写入时做乐观并发检查。如果 CLI 和 Web 同时修改同一个对象，后提交的一方会收到 409，并提示刷新。

---

## 4. 决策点与选项

### D1 基座选哪个开源 agent（✅ 已确定为 C，见本节末尾）

**第一轮推荐被推翻了。** 第一轮调研看好 OpenCode，读完源码后它掉到了第 5 名，原因如下：
- 第二轮读到的源码（root.tsx）显示，第三方 GUI 插件只能在桌面端加载，Web 端只运行内置插件。这和第一轮核查的结论相反，以读到的源码为准。
- TUI 和 CLI 完全没有 i18n。有一个 28 个文件、约 1,550 行的中文化 PR，因为“需要拆分”被关闭了；上游的 i18n 跟踪 issue 仍然开着。
- “OpenCode” 这个品牌名硬编码在大约 195 个文件里。
- 上游每天约 65 个提交。
- 技术栈是 TS/Bun/Effect，离 Python 科研生态太远。

**评审打分**：每个候选的源码由一个 agent 浅克隆，逐条核对 R1–R11；再由 3 位评审各从一个视角打分（0–10 分）。

| 候选（集成方式） | 需求覆盖 / 上线速度 | 长期维护 / 风险 | 科研适配 / 架构 | 平均 | 评审给出的 MVP 工作量（人周，1–2 人） |
|---|---|---|---|---|---|
| **AgentScope 2.0**（锁定版本的 Python 库，UI 组件拷入） | 7.0（第 2） | 6.5（第 2） | 6.7（第 3） | **6.7** | 档案估算 13–22；评审认为偏乐观，实际约 18–28 |
| **Hermes Agent**（插件 + Orange profile） | **7.5（第 1）** | 6.0（第 3） | 6.4（第 4） | 6.6 | 16–28，不含白标桌面分叉，也不含缺少钩子时等上游合入的时间 |
| **自建**：Pydantic AI v2 + Harness + DBOS | 4.0（第 7） | **8.0（第 1）** | **7.6（第 1）** | 6.5 | 22–36，评审建议再加 4–8，补 agent 交互体验 |
| OpenScience（硬分叉） | 6.0 | 2.5 | 7.1 | 5.2 | 22–40 |
| OpenCode v2（薄分叉） | 5.0 | 4.5 | 4.9 | 4.8 | 20–34，不含持续 rebase |
| EvoScientist（两个仓库都要分叉） | 5.5 | 3.0 | 5.5 | 4.7 | 20–36 |
| DeerFlow 2.x（基于发布版本的轻量分叉） | 4.5 | 3.5 | 5.8 | 4.6 | 20–36 |

注意事项：
- 三位评审各自的首选分别是：Hermes（需求覆盖视角）、自建（长期维护视角）、自建（科研适配视角）。**没有一位把 AgentScope 列为首选**。它的平均分最高，是因为在三个视角下都没有掉出前三。
- 表里的工作量只包含“基座集成 + 基础质量的 R1–R11”。按第 6 节自下而上的估算（C 方案，含计算类理工科），全量 MVP 约 47–72 人周。

**选项详情**

**A. AgentScope 2.0：以锁定版本的 Python 库方式依赖，UI 组件一次性拷入**（v0.2 的推荐；v0.3 未采用，但它的 Web 组件和 RAG 设计列入了 D1′）
- 优点：
  - Apache-2.0；由阿里通义实验室维护；36.8k star，约 250 名贡献者；v2.0.0 于 2026-05-25 发布，之后约两周一版。
  - Python ≥3.11，**领域层和 agent 跑在同一个进程里**。
  - 自带 agent 服务（FastAPI REST + SSE），包括：多会话；Agent Team（leader 分派任务，成员并发执行）；调度器和唤醒；后台任务；**内置 RAG 知识库服务**（解析 PDF、DOCX，后端可选 Qdrant 或 Milvus-lite，是所有候选里唯一现成的知识库）；MCP 和 Skill Hub；权限模式（EXPLORE 只读、BYPASS 自治）；AskUser 人机协作。
  - GoalPipeline（执行者和验证者循环）、SOP（带验证者，运行状态可持久化，目前是实验性功能）适合拿来做研究点验证。
  - React Web UI 的中英文词条完整（908/908 个键）。
  - 原生支持国内模型：DashScope/Qwen、DeepSeek、Kimi、火山、MiniMax，GLM 通过 DashScope 接入；同时支持 OpenAI 兼容接口、Anthropic、Gemini、Ollama。有中文文档和中文社区。
- 缺点：
  - **没有 CLI 产品**：自带的 console 和 TUI 只是进程内的调试界面，Orange 要自己写 CLI。
  - **没有“项目 = 文件夹”的概念**，需要自己写 ProjectWorkspaceManager。
  - **子 agent 模板没有 model 字段**，队员会继承 leader 的模型，按角色选模型需要打补丁，或者借助 ModelRouterMiddleware。
  - Python 一侧没有 i18n。
  - **没有持久化工作流引擎，也没有研究类原语**。DBOS 官方集成里没有 AgentScope，所以得自己给每次模型调用、工具调用包一层 DBOS step（v0.2 在 D5 里为此设计过“Agent 步骤契约”；v0.3 改选 C，直接用官方集成，这部分已删除）。
  - 补丁版本里也会出现行为变更：2.0.12 删除接口一事，在发布说明里写得很清楚；2.0.8 和 2.0.10 的破坏性变更证据不足，可能只体现在代码 diff 里。
  - **本地安全默认值弱**：只靠 X-User-ID 头识别用户；示例配置是 CORS `*`、绑定 0.0.0.0；凭据明文保存。见 5.17。
  - **UI 契约锁定**：如果拷入的 UI 直接对接 AgentScope 的会话协议，以后换基座时 UI 必须重写。所以规定 UI 只对接 Orange 自己的事件协议，代价是要多写一层翻译。
  - 拷入的 UI 主要是聊天界面，看板、证据、实验、论文这些页面都得自己写。
  - 上游的重点在语音、实时和 IM 渠道。
- 适合：Python 团队；想最快拿到一个完全属于 Orange 品牌的 Web 产品；用户主要在国内或主要用国内模型。

**B. Hermes Agent：插件 + Orange profile 发行版，不改核心**
- 优点：
  - MIT 许可；社区最大（266k star，约 6.8k 名贡献者）。
  - 同一个核心驱动 CLI、Ink TUI、Electron 桌面、浏览器 Webapp、OpenAI 兼容 API 和 ACP。
  - **CLI 和 TUI 的中文词条已经完整**（3,577/3,577 和 1,445/1,445），是所有候选里唯一终端中文开箱即用的。
  - 多 agent 能力最强：delegate_task 支持并行、嵌套、中途转向、输出 schema、worktree 隔离、按路由选模型；Kanban 是持久化的 SQLite 任务 DAG，带 Auto/Manual 编排。Auto/Manual 的交互模式可以借鉴给 R5，但它的存储不宜直接拿来存研究点。
  - 插件注册的每种任务类型会自动出现在模型设置里，正好对应 R10。
  - 执行后端有 docker --gpus、Modal、SSH。
  - 自带 research-paper-writing 等 Skill。
  - 能推送到 28 个消息平台，包括飞书、企业微信和微信。
- 缺点：
  - 定位是个人助理，状态都放在 `~/.hermes`，不在项目文件夹里。
  - **界面上到处是 “Hermes”**。上游 main 分支自 2026-10-28 以来已有 17,318 个提交（约每天 577 个），连“只分叉桌面端”都做不到，所以实际形态只能是“Hermes 上的 Orange 插件”。
  - **书面的兼容承诺只覆盖原生 Python 插件**。桌面端的 plugin-sdk 被官方明确称为“composition seams, not a public plugin ABI”，不承诺兼容。弃用窗口是两个小版本，约 6 周。
  - 有三套互不相干的 UI 插件体系；Web Dashboard 的中文覆盖只有约 87%。
  - **核心只支持 Python 3.14**，Orange 的领域层最好作为独立的 uv 进程运行。
  - 代码量巨大，含测试约 300 万行 Python、120 万行 TS。
  - 和 Nous 的商业服务有耦合。
- 适合：接受 Orange 以 Hermes 插件或发行版的形态存在；交互式中文终端是硬性要求；看重多 agent 编排和远程 GPU。

**C. 自建：Pydantic AI v2 作核心，选用部分 Harness 模块，DBOS（SQLite）做持久化，Server、CLI、Web 都自己写**
- 优点：
  - 整套技术栈都是 MIT。
  - 架构最干净，和科研需求最匹配：领域层和 agent 同进程；**DBOS 有官方集成，每次 LLM 调用、每次工具调用都是一个检查点**。
  - 核心 v2 有书面承诺：小版本不做破坏性变更。
  - 支持 45 个 Provider，可以按委派选模型。
  - Web UI 可以拿 AgentScope 的 Apache-2.0 React 组件起步。
- 缺点：
  - 上线最慢，Server、CLI、Web、i18n、项目模型、知识库都要自己写。
  - Harness 还是 0.x，几乎每天发一版，而且每一版都锁定一个具体的 pydantic-ai-slim 版本。
  - **持久化执行下，AskUser 会挂起工作流，并杀掉正在运行的后台任务**（开放 issue），所以阻塞提问要改走 Orange 自己的收件箱。
  - V3 最早可能在 2026-09-23 之后发布，这个日期已经过了，所以随时可能到来。
  - 严格来说不算“以开源 agent 为基座”：Pax 只是 Alpha 阶段的编码 agent，也没有 i18n。
- 适合：更看重长期掌握架构，愿意多花时间。

**D–G 只借鉴，不作为基座**
- **OpenScience**（Apache-2.0，TS）
  - 研究方面的原语最强：autoresearch 循环（想法的期望值评估、止损条件、预算、唤醒、重启后恢复）、实验账本、算力控制面（本地、SSH、Slurm/PBS、Modal）、6 个文献连接器、投稿前的确定性预检。
  - 但它是 OpenCode 的硬分叉，约 27 万行只能跑在 Bun 上的 TS；只有 2 名主力维护者，近 30 天只有 23 个提交；必须注册账号、走 Ace 计费；登录后会话追踪默认上传；没有交互式 TUI。
  - 结论：**把它的 schema 和研究循环移植成 Python**。
- **EvoScientist**（Apache-2.0）
  - 产品形态和 Orange 最像，EvoSkills 里有 Elo 想法锦标赛、实验流水线、写作和对抗审稿。
  - 但它完全没有 i18n，服务端跑在 Elastic-2.0 许可的 `langgraph dev` 上，GUI 仓库只有 4 star，基本是一个人在维护。
  - 结论：**EvoSkills 作为内置 Skill 的种子**。
- **DeerFlow 2.x**（MIT，但依赖里有 Elastic-2.0 组件）
  - 人机协作最成熟；batch_task 带验收标准和重启恢复。
  - 但工作空间按线程放在 DEER_FLOW_HOME 下，要实现“项目 = 文件夹”，必须永久修改安全敏感的路径代码；本地没有 bash，也不能直通 GPU。
- **OpenCode v2**：只在团队精通 TS/Effect、并且以编码 agent 级别的 TUI 为核心时才值得考虑。

**✅ 已决定（2026-11-27）：采用 C，自建 Orange，以 Pydantic AI v2 为核心，选用部分 Harness 模块，用 DBOS（SQLite）做持久化。** 上面 A、B 的分析留作记录。

**为什么 C 站得住**
- 两位评审首选它。在“长期维护”（8.0）和“科研适配”（7.6）两项上它都是第一。
- 全栈 MIT，不需要分叉。
- DBOS 和它有官方集成，每次 LLM 调用、每次工具调用都是一个检查点，正好对应 R2 的通宵长跑。
- 代价是上线更慢：Server、CLI、Web、i18n 都要自己写。档案估算 22–36 人周，评审认为低估了 agent 交互体验（流式工具调用、审批、子 agent 树、提问收件箱、文件 / diff / PDF 视图、完整中文），建议再加 4–8 人周，合计约 26–44 人周；比 A（评审估约 18–28）多出约 8–16 人周，已计入第 6 节。
- 严格来说它不是一个“现成的 agent 产品”。但 Orange 直接复用了 Harness 里现成的 agent 能力（注意 Harness 在 PyPI 上仍标为 Alpha，版本 0.x，几乎每天发版，独立仓库已归档并迁入 pydantic-ai 主仓库），Pydantic 官方的 Pax（同样是 Alpha）也可以拿来做参考，所以不是从零起步。

**直接复用的 Pydantic AI / Harness 能力**（模块名以锁定的版本为准）
| Orange 需要 | 用什么 | 注意 |
|---|---|---|
| agent 循环、工具 | `Agent` + 自定义 capability（Orange 的研究点、知识库、期刊工具都做成 capability） | — |
| 子 agent（R8） | Harness `sub_agents`：SubAgents（可设用量上限、超时、按委派选模型）、TaskControl / DelegationTasks（进程内后台任务，可转向、回答、取消、恢复） | **在持久化执行下有限制**，见下文 |
| Skill（R1） | Harness `skills`（遵循 SKILL.md 标准，支持多目录，`duplicate_names='keep_first'`） | 按“项目 → 用户 → 内置”的顺序传目录，就能实现项目优先 |
| 提问（R6） | `AskUser(answerer=None)`，提问后暂停在 DeferredToolRequests | 只用在**前台会话**；后台作业走 Orange 的收件箱 |
| 模型（R10） | 45 个 Provider 模块（含 OpenAI 兼容、OpenRouter、Ollama、vLLM、DeepSeek、Moonshot、Alibaba、Zai）、ModelRouter / SelectModel、genai-prices 计价、spend_limits | 角色和模型的映射表由 Orange 自己维护 |
| 持久化（R2） | 核心的 durable_exec：DBOS（支持 SQLite）、Temporal、Prefect | 见 D5；Pydantic AI 的 DBOS 文档推荐生产环境用 Postgres，SQLite 单写入者方案要在 M0 实测 |
| 沙箱 | Harness `permissions`、`bubblewrap_sandbox`、`docker_container`，以及核心的 LocalWorkspace（`pydantic_ai/workspaces`） | macOS 上 GPU 的问题仍要在 M0 实测 |
| 流式输出到 Web | AG-UI 适配器（中断映射到 DeferredToolRequests） | AG-UI 是开放协议，聊天流可以直接用它 |
| 嵌入 | 核心的 `Embedder`（OpenAI、Google、Cohere、Voyage、Bedrock、sentence-transformers） | **没有向量库**，知识库用 D8 的 LanceDB |

**已知限制与对策**（来自评审核查）
1. **持久化执行下，AskUser 会挂起工作流，并杀掉正在运行的后台子任务**（Harness V1 跟踪 issue 尚未关闭）。另外，`forward_deferred_calls` 在 durable 模式或 task_control 下会被拒绝，默认的 InMemoryDeferredStateStore 也只能在同一个进程内恢复。对策如下：
   - 后台作业（探索、验证、实验）**不在运行中用 AskUser**。遇到阻塞时 step 返回 `NeedsInput`，问题写入 Orange 的收件箱，workflow 用 `DBOS.recv()` 持久化等待。
   - 后台的并行**用 DBOS 的子工作流或队列实现**，不用 Harness 的 TaskControl 后台子任务。TaskControl 只用在前台的交互式会话里。
2. **Harness 是 0.x 版本，几乎每天发一个小版本**，而且它锁死了 pydantic-ai-slim 的版本。对策如下：
   - 依赖成对精确锁定，例如 `pydantic-ai-slim==2.76.0` 配 `pydantic-ai-harness==0.76.0`（Harness 会精确锁定 slim 的版本，两者同步发版，不能用 `.x` 浮动补丁号），每月升级一次。
   - 所有对 Harness 的调用都集中放在 `orange-runtime` 包里，用契约测试兜底。
   - 如果某个模块变动太频繁，就把它拷进 `third_party/` 自己维护。
3. **Pydantic AI 的 V3 版本可能随时到来**，会影响 capability API。在 `AgentRuntime` 这一层隔离 V3 的变化，领域层不受影响。
4. **SQLite 只允许一个写入者**：每个用户只跑一个 Server 进程，并开启 WAL 模式。

**保留 `AgentRuntime` 这一层接口**
- 它是很便宜的保险，主要防的是 Harness 和 V3 的变动；同时也让以后接入别的运行时成为可能，比如 AgentScope 或 OpenAI Agents SDK。（Claude Agent SDK 的使用受 Anthropic 商业条款约束，并捆绑专有的 Claude Code 二进制，不符合 D12“依赖与 Apache-2.0 兼容”的标准，只能作为用户自选的外部运行时。）
- M0 不再做第二个适配器，改为做一次“升级演练”：把 Harness 升级一个小版本，记录适配要花多少工作量。

**组装方式**
```
orange-server（FastAPI，只监听 127.0.0.1，用 token 认证）
 ├─ /api/{projects,points,venues,experiments,questions,models,apis,budget}   ← REST（OpenAPI）
 ├─ /api/events   ← 事件流 = AG-UI 聊天事件 + OrangeEvent 领域事件（job.progress、question.created、point.updated、budget.update …）
 ├─ DBOS 工作流：探索、验证、实验、写作、审稿 → 调用 orange-runtime（Pydantic AI Agent + Orange capabilities）
 │   每次模型调用、每次工具调用都是一个 durable step；阻塞提问用 DBOS.recv()
 └─ 前台会话：ConversationStore + AskUser + TaskControl（交互式对话、临时调用子 agent）
客户端：orange CLI（Typer + Rich，子命令 + 进度输出）│ Web（React + Vite，自己写）
开发用：可选 `pax --agent orange.agents:orchestrator` 作为纯英文的开发者 TUI，不是产品 CLI
```
- Web 端可以参考或拷入 AgentScope（Apache-2.0）的部分 React 组件，比如 SSE 渲染、AskUser 卡片，以及中英词条的组织方式；拷入的代码放在 `third_party/`，并保留 NOTICE。
- 此外还借鉴以下设计（完整清单和许可处理见 D1′；拷代码时按许可保留 NOTICE）：
  - OpenScience 的实验账本 schema 和研究循环（kill criteria、预算、唤醒、重启后恢复），移植成 Python；
  - EvoSkills 的研究类 Skill；
  - DeerFlow batch_task 的验收标准；
  - Hermes Kanban 的 Auto/Manual 交互；
  - OpenCode `/goal` 的判定契约（done / continue / blocked / paused / wait）。

### D1′ 移植与参考重构清单（基座可以大改，各家的长处都可以拿来用）

你的要求是：基座可以大刀阔斧地改，其他 agent 做得好的功能也可以参考、移植或重构。落到 Orange 上是这样：
- **Pydantic AI / Harness 本身（MIT）可以随意魔改。** 需要的模块直接拷进 `third_party/pydantic-ai-harness/<模块>/` 后改（和其他移植代码一样按 `third_party/<项目>/` 存放，`CHANGES.md` 也放在这个项目目录下），不必等上游合入。
- **其他 agent 的优点按许可分三种方式吸收：**
  - 直接移植：拷代码过来改。
  - 参考重构：看懂设计后自己重写，不粘贴代码。
  - 只借鉴思路。
- **“硬分叉某个 agent 再大改”这条路重新评估过，不改变 D1 的选择。** 允许大改之后，硬分叉的代价确实从“每周 rebase”变成了“收不到上游修复，还得背下整套代码”。但对 OpenScience（约 27 万行，只能跑在 Bun 上的 TS，深度绑定付费服务）、Hermes（含测试约 420 万行：约 300 万行 Python 加 120 万行 TS，只支持 Python 3.14）、OpenCode（TS/Effect）这三个候选来说，评审的担忧依然成立：代码体量太大、技术栈和 Python 科研生态错位。所以结论是：**基座仍选 C，把“移植”当作一等公民**，按功能挑着拿，不整仓继承。

**许可规则**（CI 里用许可检查工具兜底）

| 来源许可 | 允许的做法 | 要求 |
|---|---|---|
| MIT / BSD / Apache-2.0 | **直接移植**：拷代码，随意修改 | 保留原 LICENSE；Apache 项目还要保留 NOTICE，并注明改动。放进 `third_party/<项目>/`，记录上游 commit |
| GPL / AGPL | 只能参考重构 | 不拷代码（Orange 依赖要保持和 Apache 兼容） |
| 没有 LICENSE、RAIL 类、CC BY-NC、专有 | 只借鉴思路 | 按公开文档写出规格，再独立实现，不粘贴代码和文案 |

**清单**：TS 或 Rust 写的后端逻辑要先翻译成 Python，所以即使许可允许直接移植，实际做法仍是参考重构；前端 React / TS 组件（如 AgentScope 的 Web 组件）可以直接拷进 Orange Web。

| Orange 模块 | 从哪里借 | 借什么 | 许可 → 方式 | 里程碑 |
|---|---|---|---|---|
| 子 agent、权限、Skill、提问 | **Pydantic AI Harness** | sub_agents、permissions、skills、ask_user、spend_limits、goal、trajectory_judge、model_router | MIT → 直接用，必要时拷进来改 | M0/M1a |
| 多会话、Web 与终端共享会话、插件 API | **Pax**（Pydantic） | 每次启动生成 token 并只绑定本机、一个目录一个会话、插件接口（命令、侧栏、Provider、登录、设置） | MIT → 参考重构 | M1a |
| 研究循环与实验账本 | **OpenScience** | experiments 表结构（study / idea / run / 指标序列 / event；档案把指标表记作 point，评审抽查代码记作 metric-series，移植前以 experiments/index.ts 为准，注意它和 Orange 的“研究点”无关）；provenance envelope v1（git commit、运行时摘要、输出 sha256）；StudyDriver（定时推进、止损条件、预算、唤醒、全部恢复）；每 N 次运行回顾一次；用 results.tsv 和 lessons.md 渲染视图；SubagentBudget（美元、token、截止时间、模型） | Apache-2.0，TS → 参考重构，保留 NOTICE | M1a/M1b |
| 文献连接器与投稿前预检 | **OpenScience** | S2、OpenAlex、Crossref、PubMed、EuropePMC、arXiv 连接器（S2 API 条款限非商业用途，商用时要关掉或另签许可）；对引用、数字、图表、溯源做确定性预检 | Apache-2.0，TS → 参考重构 | M1a/M1b |
| 算力控制面 | **OpenScience**、**Hermes** | 本地 / SSH / Slurm / PBS / Modal 的统一抽象；Hermes 的终端环境抽象（local、docker --gpus、ssh、modal） | Apache-2.0 / MIT → 参考重构 RunSpec | M1b/M3 |
| 研究类 Skill | **EvoSkills** | 想法 Elo 锦标赛（3 个评审角色）、四阶段实验流水线（带尝试次数预算）、论文写作、审稿、rebuttal | Apache-2.0 → 直接移植 Skill 内容 | M1a（Elo 锦标赛排序按 5.3.1 放到 M2） |
| Skill 自动提案 | **EvoScientist** AutoSkills、**Hermes** Curator | 根据记忆提出新 Skill，由用户审核后采纳；自动归档过期的、由 agent 自己创建的 Skill | Apache-2.0 / MIT → 参考重构 | M2 |
| 可靠的批量作业 | **DeerFlow 2.x** | batch_task（SQL 租约、重试、depends_on、重启恢复、acceptance_criteria、验证回执）；RunInteractionPolicy（区分交互运行与定时 / webhook / 自治等无人值守运行；无人值守时 DeerFlow 会禁用澄清提问并返回 BLOCKED，“挂起受影响的研究点再通知用户”要由 Orange 自己补）；类型化的 needs_user_input；容量控制器；委派台账 | MIT，Python → 参考重构：acceptance_criteria、验证回执、needs_user_input 这类 schema 可以直接拷；租约、重试、重启恢复交给 DBOS 队列实现（与 D1 已决定的“后台并行用 DBOS”一致），不移植 DeerFlow 基于 LangGraph 的执行代码（它的 harness 依赖 Elastic-2.0 的 langgraph-api 和 langgraph-runtime-inmem，不能引入） | M1a |
| 自动 / 手动验证的交互 | **Hermes** Kanban | Triage 分诊 + Auto/Manual 编排开关 + 目标模式的判定卡片 | MIT → 只借交互，不借存储结构 | M1a |
| 任务类型自动出现在模型设置里 | **Hermes** register_auxiliary_task | 插件注册任务类型时，模型设置页自动多出一项 | MIT → 参考重构 | M1a |
| Orange 自己的插件 API | **Hermes** 插件契约 | 上下文只做加法；钩子参数一律用关键字传递；弃用至少提前两个小版本；冻结一份插件样例用于测试 | MIT → 参考重构 | M2 |
| 中英词条组织 | **Hermes**（3,577 个键全部对齐）、**AgentScope**（908 个键）、**DeerFlow**（编译期检查中文是否完整） | 词条目录结构、键对齐检查 | MIT / Apache → 参考目录结构；键对齐检查由 Orange 自己写（这三家都没有可直接拷的检查脚本：Hermes 和 AgentScope 的对齐数字是调研时人工比对得出的；Web 端可沿用 DeerFlow 的做法，把 zh-CN 词条声明为 `Translations` 类型，缺键即编译失败；Python 端在 CI 里做键路径 diff） | M1a |
| 长跑判定契约 | **OpenCode** /goal | 判定结果分 done / continue / blocked / paused / wait；最多 50 轮；连续 3 轮没有进展就停 | MIT，TS → 参考重构 | M1a |
| 定时与事件触发 | **OpenCode** automation | 支持 at / every / cron / MCP 事件触发，动作可以是 prompt / 代码 / shell（这是未写入文档、默认开启的子系统，接口随时可能变） | MIT，TS → 参考重构 | M2 |
| 分层契约与客户端生成 | **OpenCode** | schema → protocol → server 三层，客户端代码从 OpenAPI 生成；按动作和资源配置 allow / ask / deny 权限 | MIT → 参考重构 | M1a |
| Web 聊天组件 | **AgentScope** examples/web_ui | SSE 事件渲染、AskUser / HITL 卡片 | Apache-2.0 → 直接拷入组件后修改 | M1a |
| 知识库服务的结构 | **AgentScope** RAG | KnowledgeBaseManager、解析器、分块器、索引 worker、按会话挂载知识库、用 ResourceAccessPolicy 管理系统级知识库 | Apache-2.0 → 参考重构（底层用 LanceDB） | M1a |
| 权限模式 | **AgentScope**、**Codex CLI** | DEFAULT / ACCEPT_EDITS / EXPLORE / BYPASS 四种模式；Codex 的审批交互（只读 / 工作区可写 / 完全访问三种沙箱模式，配合 on-request / never 审批策略），以及 `approvals_reviewer=auto_review`：把审批请求交给一个审查 agent 代为判断（不是论文审稿 agent） | Apache-2.0 → 参考重构 | M1a |
| 契约 schema | **Sakana AI-Scientist-v3** | idea_bundle、target_rubrics、evaluation_evidence、claims_grounding、paper_review；期刊 YAML（模板目录、页数预算、检查项）；评估封存；参考文献多级回退检索 | Apache-2.0 → 直接移植 schema | M1a |
| 选点策略 | **DeepScientist** | 三层漏斗、Findings Memory、UCB 选点（效用 + 质量 + 探索） | Apache-2.0 → 参考重构 | M1a |
| 有界树搜索 | **AIDE** | 实验调试与改进的树搜索 | MIT → 直接移植 | M2 |
| 人机协作模式、引用核验 | **AutoResearchClaw** | 6 种人机协作模式与 SmartPause；PIVOT / REFINE 决策；4 层引用核验（arXiv / CrossRef / DataCite / LLM） | MIT → 直接移植（证据只有补漏清单里的一条记录，语言栈和代码结构未核实，2026-08-19 之后无推送；移植前先核实） | M1a/M1b |
| DOI 交叉核验 | **OpenDraft** | 2-of-3 规则：Crossref、OpenAlex、Semantic Scholar 三个来源里至少两个能查到该 DOI 才算通过；引用与论断是否匹配 | MIT，Python → 参考重构（项目小、不成熟，调研建议只作设计参考；其中 S2 API 条款限非商用，商用时要换源） | M1b |
| 数字溯源 | **data-to-paper** | 数据链路追溯，论文里的数字点一下就能看到来源 | MIT → 参考重构 | M1b |
| 引用支撑检查 | **PaperQA2** | 带引用的问答、矛盾挖掘 | Apache-2.0 → 作为依赖库使用（商用时关掉 S2） | M2 |
| “固定预算，结果好就保留”的小实验循环 | karpathy/autoresearch | 循环模式 | 仓库没有 LICENSE 文件（README 自称 MIT，但没有正式许可文件）→ 只借思路；需要现成代码时可用 MIT 许可的移植版（如 uditgoenka/autoresearch、davebcn87/pi-autoresearch） | M1a |
| 审稿表单与评审团 | Sakana v1/v2 | 表单结构 | RAIL 类许可 → 只借思路 | M1b 借表单；评审团放到 M2（见 D11b） |
| 期刊匹配审稿人 | academic-research-skills | Journal-Fit Reviewer 的思路 | CC BY-NC 4.0 → 只借思路 | M1a |
| hooks、子 agent 交互、Skill 体验 | Claude Code | 交互设计 | 专有软件 → 只借思路 | — |

**移植流程**
1. 先写一页“移植说明”：来源、许可、上游 commit、要借的部分、不借的部分。
2. 拷代码时，把原测试一起拷过来；如果是 TS 代码，就把测试也翻译成 Python。
3. 修改记录在 `third_party/<项目>/CHANGES.md` 里。
4. 合入前要通过许可检查和 5.14 的回归评测。

### D2 改造深度

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. 以库方式依赖，需要大改的模块拷进 `third_party/`**（v0.3 的做法：Pydantic AI、Harness 以库方式依赖，AgentScope 的 Web 组件一次性拷入） | 不需要持续 rebase；什么时候升级由自己决定；品牌完全归 Orange | 拷进来的模块收不到上游改进，要手动挑着合入；遇到 API 破坏性变更要改适配层 |
| B. 纯插件 + profile 发行（Hermes 属于这种） | 合并负担为零 | 品牌和 UX 受插件 API 限制；缺少钩子时只能等上游；桌面插件不承诺兼容 |
| C. 薄分叉（像 Kilo Code 那样给改动打标记，定期 rebase） | 能持续拿到上游的修复 | 上游每天几十到几百个提交，1–2 人团队每月至少要花 1–2 人周做 rebase |
| D. 硬分叉 | 可以随意重构 | 收不到安全修复，维护负担增长很快 |

**✅ 已确定 A**（随 D1 一起定了：你已明确基座可以大改、其他项目的优点可以移植；“硬分叉某个 agent”已在 D1′ 里重新评估，结论不变）。拷入的代码放在 `third_party/`，记录上游 commit 和许可证。依赖全部哈希锁定，每周在 CI 里试跑上游的下一个版本，最多每月升级一次，永远不追 `main` 分支。

### D3 领域层用什么语言

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. Python**（D1 已选 C，领域层和 agent 同进程） | 科学计算、PDF、LaTeX、文献 API 生态齐全；DBOS 的 Python 版支持 SQLite（TS 版只支持 Postgres） | 前端是 TS，等于一个项目两种语言 |
| B. 和基座同语言（TS） | 只有一种运行时 | 实验照样要起 Python 子进程；科研生态弱 |
| C. 全用 Python，UI 也用 Python（Gradio、NiceGUI、Textual） | 原型最快 | GUI 的完成度和 i18n 都弱 |

**✅ 随 D1 选 C 一起确定为 A。** **实验代码都运行在各自独立的 uv 环境里**。

### D4 GUI 形态

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. 本地服务 + CLI + 本地 Web UI，以后再加 Electron 壳** | 只有一份状态；可以通过 SSH 隧道在远程 GPU 服务器上使用；opencode、Codex、goose 都是这种结构 | 要设计协议版本，并处理远程访问的认证 |
| B. Electron 桌面应用，核心跑在应用进程里 | 桌面体验好 | 包体大，在远程服务器上不好用 |
| C. Tauri 桌面应用 + sidecar | 包体小 | 不同平台的 WebKit 渲染不一致，sidecar 也有问题；opencode 就是因为这些从 Tauri 换到了 Electron |
| D. M1 只做 CLI | 上线最快 | 研究点看板、PDF 预览、实验面板都离不开 GUI |

**✅ 已确定 A。** Web 端用 React + Vite 自己写：聊天流走 AG-UI；聊天组件参考或拷入 AgentScope 的 Apache-2.0 组件；再加上 PDF.js、CodeMirror、研究点看板、探索面板和实验面板。CLI 只做“子命令 + 进度输出”（Typer + Rich）。交互式对话终端（TUI）放到 M2；开发期可以用 Pax 临时充当英文的开发者 TUI。

### D5 长任务持久化

| 选项 | 优点 | 缺点 |
|---|---|---|
| A. 用框架的检查点，再自己写任务监督器 | 不需要额外基础设施 | 租约、心跳、幂等重放都要自己写 |
| **B. DBOS Transact（Python，系统库用 SQLite）** | 真正的持久化工作流；MIT；**和 Pydantic AI 有官方集成**，每次模型调用、每次工具调用都是检查点 | **单例**：一个进程只能实例化一次；SQLite 模式只能轮询；TS 版只支持 Postgres |
| C. Temporal | 工业级 | 需要单独跑一个服务端，对单机场景太重 |
| D. 用 Harness 的 StepPersistence 或后台任务 | 不需要额外工作 | 后台子任务在持久化模式下会被 AskUser 杀掉；也缺少队列和预算控制 |

**已确定用 B（这一项跟着 D1 选 C 一起定了）。约束如下：**
1. **单例**：DBOS 的系统库放在本机的 `~/.orange/durable.sqlite`，每个工作流都记下 `workspace_id` 和工作空间路径。`orange.toml` 里写一个 UUID，这样项目目录挪了位置也能重新关联上。恢复时如果工作空间访问不到（外接盘没挂上、网络盘断了），就把作业标成 `orphaned`，等你选择恢复还是放弃。另一种做法是每个工作空间起一个 worker 子进程，各自持有一个 DBOS 实例。M0 里在这两种做法中选一个。
2. **workflow 函数体里只放确定性的编排逻辑**：模型调用和工具调用都放进 step，不在 workflow 里直接读时钟或随机数。
3. **有副作用的工具调用要带幂等键**，比如启动实验、下载文件、提交 git。
4. **阻塞提问**：step 返回 `NeedsInput`，workflow 用 `DBOS.recv()` 持久化等待，不在后台运行中用 AskUser（原因见 D1 的“已知限制”）。
5. **请求哈希缓存**：恢复时用不上它，但它能拿来做**录制回放测试**（见 5.14）和开发期省钱。
6. 作业接口做一层抽象，以后多人版可以换成 Temporal 或 DBOS + Postgres。

### D6 模型接入层

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. 自建 Model Registry：原生适配器 + OpenAI 兼容 / Anthropic 兼容的通用适配器 + models.dev 目录快照** | 不需要额外进程；国内厂商和本地运行时都可以通过 base_url 接入；目录里有上下文长度和价格 | 各家的工具调用格式、推理字段差异要自己维护 |
| B. any-llm（Mozilla.ai，Apache-2.0） | 基于各家官方 SDK；原生支持 DashScope、DeepSeek、MiniMax、Moonshot、智谱 | 项目规模较小 |
| C. LiteLLM | 覆盖面最广 | 2026 年两次被投毒；越来越多功能需要企业版授权 |
| D. Bifrost 本地 sidecar | 自带预算控制和故障转移 | 要额外打包一个 Go 进程 |
| E. 只用 OpenRouter | 一个 key 就能用 | 数据要经过第三方；不适合作为唯一选项 |

**推荐 A**，在 C 方案下，Model Registry 的底层直接用 Pydantic AI 的 Provider 模块（见 D1 的复用表），Orange 自己只维护模型目录、角色路由和凭据；B 可以作为补充适配器。LiteLLM 只作为可选插件，并且锁定版本。详见 5.9。

### D7 实验执行与沙箱

| 选项 | 优点 | 缺点 |
|---|---|---|
| A. 本地进程 + uv + OS 级沙箱（Anthropic srt，或 nono） | 轻量 | **已核实：srt 在 macOS 上会拦截 Metal，PyTorch MPS 和 MLX 都用不了（issue #560 仍未关闭）**。在 Linux 上它很可能会屏蔽 `/dev/nvidia*`，这一点是读源码推断的，没有实测。srt 只有 Node 版；nono 有 Python 绑定，但 GPU 支持没测过 |
| B. Docker/Podman | 可复现；Linux 加 NVIDIA 显卡可以用 GPU | macOS 上的容器没有 Metal；要求用户安装 Docker |
| C. microVM（microsandbox、BoxLite、Docker Sandboxes） | 隔离最强 | GPU 支持弱。Docker Sandboxes 是 Docker 的专有产品，本地使用免费，GPU 直通还是实验功能 |
| D. 远程（SSH、Slurm、SkyPilot、Modal） | 真实算力 | 认证、数据同步、成本控制更复杂 |

**推荐：M1 只做“本地 uv + 沙箱”和“SSH 远程”两种后端，M2 加 Docker，M3 加 Slurm、SkyPilot、Modal。**
- `RunSpec` 接口在 M1 就定下来。Apple Silicon 上的 GPU 方案在 M0 实测：要么做一个受限的 GPU 运行器，要么退一步，由用户确认后在沙箱外运行。
- 域名白名单防不住数据外泄：huggingface.co、github.com 都能上传文件。所以处理敏感数据的项目要提供离线模式。

### D8 知识库存储与 PDF 解析

**检索存储**

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. LanceDB 嵌入式（BM25 + 向量 + RRF + 重排的混合检索），加 ripgrep** | 不需要服务端；支持 jieba 中文分词；支持多向量 | 还没到 1.0，要锁定版本；jieba 词典要随安装包一起带 |
| B. 嵌入式 Qdrant 或 Milvus-lite | 功能较全 | Qdrant 不支持中文分词；Qdrant Edge 还在 beta |
| C. SQLite FTS5 + sqlite-vec | 极简 | sqlite-vec 自 2026-05 起没有再发布新版本，只适合存应用状态 |
| D. 只靠 agent 用 grep 查 Markdown | 最简单 | 没法跨语言检索，比如用中文提问去查英文论文 |

**推荐 A。** 知识库服务的结构参考重构 AgentScope 的 RAG（见 D1′），底层用 LanceDB；Pydantic AI 的 `Embedder` 负责调用云端嵌入模型。索引放在 `.orange-cache/index/`，可以随时重建。

**PDF 解析**分层处理：
- 第 0 层：用 pypdf 或 pdfium 快速提取文本。不用 PyMuPDF，因为它是 AGPL。
- 第 1 层：默认用 **MinerU**，中英文公式和表格都强。它的许可是 Apache 加附加条款：月活超过 1 亿或月收入超过 2000 万美元要商业授权，在线服务要署名。它以锁定版本的独立组件运行，并显式关闭遥测。纯 MIT 的备选是 Docling。
- 可选：GROBID，用于抽取题录和参考文献，按需加载。
- arXiv 论文优先直接拿 LaTeX 源码。

嵌入和重排默认用本地的 Qwen3-Embedding-0.6B 和 Qwen3-Reranker-0.6B（Apache-2.0），作为可选组件，用户按需下载。嵌入模型和索引是绑定的，换嵌入模型会触发后台重建索引。

### D9 期刊分级数据

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. 内置开放数据，受版权保护的数据由用户导入；每个字段都带 `{来源, 版次, 获取日期, 许可}`** | 法律风险最低；用户可以选和自己单位一致的评价依据 | 一部分榜单要用户自己去下载 |
| B. 由 Orange 运营一个云端期刊数据服务 | 数据始终是最新的 | 涉及 JCR、Scopus 的授权风险，还有持续成本 |
| C. 只依赖 LLM 自身的知识 | 不需要做数据 | 知识会过时（比如不知道中科院分区表已停发），还容易编造，结论没法解释 |

**推荐 A。**
- **内置**：OpenAlex 的期刊/来源数据（CC0）；DOAJ（期刊级元数据是 CC BY-SA 4.0，要署名，并且相同方式共享）；ccf-deadlines（MIT）；Orange 自己编写的画像。
- **初始化时下载**：CCF 第 7 版的官方表格。CCF 没有声明许可，所以不放进安装包。
- **用户导入**：JCR、中科院 2025、新锐 2026、SJR、Scopus、EI、北大核心、CSSCI、CSCD、ICORE。注意 ShowJCR 一类工具会按数据年份把 2026-06 发布的版本标成 “JCR 2025”，导入时要提示用户。
- 评价依据和目标期刊统一写在 `orange.toml` 的 `[venues]` 一节里。
- **计算类理工科**以 SCI 和 EI 期刊为主。CCF、CORE 只覆盖计算机领域，所以要靠 JCR（需要你导入）、中科院 2025 冻结版、新锐 2026、EI 目录（需要你导入）、北大核心和 CSCD，外加 OpenAlex 主题和 DOAJ。这类期刊没有公开的审稿数据，期刊适配结论一律标注“低置信度”。

### D10 论文源格式与 TeX 引擎

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. 以 LaTeX 为主，另设 Word 通道** | 符合主流出版社和顶会的要求；可以根据 latexmk 日志做“编译 → 修错”循环 | TeX 安装包很大；要维护两条流程 |
| B. 用 Markdown/Pandoc/Quarto 写一份源文件，再导出 | 一份源文件，多种输出 | 复杂模板转换时会丢格式 |
| C. 以 Typst 为主 | 编译快 | 几乎没有期刊接受 Typst |

**推荐 A。** Word 通道用 Pandoc 加 reference.docx 模板，参考文献格式用 GB/T 7714-2015 的 CSL 样式。CSL 样式的许可是 CC BY-SA 3.0，要署名。TeX 引擎按这个顺序找：系统里的 TeX Live 2026 → 锁定版本的 TeX Live Docker 镜像 → Tectonic（作为可选组件）。

### D11a 研究点评估粒度

| 选项 | 优点 | 缺点 |
|---|---|---|
| A. 只用等级类画像（比如“CCF-A 机器学习会议”） | 要维护的画像少 | 判断不了具体期刊的范围是否匹配 |
| B. 只用具体期刊的画像 | 判断精确 | 期刊成千上万，维护不过来 |
| **C. 两种都做：探索阶段用等级类画像粗筛，研究点被选中后再用具体期刊画像精评；用户也可以自建画像** | 粗筛成本低，精评够精确 | UI 更复杂 |

**推荐 C。**

### D11b 审稿方案

| 选项 | 优点 | 缺点 |
|---|---|---|
| A. 一个强模型按评分表审稿 | 便宜、简单 | 打分偏宽松，分数挤在一起；只有一个模型的偏见 |
| B. 多模型、多角色的审稿团，加 AC 元评审（AC 即领域主席，负责汇总各审稿意见） | 能发现更多类型的问题 | 成本更高；审稿人之间分歧大 |
| **C. 在 B 的基础上，用 OpenReview 上公开的人类评分做校准** | 分数能解释成可信的区间 | 只有 ML 会议有校准数据；OpenReview 能否批量使用，条款还没核实 |

**推荐：M1 先做一位方法/统计审稿人（拿证据账本复核数字）加一位引用审稿人，M2 升级到 C。** 审稿前先剥掉 PDF 里的隐藏文字，防止提示注入。审稿结果统一标注为“投稿前自查”。

### D11c AIGC 立场

| 选项 | 优点 | 缺点 |
|---|---|---|
| **A. 透明优先：记录 AI 使用账本，按期刊政策自动生成披露声明，不做降 AI 率** | 符合 ICLR、Elsevier、Springer Nature 等的政策，没有规避检测的诚信风险 | 国内学位论文和部分中文期刊卡 AIGC 检测率，用户还是会去用外部工具 |
| B. 透明优先，外加“检测率自查”：只标出高风险段落，由作者本人改写 | 照顾到学位论文的现实需求，改写仍由人完成 | 检测器本身不可靠，不同平台的结果能差 20 个百分点以上，可能误导用户 |
| C. 提供风格改写或降 AI 率功能 | 直接满足一部分用户的需求 | 和多数期刊的诚信条款冲突，有声誉和法律风险 |

**推荐 A，B 可以作为学位论文场景的可选项。** 所有研究图像都不允许用生成式模型制作，这是 Springer Nature 和 Elsevier 的规定。Orange 和 LLM 都不能列为作者。

### D12 Orange 自身的许可与分发方式

| 选项 | 优点 | 缺点 |
|---|---|---|
| MIT 或 Apache-2.0 开源 | 社区友好，可以吸引贡献者 | 不能使用 AGPL/GPL 组件；Semantic Scholar 和 Asta 只能做成“非商业”可选项 |
| AGPL 开源 | 可用的依赖最多 | 会影响别人二次集成，也会影响你以后做商业版 |
| 闭源 / 商业 | 有收入来源 | 必须排除 S2/Asta 的商用、禁止商用的组件、RAIL 类代码；JCR、中科院数据只能由用户导入 |
| **先自用，依赖按“和 Apache-2.0 兼容”的标准挑选** | 以后不管选开源还是商业都不用返工 | 少数 AGPL 工具（比如 PyMuPDF）不能用 |

**推荐最后一项。** CI 里用工具（例如 pip-licenses 和 license-checker）检查依赖许可。

---

## 5. 关键模块设计

### 5.1 工作空间目录（R9）

```
my-project/
├─ orange.toml        # 项目清单：workspace_id（UUID）、名称、语言设置、[venues] 目标期刊与评价依据、
│                     #   verify_mode（auto|manual）、ask_policy、模型路由、执行器、硬件、预算、schema_version
├─ ORANGE.md          # 写给 agent 看的项目说明（同时提供 AGENTS.md 别名）
├─ .orange/           # 项目状态（纳入 git，不要手动删除）
│  ├─ events/         # 权威事件日志：按月分文件的追加式 JSONL
│  │                  #   记录研究点、状态迁移、提问与回答、期刊结论、预算等
│  ├─ skills/         # 项目级 Skill（L3，随项目一起分享）
│  └─ kb.lock.json    # 锁定所用 Skill 和知识库的版本，以及嵌入模型（保证可复现）
├─ .orange-cache/     # agent 项目缓存（git 忽略；可整体删除，会自动重建）
│  ├─ state.db        # 由事件日志生成的查询数据库，可重建
│  ├─ sessions/  traces/  index/  llm/  http/  downloads/  backups/
├─ direction/         # ① 研究方向：direction.md、clarifications.md（问答记录与假设）、scan.md（领域扫描）
├─ points/            # ②③ 研究点（生成视图）：P0007-<slug>/point.md、evidence.md、critique.md、venue-fit.md
├─ experiments/       # ④ 实验文件
│  ├─ X0003-<slug>/   #   验证用的小实验（MVE）
│  └─ E0012-<slug>/   #   完整实验：contract.yaml、code/（独立的嵌套 git 仓库）、env/（uv.lock）、
│                     #   configs/、runs/R0001/{run.json, stdout.log, metrics.jsonl, artifacts/}、models/
├─ data/              # ⑤ 数据：raw/（只读）、processed/、MANIFEST.sha256、DATASHEET.md
├─ results/           # ⑤ 实验数据：ledger.jsonl（只允许分析脚本写入）、figures/（带 .provenance.json）、tables/
├─ papers/            # ⑥⑦ 论文：<paper-id>-<venue>/{paper.toml, main.tex 或 .docx, sections/, orange-values.tex,
│                     #   reviews/round-N/, submission/}
├─ references/        # 参考文献：library.json（CSL-JSON，权威）+ library.bib（生成）、pdf/、parsed/、notes/
└─ knowledge/         # 项目级知识库（用户资料、笔记）
```

**文件权威性规则**

| 类别 | 文件 | 以谁为准 | 用户能否直接编辑 |
|---|---|---|---|
| 用户输入 | ORANGE.md、direction/direction.md、knowledge/**、data/raw/** | 文件本身 | 可以。Orange 会监听变更，并重建索引 |
| 项目配置 | orange.toml | 文件本身 | 可以。修改后，受影响的研究点会被标记为 stale |
| 结构化状态 | 研究点、评分、提问、期刊结论、假设 | `.orange/events/` | 在 GUI 或 CLI 里改；也可以改完 point.md 后执行 `orange point sync` 导入，有冲突时会提示 |
| 生成视图 | points/*/point.md、evidence.md、library.bib、state.db | 事件日志 / library.json | 文件头会写明“由 Orange 生成”，直接手改会被覆盖 |

**补充说明**
- **`code/` 是独立的嵌套 git 仓库**，在项目根目录的 `.gitignore` 里忽略。如果基于第三方基线代码，就先 `git clone`，再在 `orange/exp-<id>` 分支上工作。即使你选择隐藏 git，实验代码也始终由 git 管理，因为“每次尝试都提交一次”是防奖励黑客（即防止 agent 钻评估规则的空子）和保证复现的基础。
- **第三方 PDF 和抽取出的全文**，默认不进 git，也不进导出包。
- 如果项目放在 iCloud、Dropbox、坚果云或网络盘里，Orange 会提示风险，并允许把 `.orange-cache/` 挪到 `~/.orange/workspaces/<id>/`。

### 5.2 研究点状态机（R4、R5、R7）

```
主状态：
  candidate（agent 生成，已粗筛，有验证前评分）──(本轮进入 top-k)──▶ queued
  unverified（用户添加）──(auto 模式立即进入 / manual 模式等你点“验证”)──▶ queued
  queued ──▶ verifying ──▶ verified | inconclusive | below_bar | rejected
  verified ──(由你选择，同时确认方向和主目标期刊)──▶ selected
  selected ──▶ in_progress(stage = planning | experimenting | analyzing | writing | reviewing) ──▶ completed
  任意状态 ──(软删除)──▶ archived ──▶（恢复，或在归档中彻底删除）
标志位：needs_input（有阻塞提问）、paused（你手动暂停或预算耗尽）、failed（多次重试后失败）、
        stale（方向或目标变了，或者出现了撞车的新文献）
```

**几个结论状态的区别**
- `rejected`：没过硬门槛。包括：新颖性被某篇具体论文否定；F<2；有伦理阻断；小实验否定了假设（E=0）。推理复核提出的致命缺陷经另一个模型家族核对成立。
- `inconclusive`：实验跑不起来（E=1），或者只看到弱信号（E=2）。或者推理复核提出的致命缺陷无法判定是否成立。由你决定：追加预算重跑、改走推理验证，或者归档。
- `below_bar`：过了硬门槛，但没有任何一个所选目标满足保存条件。agent 生成的点会归档成负面记忆，不在列表里显示；你自己添加的点保持可见，并附上原因。
- `candidate`：如果连续 3 轮都没被选进 top-k，就归档成负面记忆。

**验证深度**（在设置里选，auto 模式默认用“标准”）
- **快速**：只做文献扫描和验证前评分。
- **标准**：在快速的基础上加小实验，或推理验证。
- **深入**：在标准的基础上，再加多随机种子、消融实验和期刊适配。

**进入实验前的契约**
- 从 `selected` 进入实验前，agent 会起草 `contract.yaml`，内容包括：假设、指标、基线、消融方案、数据集、预算、止损规则。
- 是否要你审批可以配置，默认是“超过 20 元才需要审批”。

**状态迁移的实现**
- 状态迁移写成纯函数，并做穷举测试。CLI 和 GUI 只发送事件。
- 每次迁移都记录 from、to、事件、执行者、原因、时间。

**调度优先级**：你选中的点 > 你添加的点 > agent 自己探索出的点。

#### 5.2.1 怎么添加研究点，以及 CLI 命令一览
- **添加研究点**
  - 最少只要一句话。选填：假设、方法、数据集、参考论文（DOI、arXiv 或 PDF）、目标期刊。
  - 提交后，agent 会补全卡片草稿；缺少关键信息时会向你提问。你确认后，状态变为 `unverified`。
  - 入口：看板上的“+ 添加研究点”，或者用 `orange point add "<想法>" [--paper <doi>] [--venue <id>]`；也支持从 PDF 或笔记里批量导入。
- **M1 的 CLI 命令**

| 用途 | 命令 |
|---|---|
| 项目 | `orange init`、`orange web`、`orange config`、`orange doctor`、`orange export`、`orange import`、`orange migrate`、`orange self update` |
| 研究方向 | `orange direction set` / `show` / `scan` |
| 探索 | `orange explore start` / `pause` / `resume` / `status --follow` / `report` |
| 研究点 | `orange point add` / `list` / `show` / `verify` / `select` / `archive` / `restore` / `sync` |
| 提问收件箱 | `orange inbox` / `answer` |
| 实验（M1b） | `orange exp plan` / `run` / `status` |
| 论文（M1b） | `orange paper draft` / `build` / `review`、`orange lint-numbers` |
| 模型与 API | `orange model list` / `set`、`orange api add` / `test` |
| 知识库与 Skill | `orange kb add` / `list`、`orange skill add` / `list` |
| 预算 | `orange budget` |

### 5.3 研究点卡片、评分规则与验证方式（R2）

**卡片字段**
- 基本信息：id、来源（agent 或你）、方向 id、标题、问题、可证伪的假设、动机。
- 最接近的已有工作：只收录已核验的 DOI、arXiv 或 OpenAlex id，并附上逐维度的差异表。
- 声称的增量、方法、验证方式和 MVE（最小可行实验）计划、所需资源、风险。
- 每个分数都附上证据和评审分歧度。
- 期刊适配矩阵、状态、溯源信息（模型的确切版本、提示词版本、查询记录）。

**评分规则**：分 0–5 档，每一档都有文字锚点；每个分数都必须引用证据。

| 维度 | 阶段 | 锚点 |
|---|---|---|
| N 新颖性 | 验证前 | 0 = 被某篇具体论文否定；1 = 平凡的变体；2 = 增量改进，只在一个次要维度上和已有工作不同；3 = 在问题、方法、数据或发现中，至少一个主要维度有明确差异；4 = 在 ≥3 个来源、用多种改写查询检索后，没有找到相近工作；5 = 开辟新方向 |
| S 重要性 | 验证前 | 0 = 没有明确的受众；1 = 只解决很小的工程细节；2 = 小圈子关心；3 = 子领域公认的问题；4 = 领域的核心问题，或效应很大；5 = 会改变领域内的普遍做法 |
| F 可行性 | 验证前 | 0 = 数据或算力根本拿不到；1 = 需要远超预算的资源；2 = 在预算上限内勉强能做；3 = 预算内可以做；4 = 预算内能轻松完成，而且有现成的基线；5 = 几天内就能完成 |
| V 可验证性 | 验证前 | 0 = 无法证伪；1 = 只能做定性判断；2 = 有可测量的指标，但实验超出 MVE 上限；3 = 能在 MVE 上限内做证伪实验；4 = 在 3 的基础上，有明确的成功或止损阈值；5 = 在 4 的基础上，能在一小时内得出结果 |
| C 清晰度 | 验证前 | 0 = 只有一个模糊的话题；1 = 方向清楚，但没有具体问题；2 = 问题清楚，方法还模糊；3 = 问题、方法、数据都清楚；4 = 在 3 的基础上，指标和基线也清楚；5 = 可以直接写成实验契约 |
| E 证据强度 | 验证后 | 0 = MVE 否定了假设；1 = 没能跑起来；2 = 方向对，但还在噪声范围内；3 = 在 ≥3 个随机种子下稳定超过基线；4 = 在 3 的基础上，加了消融或鲁棒性实验；5 = 在 4 的基础上，有统计显著性 |
| R 严谨性清单 | 验证后 | 逐项判断通过与否：预先注册了指标、基线公平、没有数据泄漏、评估器封存、事后没有更换指标 |

**进入“已验证”的条件**
- **实验验证**：E≥3，并且 R 全部通过。
- **推理验证**：文献证据链、理论推导或复杂度分析、反例搜索，由至少 2 个模型家族独立复核。复核者不投票，只列缺陷，每条标为“致命”或“可修正”并写明理由，由代码判定。“致命”指不改变主张本身就救不回来（前提被所列文献或写明的反例推翻、所列文献已经做过、检验无论假设真假结果都一样且在主张之内无法修好、结论由定义直接得出），必须附证明，并由另一个模型家族单独核对。核对成立则不通过；无法判断则结论为 inconclusive；没有成立或悬而未决的致命缺陷才算通过。其余缺陷都进入卡片上的待修正清单。怀疑、缺少证据、“可能不能推广”都不算致命。记作 `evidence_type=reasoning`，卡片上写“推理未发现致命缺陷；待修正 n 项”，不写“已证明”，并附上“要升级为实验验证所需要做的最小实验”。（2026-12-30 修订；此前的规则是所有家族都通过才算，按旧规则得出的结论保留原标注。）
- 两种方式都还要求：新颖性没有被否定且 N≥2；F≥2；没有伦理阻断。
- 用哪种验证方式由 agent 建议，你可以改。

**小实验（MVE）的默认上限**（可以在项目设置里修改）
- 单次墙钟时间不超过 2 小时，算力不超过 1 GPU 小时（没有 GPU 就只用 CPU），每个点的 LLM 费用不超过 10 元。
- 只使用公开数据集的子集或合成数据。
- 目的只是判断“信号是否存在”，不追求可以直接发表的结果。

**综合分与稳定性**
- 加权几何平均：任何一维是 0，整体就不通过。
- 权重随目标而变：顶会、顶刊更看重 N 和 E；等级较低的目标会提高 F 和 V 的权重。
- 至少要有 3 个评审，来自至少 2 个模型家族，并且要**改写提示词的措辞**。报告均值和分歧度；任何一维的分歧超过 1 分，就标记为“需要人工复核”。
- **评分规则带版本号**，见 5.20。规则改版后，旧分数标记为“旧版评分”，不和新分数混在一起排序。

#### 5.3.1 怎么展示评分和结论
- 卡片顶部有一行**结论**：“推荐做 / 可做但有明显短板 / 不建议做”，后面跟一句理由和建议的下一步。例如：“补一个 3 种子的消融实验后，可以冲 CCF-B”。
- 7 个维度显示为 0–5 分的条形图，每一维旁边标出分歧度（±），点开可以看证据。
- **期刊适配矩阵**：每个所选目标占一行，列出结论、缺口数和置信度。
- 每个目标按自己的权重算出 0–100 的综合分。列表默认按主目标的综合分排序。
- 列表列：ID、标题、来源、状态、结论、主目标综合分、达到的最高目标、已花费用。
- Elo 锦标赛排名（用两两对比来排序）放到 M2 再做。M1 的排序依据是“硬门槛 + 加权分 + 你手动置顶”。

### 5.4 期刊/等级适配判断（R3）

1. **期刊画像**用 YAML 写，分层管理，你可以编辑。包含以下字段：
   - 名称、类型、ISSN、收录情况；
   - 在各评价体系中的等级（每一项都注明来源）；
   - 范围：只存 aims & scope 的原文链接和简短摘要，加上近 3 年的 OpenAlex 主题分布；
   - 文章类型、篇幅、模板、格式、语言；
   - 审稿标准和权重；
   - 证据门槛；
   - 录用率、审稿周期、APC；
   - AI 政策；
   - 预警标记；
   - 示范论文（只存 DOI）。

   另外提供**等级类画像**（统一标注为“Orange 编写的经验画像，非官方标准”）。编写和维护方式见 5.21。
2. **判断流程**：
   1. 范围匹配：对比研究点和近期录用论文的嵌入，再加上 LLM 给出的理由；
   2. 门槛差距：比较研究点的 N、S、E 和该等级的要求；
   3. 模拟审稿：使用该期刊的审稿表；
   4. 检查格式和政策上是否可行。
3. **输出**：每个目标给出一个结论（达标 / 边缘 / 未达标 / 不在范围），附上“要达到这个目标还缺什么”的清单、评审分歧度和判断记录。**不输出录用概率。**
4. **保存规则**
   - 你给每个目标设一个优先级：主目标 / 次目标 / 保底目标。
   - 研究点只要在任一所选目标上达到“边缘”或以上（可以改成“达标”）就会保存，卡片上会列出哪些目标达到了、哪些没达到。
   - 只有同一评价体系内的等级才比较高低。
   - 如果你没设优先级，所有目标同等对待，列表按第一个所选目标排序。
5. 非 CS 领域和中文期刊没有公开的审稿数据可以用来校准，界面上会标注为“低置信度估计”。

### 5.5 长时间自动探索（R2）

**方向输入分两种情况处理**
- **粗略方向**（例如“医学影像分割”）
  - agent 先做一次领域扫描：近 3 年的高被引论文和最新论文、主要子方向、常用数据集和基准、开放问题。
  - 扫描后给出 3–8 个候选子方向，每个都标上热度、竞争强度、算力需求、和目标期刊的匹配程度。
  - **你勾选之后**，才开始下面的第 1 层。
- **详细方向**：直接进入澄清清单，只问缺失的项。
- **怎么区分**：澄清清单共 6 项（领域、问题、方法、数据、指标、算力）。缺 3 项及以上，就算粗略方向。

**探索漏斗**
```
第 1 层 每一轮：3 个不同视角的探索子 agent 并行工作（M1 先做 3 个视角：找文献空白 / 迁移已有方法 / 用新数据或新基准）
        每个子 agent 从干净的上下文开始，返回不超过 2k token 的结构化卡片
        → 和已有研究点、负面记忆去重 → 廉价的新颖性筛查 → 验证前评分 → 生成 candidate
第 2 层 按“得分 + 探索加成”选出 top-k，进入 queued → verifying，做小实验或推理验证
        小实验的规则：评估器只读；每次尝试都做一次 git 提交；至少跑 3 个随机种子
第 3 层 E≥3 且 R 全部通过（或者推理验证通过）→ 做期刊适配判断 → 得出 verified 或 below_bar
停止条件：预算或时间用完；达到轮数上限；连续 K 轮没有新增研究点
所有失败的尝试都写进负面记忆，防止下次重复探索
```

**运行方式**
- **自主时间窗**：比如“今晚 8 小时，最多 50 元，最多 10 GPU 小时”。每一步都有检查点，可以暂停，也可以继续。
- **运行可见性**
  - GUI 有一个“探索面板”，实时显示：当前第几轮、每个子 agent 在做什么、新增和淘汰了多少个点、已花费用和剩余预算、有几个问题等你回答。
  - CLI 用 `orange explore status --follow` 查看同样的信息。
  - 每个时间窗结束时生成一份**探索报告**，包括：新增的研究点（按综合分排序，每个点一句话结论）、被淘汰的点和原因、费用明细、需要你回答的问题。
- **防休眠**：经你同意后，阻止系统进入睡眠（macOS 用 `caffeinate -i`，Linux 用 `systemd-inhibit`）。界面上会提示“合上笔记本盖子期间，探索不会推进”。
- **机器级资源调度**：全局只有一组信号量，同一时刻最多运行 1 个 GPU 作业。LLM 请求按 Provider 分别限流。多个工作空间共用这些配额。
- **成本**：Anthropic 实测，多 agent 研究的 token 消耗约为普通对话的 15 倍。M0 会实测每个阶段的消耗，再据此设定默认值。

### 5.6 提问机制（R6）

- **问题是类型化的对象**，字段包括：问题、为什么要问、选项、是否阻塞、关联的研究点或阶段。阻塞性问题没有默认值，agent 也不能自问自答。
- **阻塞判定写在代码里**
  - 只要会改变研究点的假设、指标、数据集、目标期刊、预算或伦理判断，就一律按阻塞处理。
  - 只影响措辞、排序或者回退成本很低的默认参数的，才可以记成非阻塞假设。
  - 每条非阻塞假设都要写明依据（来源文献，或者你以前的某次回答）。**没有依据的假设不允许写入，只能改成向你提问。**
- **`ask_policy` 设置**：strict 表示所有缺口都必须问；balanced 是默认值，按上面的规则判定。
- **存储与展示**
  - 问题存在事件日志里，重启也不会丢。
  - 在 CLI（`orange inbox`）和 GUI 的收件箱里都能看到，并支持系统通知；M2 再加飞书和邮件。
  - 一直没人回答时，agent 会一直等，每 12 小时提醒一次。
- **只停相关的部分**：阻塞时只有相关的研究点或分支会进入 `needs_input`，其他的照常运行。
- **实现**
  - 前台会话：用基座自带的提问工具（AskUser）。
  - 后台作业：用 Orange 自己的收件箱，加上 `DBOS.recv()` 实现持久化等待。
  - 核查发现，所有候选基座的后台子 agent 都没法可靠地阻塞等待用户回答，所以这部分必须由 Orange 自己实现。

### 5.7 子 agent 角色与模型路由（R8、R10）

| 角色 | 职责 | 建议的模型档位 | 权限 |
|---|---|---|---|
| Orchestrator | 规划（编排框架是确定性代码） | 强推理 | 只能调用 Orange 的工具 |
| Direction Clarifier | 领域扫描、提问 | 强推理 | 只读 |
| Explorer ×3 | 从不同视角生成研究点 | 中档 | 只读，可以检索文献 |
| Literature Scout | 多源文献检索 | 长上下文、便宜 | **不给 shell** |
| Novelty Critic | 严格判断新颖性，判定“不新”时必须引用具体论文 | 强推理，换一个模型家族 | 只读 |
| Judge Panel | 评分 | 至少 2 个模型家族 | 只读 |
| Venue Assessor | 判断期刊适配 | 强推理 | 只读 |
| Experiment Designer | 编写 contract.yaml | 强推理 | 只能写实验目录 |
| Experiment Engineer | 写实验代码、跑实验 | 编码能力强 | **在沙箱里运行，没有 API key，网络走白名单** |
| Run Monitor | 监控运行状态 | 不用 LLM | — |
| Data Analyst | 数据分析，只能通过脚本写入账本 | 编码 | 在沙箱里运行 |
| Writer / Typesetter | 写作、排版和编译 | 写作能力强 / 便宜 | 只能写 papers/ |
| Citation Verifier | 核验引用 | 便宜 | 以工具调用为主 |
| Reviewer | 审稿 | 不能和 Writer 用同一个模型 | 只读 |
| Embedder / Reranker | 嵌入和重排 | 本地小模型，和对话模型分开配置 | — |

模型选择按三级覆盖：应用默认 → 项目（`orange.toml`）→ 单次任务。每个角色都可以配置后备模型。

### 5.8 知识库与 Skill 分层（R1）

```
L0 内置：随 Orange 一起发布，只读，带版本号；M1 用 SHA-256 做校验，M2 再加签名
L1 组织 / 团队：M3 再做
L2 用户全局：~/.orange/skills、~/.orange/knowledge、~/.orange/memory
L3 项目：<ws>/.orange/skills、<ws>/knowledge
L4 会话：临时的，会话结束就丢弃
```

**Skill 和知识库各管什么**
- **Skill 负责“怎么做”。** 格式遵循 SKILL.md 标准，Orange 自己的扩展字段放在 `metadata` 里，比如 `orange.stage`、`orange.min-version`。
- **知识库包负责“是什么”。** 每个包带一份 `kbpack.toml` 清单。

**加载与覆盖**
- **同名时的优先级**：默认离项目越近越优先（L3 > L2 > L0），这样协作者打开同一个项目时，行为是一致的。
- **护栏**（比如引用核验、“不清楚就提问”）由钩子和权限强制执行，**不依赖 Skill**，因为 Skill 标准里没有锁定机制。
- **覆盖内置 Skill**：先复制到 L2 或 L3，并记下来源。内置 Skill 更新时，Orange 会把新旧版本的差异展示给你，由你决定是否跟进。

**中文化**：只写一份 SKILL.md，description 字段写成中英双语（不超过 1024 个字符）；按语言区分的说明放在 `references/` 目录下。标准的宿主程序不会识别 `SKILL.zh-CN.md` 这类文件。

**内置 Skill 的种子**（都要逐个核对许可）
- 可用：EvoSkills（Apache-2.0）、K-Dense Scientific Agent Skills（MIT）、Orchestra AI-Research-SKILLs（MIT）、AutoResearchClaw（MIT）。
- PaperSpine：你本机已经装了，许可需要核对。它自带一个降 AI 率的 humanize 模块，是否收录这个模块取决于 D11c 的选择。
- **academic-research-skills 的许可是 CC BY-NC 4.0，禁止商用**，按 D12 的推荐，不能放进内置层。

**文献来源**
- 默认使用的开放来源：OpenAlex、Crossref、arXiv、OpenReview、DBLP、PubMed/Europe PMC、Unpaywall、OpenCitations（CC0）。
- Semantic Scholar/Asta 只作为“非商业”可选项。PaperQA2 默认依赖 S2，商用版本里要把这项依赖关掉。
- **CNKI 没有公开的开发者 API**；万方、维普没有核实，推测情况类似。这些只支持导入 RIS、EndNote、NoteExpress 格式的文件，或者通过 Zotero 加茉莉花插件获取，不做爬取。
- Zotero 10 以后的本地 API 支持写入，Orange 把它做成可选的双向同步。

**保密模式**：先查本地镜像；对外只发关键词；调用外部语义搜索之前，先提醒你。

### 5.9 API 与模型管理（R10）

- **模型目录**：内置一份 models.dev 快照（MIT），你可以覆盖其中的条目。每个模型都标明它走哪种协议（openai-chat / openai-responses / anthropic-messages）。记录模型时**只记确切的快照 id**，不记 latest 这类别名。
- **Provider 配置**
  - 类型：OpenAI 兼容、Anthropic 兼容、Gemini、本地。另外还要填 base_url、区域（国内 cn 或国际 intl）和 key 的引用。
  - 内置了国内厂商的预设。
  - 每个 Provider 都标注它的数据保留政策，以及是否会把你的数据用于训练（附来源和核查日期）。
- **非模型类 API**：在同一个管理页里配置，包括 OpenAlex key、Semantic Scholar key、Crossref/Unpaywall 的联系邮箱、Zotero key、OpenReview 账号、SSH 主机和密钥、云 GPU、通知渠道。每一项都显示：是否已配置、今天的用量和限额、限流状态，并且有一个“测试连接”按钮。
- **API key 安全**
  - 所有 key 只存在系统钥匙串里。没有桌面环境的 Linux，改用口令加密的文件。
  - 配置文件里只放 key 的 ID。key 不写进工作空间，也不传进实验沙箱，日志里一律脱敏。
- **用量与预算**
  - 每次调用都记入预算账本，记录内容包括：模型的快照 id、提示词版本、输入 / 输出 / 缓存的 token 数、费用，以及这次调用属于哪个项目、哪个研究点、哪个阶段、哪个角色。
  - M1 先做项目和作业两级预算。超支后状态变为 `paused`，你可以“追加预算后继续”。

### 5.10 实验执行与证据账本（R7 第 4、5 阶段）

**运行规格**
- `RunSpec` 包含：argv 数组、工作目录、环境锁、只读输入、可写输出、网络白名单、资源、超时、预算。
- `run.json` 是权威记录；`cmd.sh` 只是给人看的版本。

**实验环境**
- 每个实验都有一个 `env/uv.lock`。需要 conda-forge、CUDA 工具链、R、Julia 或 C/C++ 库的实验，改用 pixi（`pixi.lock`）。
- **计算类理工科工具链**：
  - **MATLAB**：探测本机是否装有 MATLAB 且有许可，有就用 `matlab -batch` 运行；Orange 不分发 MATLAB，`run.json` 里记下版本和工具箱清单。没有 MATLAB 时，回退到 Octave。
  - **开源仿真软件**（OpenFOAM、LAMMPS、GROMACS、FEniCS 等）：M2 起通过 Docker 镜像运行，镜像摘要写进 `run.json`；在此之前只能用你本机已经装好的版本。
  - **多步仿真流水线**：M2 支持 Snakemake。
  - **商业求解器**（COMSOL、ANSYS、Abaqus）：M3 再做。由你自己安装，Orange 逐次征得你同意后调用，不放进沙箱。
  - **小实验的缩放规则**：用粗网格、小体系、更少的时间步或低精度先确认“信号是否存在”。`contract.yaml` 里要写清楚这样缩小规模之后，结论在多大范围内成立。
- 交互式分析在沙箱里的 Jupyter 内核中进行，但**最终的数字和图必须由非交互的脚本重新生成**。

**证据账本**
- `run.json` 记录：契约哈希、git commit 和尚未提交改动的哈希、配置哈希、环境锁哈希、数据清单哈希、随机种子、硬件和驱动信息、时间、退出码、费用、trace_id。
- `results/ledger.jsonl` **只能由分析代码写入**。
- 论文通过 `orange-values.tex` 中的 `\ov{...}` 宏引用账本里的数字。
- **正文数字扫描**：编译前运行 `orange lint-numbers`，扫描正文里的所有数字。年份、章节号、引用编号、公式常数，以及用 `\orangeraw{}` 手动标注的数字不算。其余数字只要没写成 `\ov{}`，就报错，论文也不能进入“可投稿”状态。

**防奖励黑客**
- 评估器和数据划分由 Orange 管理，实验 agent 只能读取。
- 每次实验后检查评估器是否被改过，以及测试集是否被动过。

**实验数据管理界面（第 5 阶段）**
- 运行列表：可以按实验或研究点筛选，显示状态、指标、随机种子、耗时、费用。
- 对比：多次运行的指标对比，以及曲线叠加。
- 标记：可以把一次运行标为“论文用”或“作废”。作废的运行不能被论文引用。
- 数据集登记：记录来源、许可、版本、哈希；也可以导入外部数据。
- 从账本一键生成图表，并能查看图表的来源。
- 导出复现包。

**实验跟踪**：权威记录是文件形式的账本。MLflow 和 W&B 只作为可选的镜像（M2）。

### 5.11 论文撰写与引用完整性（R7 第 6 阶段）

**论文与研究点的关系**
- 每篇论文在 `paper.toml` 里记录它用到了哪些研究点、哪些实验，一篇论文可以用多个研究点。
- 也支持不需要实验的论文类型（综述、理论、立场论文）。这类论文对契约和账本的要求放宽，但引用闸门不变。

**写作流程**
1. 生成大纲，由你确认。
2. 逐节撰写。
3. 组装 LaTeX，进入“编译 → 修错”循环。
4. M2 起增加版面检查：把 PDF 渲染成图片，用多模态模型查看排版问题。

**引用闸门**（阻塞式，不通过就不能进入下一步）
- 写作 agent 只能输出 `[@citekey]`，而且这个 citekey 必须已经存在于 library.json 中，并标记为“已核验”。
- 核验方式：通过 DOI、arXiv 或 DBLP 确认文献确实存在（没有 DOI 的 CS 会议论文用 DBLP），然后对标题、作者、年份做模糊匹配。
- 用 Crossref 收录的 Retraction Watch 数据检查是否已撤稿。
- M2 增加引用支撑检查：用 PaperQA2 类方法，确认被引的那段内容确实支持正文里的说法。

**图表**：一律由代码根据账本生成，并记录溯源信息。

**AI 使用账本**
- 记录每一节、每张图、每段代码分别是由哪个模型、哪一版提示词、在哪一天生成或修改的。
- 根据期刊政策画像，把披露声明放到期刊要求的位置。

### 5.12 论文审查（R7 第 7 阶段）

- 审稿方案见 D11b。
- 审稿人不能改稿，只能按严格的 JSON 格式输出意见，每条意见都要附证据和修改要求。
- “修改 → 再审”的循环有轮数上限。
- 如果用 Orange 审别人的稿件，会先提示你：IEEE、Springer Nature 等禁止把稿件上传到不合规的 AI 服务，这种情况下只能用本地模型。

### 5.13 本地化（R11）

**三个语言设置**（外加一个由它们推导出来的检索语言）
- `ui_locale`：界面语言，en 或 zh-CN。
- `agent_language`：对话、提问和报告用的语言。
- `paper_language`：每篇论文单独设置，它决定用哪个模板、是否启用 ctex/xeCJK、参考文献用 GB/T 7714 还是期刊指定的 CSL 格式、Word 用什么东亚字体。
- 检索语言：不单独设置，由上面几项推导。

**提示词**：系统提示词和 Skill 正文统一用英文，运行时再注入“输出语言”指令。

**稳定的英文键**：状态名、事件类型、阶段 id、目录名、文件 schema 都用固定的英文键，界面上再显示对应的本地化标签。

**词条体系**
- Web 端：用 react-intl（FormatJS，原生支持 ICU），或者 i18next 加 ICU 插件，在 M1 第 1 周定。词条结构和键对齐检查参考 Hermes、AgentScope、DeerFlow 的做法（见 D1′）。
- **Python 服务端和 CLI 没有现成的 i18n 体系**，统一用 ICU MessageFormat 格式的词条，具体选 Babel/gettext 还是 fluent.runtime，在 M1 第 1 周定下来。两端共用同一套键名和术语表。
- 如果拷入的 Web 词条不是 ICU 格式，就在 M1 第 1 周统一转换。

**CI 检查**：抽取未翻译的键；中英文的键、占位符是否一一对应；ICU 语法校验；硬编码的字符串；用伪语言构建后截图，检查中文的换行和排版。

**翻译流程**：M1 不部署 Weblate 或 Tolgee。中英词条放在同一个 PR 里提交，由你本人审核。M2 再接入翻译平台。

另外维护一个中英学术术语表 Skill，保证术语翻译一致。

### 5.14 测试与评测

**测试分层**
1. 单元测试和性质测试：状态机穷举、预算封顶、账本写入、引用匹配、迁移脚本。
2. 运行时契约测试：AgentRuntime 的实现（目前只有 Pydantic AI/Harness 一个；Harness 升级时也靠它兜底）都要通过同一组用例，包括结构化输出、工具调用、NeedsInput、取消、超时、用量上报。
3. 录制回放的集成测试：把真实的 LLM 和文献 API 响应录下来，CI 里回放，不花钱、结果确定。另外有一个 FakeModel，用来跑端到端测试。
4. 每晚冒烟测试：用便宜的模型跑一遍“初始化 → 输入方向 → 验证 1 个研究点”。

**评测金标集**（放在 `evals/`，带版本号）

| 评测集 | 怎么构造 | 看什么指标 | 初始门槛（M0 之后校准） |
|---|---|---|---|
| novelty-prior | 把已发表论文的核心贡献改写成研究点（CS/AI 和计算类理工科各占一半） | 能否找到原论文（recall@10） | ≥ 0.8 |
| novelty-fresh | 近 6 个月的新论文，检索截止到发表之前 | 是否误判为“已被否定” | 误否定率 ≤ 0.2 |
| venue-tier | OpenReview 上的录用 / 拒稿记录；CCF-A/B/C 的论文 | 等级准确率；和人类评分的相关性 | 先只记录基线 |
| citation-fake | 真引用，加上人工构造的假引用 | 假引用检出率；真引用误拒率 | 检出 100%，误拒 ≤ 2% |
| ask-or-not | 信息不足的方向描述 20 条、信息充分的 20 条 | 该问时问了、不该问时没问 | 召回率 ≥ 0.9 |
| score-stability | 同一个研究点，换措辞、换模型分别评分 | 各维度的标准差 | N、F 的标准差 ≤ 0.7 |
| provenance | Orange 生成的论文 | 没有来源的数字个数 | 0 |

**回归门禁**：只要改了提示词、Skill、评分规则或模型的默认值，CI 就跑一次小样本评测；结果比主分支差就不能合入。另外每周跑一次全量评测。

**人工评测**：你本人每月盲评一次排名靠前的研究点，这是判断新颖性和价值唯一可信的标准。

**评测预算**：开发期每个月单独留一笔 LLM 评测预算，例如 300–800 元。

### 5.15 Orange 自身的仓库结构

```
orange/
├─ packages/
│  ├─ orange-core/                 # 领域层，不依赖任何基座
│  ├─ orange-runtime/              # AgentRuntime 接口 + Pydantic AI/Harness 实现；唯一允许 import pydantic_ai(_harness) 的包
│  ├─ orange-capabilities/         # Orange 的研究点、知识库、文献、期刊、实验工具（与框架无关的工具定义；由 orange-runtime 包装成 capability，本包不 import pydantic_ai）
│  ├─ orange-server/               # FastAPI、鉴权、SSE、DBOS 工作流
│  └─ orange-cli/                  # Typer + Rich，只通过 SDK 访问 Server
├─ web/                            # pnpm：app/、sdk/（由 OpenAPI 生成）、locales/
├─ content/{skills,prompts,kb-venues,templates}/   # 和代码共用同一个版本号
├─ schemas/   migrations/   evals/   packaging/
├─ third_party/                    # 移植或拷入的代码（Harness 模块、DeerFlow batch_task、AgentScope 组件、EvoSkills …），附 LICENSE/NOTICE、上游 commit、CHANGES.md
└─ docs/
```
Python 部分用 uv workspace 管理，前端用 pnpm workspace，依赖统一哈希锁定。CI 里用 import-linter 检查各包之间的依赖边界。

### 5.16 打包、安装与更新

**平台**：M1 支持 macOS arm64 和 Linux x86_64，Windows 11 通过 WSL2 使用；原生 Windows 放到 M2。

**安装**
- 开发者：`uv tool install`。
- 普通用户：一行命令的安装脚本。它会下载固定版本的 uv 和 Python，在 `~/.orange/runtime/` 里建一个独立环境。Web 端的构建产物打包进 wheel，用户不需要装 Node。

**核心和可选组件分开**
- 核心包只包含 Server、CLI、Web、模型接入和文献连接器。原定“目标体积不超过 300 MB”已于 2026-11-29 取消，安装测试只记录体积，不设上限。
- 本地嵌入模型、MinerU、GROBID、TeX 都是可选组件，按需下载，每个组件一个独立的 uv 环境。

**国内网络**：支持配置 PyPI 镜像、ModelScope 和 HF 镜像。

**更新**
- `orange self update`，分 stable 和 beta 两个通道。**永远不会在后台静默自动更新**，只会提醒你。
- 更新前先备份，再做 schema 迁移。
- 依赖延迟引入：新发布的包至少要等 7 天，才允许进入锁文件。

### 5.17 本地服务安全基线（M0 必须全部通过）

**网络入口**
1. 只监听 127.0.0.1。CLI 优先通过 Unix 域套接字连接（权限 0600）。
2. 校验 `Host` 头，防止 DNS 重绑定攻击。
3. 校验 `Origin` 头，CORS 只放行 Orange 自己的源；所有会修改状态的接口都要求带上自定义请求头，防止跨站请求。
4. 访问凭据（token）存在 `~/.orange/server.json`（权限 0600）里。`orange web` 用一次性启动码换取 HttpOnly 加 SameSite=Strict 的 cookie。token 不会出现在 URL 或日志里。
5. 远程使用只走 SSH 隧道。如果要用 `--host 0.0.0.0`，必须同时加上 `--insecure-remote` 参数。

**文件访问**

6. 文件接口先解析真实路径，只允许访问工作空间内部的文件。

**防提示注入：按角色隔离权限**

7. 读取外部内容的角色，不能同时拥有 shell 权限、外网写权限和密钥（见 5.7）。所有入库的 PDF 都先去掉隐藏文字。

**子进程与第三方扩展**

8. 子进程用干净的环境变量启动，不继承 Orange 自己的 key。
9. 你安装的 Skill 如果带脚本，第一次运行前要你确认，并且在沙箱里执行。MCP Server 要锁定版本，并逐个授权。
10. agent 安装新依赖时，依赖必须在白名单里，或者经过你确认。

### 5.18 遥测与隐私立场

- **默认零遥测。** 崩溃报告是可选项，默认关闭；即使开启，也绝不上报提示词、研究点、论文、文献内容或文件路径。
- **关闭依赖的遥测。** 启动时统一关闭各个依赖自带的遥测，比如 HF Hub、MinerU、Logfire/OTel 导出器、DBOS Conductor、LanceDB 等，每一个都要逐个核查。CI 里有一项出网断言测试：只允许访问你配置过的模型 Provider 和文献 API。
- **数据流向面板。** 设置页里列出每个功能会访问哪些外部端点、会发送什么数据。
- **未发表的想法。** 可以把项目设成“只用本地模型”或者“只用零数据保留的 Provider”。

### 5.19 Schema 版本、迁移与备份

- **版本号**：`orange.toml`、事件日志、`run.json`、`ledger.jsonl`、期刊画像、知识库包都带 `schema_version`，并且在 `schemas/` 下有对应的 JSON Schema。
- **迁移规则**
  - 迁移只往前走，迁移之前先备份。
  - 如果工作空间的 schema 版本比当前程序新，就进入只读模式，并提示你升级程序。
- **工具命令**
  - `orange doctor` 检查：schema 版本是否匹配、索引是否需要重建、有没有孤儿作业、能不能读到钥匙串、工作空间是不是在同步盘里。
  - `orange migrate --dry-run` 先在副本上试跑迁移。
- **CI 测试**：保存每个已发布版本的样例工作空间，逐级迁移到最新版本，确认能顺利迁移。
- **导出导入**：`orange export` 和 `orange import`。正在运行的作业不会被迁移，只会标记为“需要重新启动”。
- **自动快照**：如果开启了 git，每完成一个阶段就自动提交一次。

### 5.20 提示词、评分规则与 Skill 的版本管理

- 提示词放在 `content/prompts/<角色>/<名称>.md`，文件头写明 `id`、`version` 和 `rubric_version`。
- 每次调用 LLM，都会记录 `prompt_id@version#hash`、模型的确切快照 id 和调用参数。
- 每个研究点的分数都会记录评分规则的版本。规则改版后，旧分数不再参与新的排序。系统提供“按新规则重新评分”的批量操作，执行前会先告诉你预估要花多少钱。
- 内置 Skill 和期刊画像跟着 Orange 版本一起发布，每次改动都必须通过 5.14 的回归门禁。

### 5.21 内置期刊和等级画像的编写与维护

- **工作量**：一个具体期刊画像，由 LLM 先抽取再人工核对，大约 1–2 小时；一个等级类画像需要懂行的人来写，大约 0.5–1 天。M1 的目标是 12–16 个等级类画像（含计算类理工科，例如“SCI Q1/Q2 计算力学”“EI 工程期刊”“北大核心 工程类”），外加不超过 5 个具体期刊画像，合计约 2–3 人周，这部分已经计入第 6 节的估算。
- **编写流程**：用 `orange-venue-builder` 抓取作者指南、AI 政策页和 OpenAlex 数据，生成草稿。每个字段都带上 `source_url`、`retrieved_at`、`verified_by`、`expires_at`。草稿经人工在 PR 中核对后才能合入。
- **有效期**：会议画像 12 个月、期刊画像 24 个月、AI 政策字段 6 个月。过期后，CI 会列出来，界面上会提示“数据可能已过时”。
- **自动生成的字段**：主题分布、示范论文 DOI，由定时任务自动生成。
- **版权**：aims & scope 只保存原文链接和简短摘要，不批量复制原文。

---

## 6. 路线图

以下估算基于已经确定的四项：D1 选 C（自建 Pydantic AI）、CLI 用子命令、学科覆盖 CS/AI + 数据科学 + 计算类理工科、先做研究点引擎。

### M0 技术验证（时间盒合计约 21 个工作日：1 人约 4–5 周，2 人并行约 3 周；按风险排序，每项都有退出标准）

| # | 验证项 | 时间盒 | 通过标准 | 不通过时怎么办 |
|---|---|---|---|---|
| P0-1 | **研究点质量**（最大的未知数）：选 3 个你熟悉的方向（**至少 1 个是计算类理工科**），每个方向做一次小规模探索，产出 10–15 个点。另外混入 10 个“已发表的想法”，即把近两年真实论文的核心贡献改写成研究点 | 5 天 | ① 10 个已发表想法里至少识别出 8 个，并找到正确的原论文 ② 你盲评 top-5，至少 2 个值得花一周深入 ③ 同一个点换 3 种措辞重评，N 分的标准差 ≤ 0.7 | 先改漏斗和提示词；如果 ① 低于 5/10，就取消自动晋级，改成人工确认 |
| P0-2 | **Pydantic AI 与 DBOS 的配合**：官方集成下的崩溃恢复；DBOS 单例怎么支持多个工作空间；后台提问用 `DBOS.recv()` 绕开“AskUser 会杀掉后台任务”的限制；用 DBOS 子工作流替代 TaskControl 做后台并行 | 3 天 | 在随机时刻 `kill -9` 10 次，10/10 都能恢复；预算账本和 Provider 账单误差 < 2%；恢复时间 < 30 秒；重启后阻塞提问仍在，回答后能继续跑 | 改成每个工作空间一个 worker 进程；若还不行，评估改用 Temporal |
| P0-3 | **Harness 适配层与升级演练**：用契约测试覆盖结构化输出、工具调用、NeedsInput、取消、超时、用量上报；然后把 Harness 实际升级一个小版本 | 3 天 | 升级的适配工作量 ≤ 1 人日；列出哪些模块需要拷进 `third_party/` 自己维护 | 把变动频繁的模块拷进来，不再跟进上游 |
| P1-4 | **成本与配额**：至少 20 个点、3 个方向（和 P0-1 一起做） | — | 拿到每个点 token、费用、OpenAlex 调用次数的 P50 和 P90；单点验证费用的 P50 不超过目标值（例如 5 元） | 调整漏斗，让便宜的筛选环节多挡掉一些 |
| P1-5 | **理工科执行器**：在一个计算类理工科方向跑通一次小实验。工具链包括 Python 数值计算（NumPy、SciPy、JAX）和一种非 Python 工具（R 或 Julia，用 pixi 管理）。如果本机有 MATLAB 许可，就用 `matlab -batch`，没有就用 Octave | 2 天 | `run.json` 的溯源信息完整；小实验在默认上限内跑完（例如用粗网格、小规模体系、减少时间步） | M1b 只保留在 M0 跑通的工具链，没跑通的放到 M2（M1a 本来就只支持 Python） |
| P1-6 | **Web 骨架**：一个页面接入 AG-UI 聊天流，再做一个领域页面（研究点看板），支持中英切换 | 2 天 | Pydantic AI 的 AG-UI 适配器能稳定流式输出；前台对话中能用 AskUser 卡片提问 | 改用自定义 SSE 事件 |
| P1-7 | **安装**：在全新的 macOS arm64、Ubuntu 24.04、Windows 11（WSL2）上测试，覆盖中文用户名路径和国内网络 | 2 天 | 从下载到完成 `orange init` 不超过 10 分钟（体积目标已于 2026-11-29 取消，只记录不设限） | 重新划分核心包和可选组件 |
| P1-8 | **本地服务安全**：按 5.17 的清单逐项自测 | 1 天 | 全部通过 | 不进入 M1 |
| P2-9 | **Apple Silicon 沙箱里能否用 GPU** | 2 天 | MPS 能在受限运行器里使用，或者确定一个降级方案 | 用降级方案：用户确认后在沙箱外运行 |
| P2-10 | **PDF 解析横评**：用你自己的 10 篇论文 | 1 天 | 选出默认解析器 | 先用 arXiv 源码 + pypdf |

M0 结束时开一次决策会，产出：
- 运行时方案定案，包括 DBOS 的部署形态和需要拷进来维护的模块清单；
- 成本基线；
- M1 的精确排期；
- 评测金标集 v0。

### M1 工作量自下而上复核（人周，按 C 方案；不含提示词和评分方法的反复调试）

| 模块 | 人周 | 模块 | 人周 |
|---|---|---|---|
| Server 骨架、鉴权、事件流（AG-UI + OrangeEvent）、会话、适配层 | 3–4 | 实验执行器、证据账本、数据页 | 4–6 |
| 工作空间、配置、schema 迁移 | 1 | 理工科工具链（pixi、R/Julia、MATLAB/Octave 探测） | 1–2 |
| Model Registry、API 凭据、预算 | 2–3 | 写作：模板、编译修错、引用闸门、AI 披露 | 4–6 |
| 提问收件箱、持久化等待 | 1.5–2 | 审稿 | 1.5–2 |
| 探索流程（含领域扫描、推理验证） | 4–6 | CLI | 1.5–2.5 |
| 文献连接器、缓存、限流 | 2–3 | Web：agent 交互（流式、工具调用、提问卡片、子 agent 进度） | 3–5 |
| 状态机、看板、自动/手动验证 | 1.5–2 | Web：Orange 页面 | 5–8 |
| 期刊评估、画像、导入器 | 3–4 | i18n | 1.5–2 |
| 期刊画像内容（含工程类期刊） | 2–3 | Skill 和知识库分层、LanceDB 检索 | 2–3 |
| 评测框架与金标集 | 2–4 | 打包安装 | 1.5–3 |
| **合计** | **约 47–72** | | |

- 移植能省一部分时间，但也要花时间读代码、翻译、补测试，所以上表**没有扣除移植节省的部分**。
- AI 辅助编程（比如用 Claude Code 开发 Orange 本身）可能明显压缩样板代码的工作量，但目前没有可靠数据，同样没有计入。

**M1a 研究点引擎（约 28–40 人周；1 人约 7–10 个月，2 人约 3.5–5 个月（算上协作开销约 4.5–6 个月））**
为了尽早用上，M1a 内部再分两个可用节点：
- **节点 1：自己先用起来（约 12–16 人周）**
  - 用 CLI 跑通全流程：方向 → 领域扫描 → 探索 → 研究点管理 → 快速验证（文献检索 + 推理验证）→ 等级类期刊评估 → 收件箱。
  - Model Registry 和三级模型路由。
  - Web 端先只做一个只读看板。
  - 安装方式为 `uv tool install`。
- **节点 2：M1a 完成**
  - “标准”验证深度：在本机跑小实验，计算类理工科只支持 Python。
  - 探索面板和探索报告。
  - Web 端 5 个核心页面（建议：研究方向、探索面板、研究点看板、研究点详情、收件箱），加上模型/API 设置页，以及 agent 交互界面。
  - 完整中英文。
  - 一行命令的安装脚本。
  - 期刊画像：12–16 个等级类画像（含工程类，比如“SCI Q1/Q2 计算力学”“EI 工程期刊”“北大核心工程类”），CCF 第 7 版下载，一个通用 CSV 导入器。
  - 写作环节先只做“导出写作包”。

**M1b 实验与写作（约 19–32 人周；与 M1a 相加等于上表合计 47–72 人周）**
- 实验：contract.yaml 审批流程、SSH 执行器、实验数据页、R/Julia/MATLAB 工具链。
- 写作：1–2 个 LaTeX 模板、编译修错循环、`orange-values.tex`、`lint-numbers`。
- 引用：引用闸门、撤稿检查、AI 披露。
- 审稿：一个方法审稿人加一个引用审稿人。

**M2 v1.0**

> 范围更新（2026-12-29）：和跑实验有关的条目（AIDE 树搜索、Docker 执行器、Snakemake、MLflow）按 2026-11-28 的决定不做。
> - **第一批（进行中）**：引用支撑检查（基于 Orange 自己的文献库和索引，不引入 PaperQA2）、多模型审稿团 + AC、自建期刊画像、Word 导出 + GB/T 7714（Pandoc 由用户自己安装）、CNKI / EndNote / NoteExpress 等导出文件的导入。
> - **等你提供材料**：OpenReview 校准（需要登录账号）、中科院 / 新锐 / JCR 专用导入器（需要真实导出文件）、中文期刊模板（需要期刊名和官方模板）、飞书 / 邮件通知（需要 webhook 或 SMTP 账号）。
> - **等盲评结果再定**：Elo 锦标赛排序。
> - **其余条目**（Zotero 同步、桌面壳、TUI、原生 Windows、ACP、插件 API、Skill 自动提案、定时触发、完整保密模式、Weblate、多模态版面检查）：第一批完成后再排。

- 评审与排序：Elo 锦标赛排序；多模型审稿团 + AC；OpenReview 校准；多模态版面检查；引用支撑检查（PaperQA2）；AIDE 树搜索。
- 期刊数据：JCR、中科院、新锐的专用导入器；扩充具体期刊画像，并支持你自建画像。
- 写作：Word 通道 + GB/T 7714；中文期刊模板。
- 集成：Zotero 双向同步，CNKI 等导出文件的导入。
- 执行：Docker 执行器（可用于 OpenFOAM、LAMMPS、GROMACS 等开源仿真软件）；Snakemake 多步仿真流水线。
- 实验跟踪与客户端：MLflow 镜像；Electron 桌面壳；原生 Windows；交互式对话终端（TUI）。
- 扩展与生态：通知推送；ACP；Orange 插件 API；Skill 自动提案；定时与事件触发；保密模式；Weblate。

**M3 v2**
- 多人实验室服务器版。
- Slurm、SkyPilot、Modal。
- 商业仿真软件（COMSOL、ANSYS、Abaqus）：用户自行安装，Orange 在用户授权下调用。
- 非计算类学科的验证插件。
- 进化式实验搜索。
- 用用户反馈校准期刊判断。

---

## 7. 主要风险

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| 研究点质量不够：新颖性误判，想法平庸 | 产品的核心价值不成立 | M0 的 P0-1 设量化门槛；评测金标集；每月人工盲评；必要时晋级改为人工确认 |
| Harness 处于 0.x，几乎每天发版；Pydantic AI V3 随时可能到来 | 升级后功能失效 | 成对锁定版本；所有调用集中在 `orange-runtime`；契约测试；每月升级一次；变动大的模块拷进 `third_party/` 自己维护 |
| 持久化执行下 AskUser 会杀掉后台任务 | 长时间探索时提问或并行中断 | 后台作业不用 AskUser，改走收件箱 + `DBOS.recv()`；后台并行用 DBOS 子工作流；P0-2 验证 |
| 自建 Server、Web 和 agent 交互的工作量比预期大 | 上线推迟 | M1a 先交付节点 1（以 CLI 为主）；Web 组件借鉴 AgentScope 和 Pax |
| 移植代码带来的许可和维护负担 | 法律风险，产生“死代码” | 遵守 D1′ 的许可规则；CI 做许可检查；每次移植附移植说明、`CHANGES.md` 和测试 |
| 本地服务被滥用：DNS 重绑定、跨站请求、提示注入后调用 shell | 远程代码执行 | 5.17 安全基线；按角色隔离权限 |
| 计算类理工科实验跑得太久，或依赖商业软件 | 小实验超出上限，或无法自动化 | 小实验用粗网格或小体系；超出上限的改走推理验证；商业软件放到 M3，由用户授权调用 |
| LLM 对新颖性和期刊的判断不可靠，工程类期刊尤其缺少校准数据 | 误判，白跑实验 | 多模型、多种措辞交叉评审，并报告分歧度；只给分级结论；工程类期刊标注“低置信度” |
| 长时间探索的成本失控 | 账单爆炸 | 设预算上限，超支就暂停；按阶段实测成本；便宜的筛选放在前面 |
| 文献 API 限流或收费 | 探索卡住 | 缓存；OpenAlex CC0 本地快照；在界面上显示限流状态 |
| 学术诚信：幻觉引用、编造数字、AI 使用未披露 | 被拒稿，声誉受损 | 证据账本、`lint-numbers`、引用闸门、AI 使用账本 |
| 供应链投毒 | key 被窃 | 哈希锁定依赖；新版本延迟 7 天才引入；key 只放钥匙串 |
| 期刊画像过期 | 给出错误结论 | 每个字段带有效期；CI 列出过期项；界面上提示 |
| 工作空间放在同步盘或外接盘上 | SQLite 损坏，作业变成孤儿 | 检测后提示；允许把缓存移到本机；作业标为 `orphaned` |

---

## 8. 需要你回答的问题

> ✅ 已确定（2026-11-27）
> - 第 1 题：基座 = C，自建 Pydantic AI。可以大改，也可以移植其他项目的优点，见 D1′。
> - 第 3 题：CLI = 子命令 + Web 为主。
> - 第 4 题：首发学科 = CS/AI + 数据科学 + 计算类理工科。
> - 第 20 题：M1 = 先做研究点引擎。
>
> 其余问题都附了推荐默认值。**没回答的题，一律按推荐值推进**；想改的话，告诉我题号即可。

**架构**
1. ~~基座~~ ✅ C
2. **团队几个人？**（Web 端已随 D4 定为 React + Vite，所以“Python 后端 + TS 界面”的双语言组合已经确定。如果只有你一个人，排期见第 6 节 M1a 标题里的“1 人约 7–10 个月”。）
3. ~~CLI 形态~~ ✅ 子命令 + Web
4. ~~首发学科~~ ✅ CS/AI + 数据科学 + 计算类理工科。补充一个小问题：你常用的工具链是什么？比如 MATLAB、COMSOL、OpenFOAM、R、Julia。（这决定 M1b 先支持哪几种。）
5. **部署形态**：单用户本地，外加可选的 SSH 远程 GPU（推荐）/ 纯本地 / 多人实验室服务器。
6. **未发表的想法能不能发给外部服务？** 云端 LLM 可以用，但对外文献检索默认只发关键词（推荐；M1 就按这个默认值做，完整的保密模式——先查本地镜像、调用外部语义搜索前先提醒——放到 M2）/ 必须纯本地保密。
7. **Orange 自身的许可**（D12）：先自用，依赖按“与 Apache 兼容”来挑（推荐）/ MIT 或 Apache 开源 / AGPL / 商业闭源。
8. **主要用户在哪里**：国内 / 海外 / 两者都有。（推荐：两者都支持，默认值跟随界面语言。）

**产品范围**
9. **默认支持哪些评价体系？**（推荐：CCF 第 7 版（初始化时下载）；中科院 2025 冻结版、新锐 2026、JCR 2026、北大核心、EI、CSCD 由你导入，M1 先用通用 CSV 导入器，M2 再做专用导入器；其他体系也提供导入接口。）**保存条件**：任一目标达到“边缘”就保存（推荐），还是必须“达标”？
10. **M1 要不要支持中文期刊论文和学位论文？**（推荐：放到 M2。）另外，**AIGC 立场**（D11c）选哪一项：A 透明优先（推荐）/ B 透明优先 + 检测率自查（适合学位论文）/ C 提供降 AI 率改写？这也决定 PaperSpine 的 humanize 模块收不收录（见 5.8）。
11. ~~M1 需要原生桌面应用吗~~ ✅ 不需要（随第 3 题和 D4 一起定了：以 Web 为主，Electron 桌面壳放到 M2）

**自主程度与预算**
12. **夜间可以自主做哪些事？**（推荐：在预算内，可以自动启动小实验、安装白名单里的依赖、下载小于 5GB 的公开数据集或模型。**使用云 GPU 之前必须先问你。**）
13. **默认预算**（推荐：每次夜间探索 8 小时 / 50 元 / 10 GPU 小时；每个研究点的验证不超过 10 元。M0 实测后再调整。）
14. **阻塞问题一直没人回答怎么办？**（推荐：一直等，绝不自动作答；每 12 小时提醒一次。）
15. **实验契约要不要你审批？**（推荐：超过 20 元才需要审批。）

**数据与规则偏好**
16. **你用 Zotero、EndNote 还是 NoteExpress？**（推荐：Zotero 做可选的双向同步。）
17. **工作空间要不要自动用 git 管理？**（推荐：要，但在 GUI 里隐藏 git，只显示“版本历史”和“回滚”。）
18. **同名 Skill 冲突时听谁的？**（推荐：项目级优先。）
19. **研究点状态以什么为准？**（推荐：以事件日志为准并纳入 git；`state.db` 作为可重建的投影。）

**工程与运营**
20. ~~M1 范围~~ ✅ 先做研究点引擎
21. **支持哪些平台？**（推荐：macOS + Linux + Windows（通过 WSL2）。）
22. **能否接受默认零遥测？**（推荐：能。）
23. **内置的期刊和等级画像由谁维护？**你是否愿意每月花 1–2 天核对过期字段？
24. **开发期每月的 LLM 评测预算是多少？**（推荐 300–800 元。）
25. **研究项目通常放在哪里**：本机、外接硬盘（比如现在的 /Volumes/CF700）、同步盘，还是网络盘？

---

## 附录 A：候选项目速查（2026-11-27）

| 项目 | 许可 | 技术栈 | 版本与活跃度 | 结论 |
|---|---|---|---|---|
| AgentScope 2.0 | Apache-2.0 | Python ≥3.11 + React | v2.0.0（2026-05-25）之后约两周一版；36.8k star | 未选作基座；**移植**其 Web 组件，**参考重构**其 RAG 和权限模式 |
| Hermes Agent | MIT | Python 3.14 + TS | v0.23.4（2026-11-24）；266k star；main 分支约每天 577 个提交 | 未选作基座；**移植或参考** Kanban 交互、任务类型注册、插件契约、i18n 检查 |
| Pydantic AI v2 + Harness | MIT | Python | 2.76 / 0.76（2026-11-27） | ✅ **已选定**（自建 Orange 的运行时，可大改） |
| LangGraph + Deep Agents | MIT（但 langgraph-api 是 Elastic-2.0） | Python | deepagents 0.7.42，Beta 阶段 | 不推荐作主线 |
| OpenCode v2 | MIT | TS/Bun/Effect/Solid | v2.4.2（2026-11-26）；229k star | 降级 |
| OpenScience | Apache-2.0 | TS/Bun | v2.0.153（2026-10-30）；4.4k star | 未选作基座；**参考重构**实验账本、研究循环、文献连接器和投稿前预检（移植成 Python） |
| EvoScientist | Apache-2.0 | Python + Next.js | v0.4.4（2026-11-20）；5.1k star | **直接移植** EvoSkills 的 Skill 内容；**参考重构** AutoSkills |
| DeerFlow 2.x | MIT（依赖里有 Elastic-2.0） | Python + Next.js | v2.2.0（2026-11-04）；85.9k star | 未选作基座；**直接移植** batch_task 等（不引入 Elastic-2.0 组件） |
| goose | Apache-2.0（AAIF） | Rust + Electron | v1.61.1 | 未入围：Rust 门槛高；子 agent 默认串行执行，超时 5 分钟 |
| OpenHands SDK | MIT | Python + React | SDK v1.64.1；官方 CLI 已停止维护 | 未入围 |
| Qwen Code | Apache-2.0 | TS | v0.28.7，正在为 1.0 做大规模重构 | 未入围 |
| Codex CLI | Apache-2.0 | Rust | 频繁发布 alpha 版 | 未入围：以 OpenAI 为中心，界面没有 i18n |
| Gemini CLI | Apache-2.0 | TS | 个人用户服务已于 2026-06-18 停止 | 排除 |
| Roo Code / Continue / Aider | Apache-2.0 | — | 分别是：已归档 / 停止维护 / 停滞 | 排除 |
| Crush / Open WebUI / LobeHub / Cherry Studio / Claude Code | 分别是：FSL / 品牌条款 / 派生需授权 / AGPL / 专有 | — | — | 因许可问题排除 |

## 附录 B：可以借鉴的研究类项目及其许可

| 项目 | 许可 | 借鉴什么 |
|---|---|---|
| Sakana AI-Scientist-v3 | Apache-2.0 | JSON 契约（idea_bundle、evaluation_evidence、claims_grounding、paper_review），直接移植 schema（只取 schema，不拷其余代码） |
| Sakana AI-Scientist v1/v2 | 自定义的 RAIL 类许可 | 只借鉴审稿表单的思路，不拷代码 |
| OpenScience | Apache-2.0 | 实验账本 schema、研究循环、文献连接器、投稿前预检（移植到 Python 时保留 NOTICE） |
| EvoSkills | Apache-2.0 | 内置 Skill 的种子：想法锦标赛、实验流水线、写作、审稿 |
| DeepScientist | Apache-2.0 | 三层漏斗、Findings Memory |
| InternAgent-1.5 / MLEvolve | Apache-2.0 | 进化式实验优化 |
| AIDE (WecoAI/aideml) | MIT | 有界的树搜索 |
| karpathy/autoresearch | README 里写的是 MIT，但仓库里没有 LICENSE 文件 | 只借鉴“固定预算，结果好就保留、不好就丢弃”的思路 |
| data-to-paper | MIT | 数据链路追溯 |
| PaperQA2 | Apache-2.0（默认依赖 S2） | 带引用的文献问答、引用支撑检查 |
| Ai2 ScholarQA | Apache-2.0 | 文献综述流水线 |
| OpenEvolve / ShinkaEvolve | Apache-2.0 | 进化式搜索 |
| STORM / Co-STORM | MIT | 先写大纲、再写带引用的长文 |
| AgentReview | Apache-2.0 | 审稿人角色模拟 |
| AutoResearchClaw | MIT | 6 种人机协作模式、4 层引用核验 |
| academic-research-skills | **CC BY-NC 4.0（禁止商用）** | 只能参考设计（比如 Journal-Fit Reviewer），不能放进内置层 |
| K-Dense Scientific Agent Skills | MIT | 内置 Skill 的种子 |
| CycleResearcher / DeepReviewer 权重 | 禁止商用 / 受限许可 | 不使用 |
| HKUDS AI-Researcher、POPPER | 打包元数据里声明了 MIT，但没有 LICENSE 文件，法律状态不明确 | 不拷代码 |
| Denario | GPL-3.0 | 不拷代码 |
