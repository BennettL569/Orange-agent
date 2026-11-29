# Orange 使用教程（v0.1）

[English](en.md) · [返回 README](../../README.md)

这份教程从安装开始，先用演示模式走通整个流程，再接入真实模型，用一个真实方向跑一次探索。文中每条命令都可以
直接复制；任何命令都可以加 `--help` 查看完整参数。

- [1. 安装与检查](#1-安装与检查)
- [2. 演示模式：十分钟走完全流程](#2-演示模式十分钟走完全流程)
- [3. 新建真实项目](#3-新建真实项目)
- [4. 配置模型](#4-配置模型)
- [5. 文献 API 与目标期刊](#5-文献-api-与目标期刊)
- [6. 研究方向](#6-研究方向)
- [7. 自动探索](#7-自动探索)
- [8. 管理研究点](#8-管理研究点)
- [9. 收件箱](#9-收件箱)
- [10. 预算与费用](#10-预算与费用)
- [11. Web 看板](#11-web-看板)
- [12. 设置](#12-设置)
- [13. 知识库与 Skill](#13-知识库与-skill)
- [14. 计算服务器与实验结果](#14-计算服务器与实验结果)
- [15. 写作包](#15-写作包)
- [16. 维护](#16-维护)
- [17. 常见问题](#17-常见问题)

## 1. 安装与检查

安装方式见 [README](../../README.md#安装)。最常用的是：

```sh
sh packaging/install.sh                       # 安装发布版（含 Web 界面）
sh packaging/install.sh --source dist         # 或者：安装自己用 scripts/build_release.sh 构建的 wheel
```

装好后检查：

```sh
orange --version          # orange 0.1.0
orange doctor             # 检查安装、工作空间和本地服务
```

`orange doctor` 会逐项显示 ✓ / ! / ✗：Orange 主目录、全局设置、服务连接、钥匙串、Web 界面文件、遥测是否关闭、
搜索索引、中断的作业等。第一次运行时它会顺带启动本地服务（“正在启动 Orange 服务…”）。

界面语言默认跟随项目设置，也可以临时指定：`orange --lang zh-CN doctor`，或设置环境变量 `ORANGE_LOCALE=zh-CN`。

**需要多少时间和空间。** 2026-11-28 在一台 macOS arm64 电脑上，从运行安装脚本到 `orange init` 完成用了不到一分钟
（直连测了四次，25–39 秒；走国内镜像测了三次，53–58 秒；网络慢时会更久）。装好后约占 530 MB：Orange 和它依赖的 Python 包约 465 MB，
Python 解释器约 67 MB。安装过程中 uv 还会留下约 440 MB 的下载缓存，可以用
`~/.orange/runtime/bin/uv cache clean` 清掉，不影响已经装好的 Orange。用户名或文件夹名里有中文和空格都没关系。

### 1.1 国内网络：使用镜像

在中国大陆，加一个参数就能让安装脚本改用国内镜像：

```sh
sh packaging/install.sh --mirror cn --source <dist 文件夹或发布地址>
```

`--mirror cn` 会把三类下载都换成国内镜像（2026-11-28 检查过，都能访问）：

| 下载什么 | 镜像 |
|---|---|
| Python 包（PyPI） | 清华大学 TUNA：`https://pypi.tuna.tsinghua.edu.cn/simple` |
| Python 解释器 | npmmirror：`https://registry.npmmirror.com/-/binary/python-build-standalone` |
| uv 本身 | 从上面的 PyPI 镜像下载 uv 的 wheel |

也可以只换其中一处，比如改用阿里云的 PyPI 镜像：

```sh
sh packaging/install.sh --mirror cn --pypi-mirror https://mirrors.aliyun.com/pypi/simple/
```

| 参数 | 环境变量 | 作用 |
|---|---|---|
| `--mirror cn` | `ORANGE_MIRROR=cn` | 使用上表的国内镜像 |
| `--mirror none` | `ORANGE_MIRROR=none` | 不用镜像，并且不再沿用记下的镜像设置 |
| `--pypi-mirror URL` | `ORANGE_PYPI_MIRROR`（uv 自己的 `UV_DEFAULT_INDEX`、`UV_INDEX_URL` 也可以） | PyPI 镜像（以 `/simple` 结尾的地址） |
| `--python-mirror URL` | `ORANGE_PYTHON_MIRROR`（或 `UV_PYTHON_INSTALL_MIRROR`） | Python 解释器的镜像 |
| `--uv-mirror URL` 或 `--uv-mirror pypi` | `ORANGE_UV_DOWNLOAD_URL` | uv 从哪里下载：GitHub 发布页的镜像，或者 `pypi`（从 PyPI 镜像下载） |

需要知道的几点：

- **设置会被记住。** 安装成功后，镜像设置保存在 `~/.orange/runtime/install.toml`。以后不带任何镜像参数重新运行
  安装脚本（比如升级时），会继续用这些镜像；`orange self update` 打印的升级命令里也会带上它们。加 `--mirror none`
  就不再使用。
- **校验照旧。** uv 的 SHA-256 写死在安装脚本里，无论从哪个镜像下载都必须对得上；Python 解释器由 uv 按它内置的哈希
  校验；Orange 自己的文件按 `SHA256SUMS` 校验。第三方 Python 包只核对版本号（`constraints.txt`），不核对哈希：
  `uv tool install` 会忽略约束文件里的哈希（2026-11-28 用 uv 0.13.9 实测）。所以要像信任 PyPI 一样信任你选的镜像。
- **Orange 自己的发布文件**（约 1.4 MB）仍然从 `--source` 下载，默认是 GitHub。GitHub 访问不畅时，可以先把发布文件
  下载到一个文件夹，再用 `--source 文件夹` 安装。
- 带用户名或密码的镜像地址只在这次安装中使用：不会写进文件，屏幕上也只显示成 `***`。
- 镜像只能看到你下载了哪些公开的软件包，收不到你的个人信息或研究内容。Orange 没有任何遥测。

**可选组件的镜像。** 本地嵌入模型、MinerU、GROBID 等可选组件（还没有发布）需要从 Hugging Face 或 ModelScope
下载模型。它们读取全局设置里的 `[mirrors]`：

```sh
orange config set --app mirrors.hf_endpoint https://hf-mirror.com
orange config set --app mirrors.model_source modelscope       # auto / huggingface / modelscope
orange config show --app mirrors
orange doctor                                                 # “下载镜像”一行列出当前生效的镜像和它们的来源
```

| 键 | 作用 |
|---|---|
| `mirrors.preset` | `cn`：以国内镜像为默认值；`none`：不用预设，即使安装时用了 `--mirror cn` |
| `mirrors.pypi_index` | 可选组件安装时用的 PyPI 镜像 |
| `mirrors.python_downloads` | 可选组件用的 Python 解释器镜像 |
| `mirrors.hf_endpoint` | Hugging Face 地址，例如社区维护的 `https://hf-mirror.com` |
| `mirrors.modelscope_endpoint` | ModelScope 地址，默认 `https://modelscope.cn` |
| `mirrors.model_source` | 模型从哪里下载：`auto`、`huggingface` 或 `modelscope` |

没设置的键沿用安装脚本记下的设置；用 `--mirror cn` 安装时，Hugging Face 默认走 hf-mirror.com，模型优先从
ModelScope 下载。镜像地址不能带用户名或密码（设置文件是明文）。这些设置不影响 Orange 调用大模型和文献检索的请求。

## 2. 演示模式：十分钟走完全流程

演示模式不需要 API key，也不会调用任何模型：所有“判断”都由离线脚本给出（内容带 `[DEMO]` 标记），文献检索使用
内置样例。用它来熟悉流程和界面最合适。

> 演示模式在**本地服务启动时**生效。如果已经有服务在运行，先 `orange server stop`。

```sh
mkdir demo-research && cd demo-research
export ORANGE_RUNTIME=demo
orange init --name "演示项目" --locale zh-CN
```

`--locale zh-CN` 会把这个项目的界面语言和 agent 语言设为中文；论文语言仍是英文（`paper_language = "en"`），要写中文论文可以用 `orange config set locale.paper_language zh-CN` 修改。

**设置方向。** Orange 会在后台用澄清清单检查它：

```sh
orange direction set "面向低资源语言的检索增强生成"
orange direction show
```

```
╭─ 研究方向（第 1 版） · 粗略 ─────────────────╮
│ 面向低资源语言的检索增强生成                  │
╰──────────────────────────────────────────────╯
清单
项目     理解为
领域  ✓  面向低资源语言的检索增强生成
问题  ✗  —
方法  ✗  —
...
这个方向还比较粗略（缺少问题、方法、数据、指标、算力）：用“orange direction scan”扫描领域，得到可以挑选的子方向。
```

**领域扫描并选子方向：**

```sh
orange direction scan                       # 启动扫描作业，例如 J0002
orange explore status --job J0002 --follow  # 等它完成
orange direction show                       # 列出 3–8 个子方向：热度、竞争程度、算力需求、期刊匹配度
orange direction select 2                   # 可以多选："1,3"
```

扫描还会在收件箱里放一个“研究范围”问题（`orange inbox`）。`orange direction select` 会直接选定子方向，
效果和回答这个问题相同。

**设置目标期刊**（期刊评估会对照它们）：

```sh
orange venue target add tier/ccf-b-ai-ml-conf
orange venue target add neurips --priority secondary
orange venue target list
```

**开始探索：**

```sh
orange explore start --hours 0.2 --max-rounds 3 --budget 5 --follow
```

`--follow` 会实时显示每一轮的阶段（探索、去重、筛查、打分、选择、验证、期刊评估……）、新增和淘汰的研究点数、
已花费用。按 Ctrl-C 只会停止观看，探索在后台继续。

**查看结果：**

```sh
orange point list                 # 研究点列表：状态、结论、综合分、达到的最高目标、费用、标记
orange point show P0005           # 详情：问题、假设、方法、七个维度的评分、期刊适配和差距清单
orange explore report             # 本次探索的报告（也保存在 direction/reports/<作业>.md）
orange web                        # 在浏览器里看同样的数据
```

**自己添加一个想法：**

```sh
orange point add "用跨语言检索蒸馏提升低资源语言 RAG 的召回率"
orange point verify P0001
orange inbox                      # 信息不够时，Orange 会就这个点提问
orange answer Q0002 --option 1    # 选第 1 个选项；也可以直接写文字回答
orange point verify P0001         # 回答后再验证一次
orange point show P0001
```

演示到此结束。`unset ORANGE_RUNTIME` 并 `orange server stop` 即可离开演示模式。

## 3. 新建真实项目

```sh
mkdir ~/research/rag-lowres && cd ~/research/rag-lowres
orange init --name "低资源 RAG" --locale zh-CN
```

`orange init` 会创建工作空间的目录结构（见 [README](../../README.md#工作空间结构)），并初始化 git 仓库用于自动快照
（不想要可以加 `--no-git`）：服务打开这个工作空间期间，每个作业结束、研究方向变化或研究点被修改后，
Orange 都会提交一次快照（`[git] auto_commit = false` 可关闭）。

打开 `ORANGE.md`，写下 agent 推断不出来的背景：可用算力、能用和不能用的数据、截止日期、偏好的方法和术语。
Orange 的每个任务开始时都会读取这个文件。

之后在这个文件夹（或任意子文件夹）里运行的命令都作用于这个项目；在别处运行时可以用 `-w 路径` 指定项目。

## 4. 配置模型

### 4.1 添加服务商

```sh
orange provider list                                             # 所有预设及其 key 状态
orange provider add deepseek --preset deepseek --key-stdin       # 粘贴 key，回车，Ctrl-D
orange provider add moonshot --preset moonshot --key-stdin
orange provider add dashscope --preset dashscope --key-stdin
orange provider test deepseek
```

- key 只保存在系统钥匙串里（macOS 钥匙串、Linux Secret Service），`~/.orange/config.toml` 里只有 key 的 id。
- 更换 key：`orange provider key deepseek --key-stdin`。
- 预设自带 API 地址；国内 / 国际区域用 `--region cn|intl` 切换，自建网关用 `--base-url`，没有预设的服务用
  `--kind openai-compatible --base-url …`。
- 本地模型：`orange provider add ollama --preset ollama`（不需要 key）。

### 4.2 为角色指定模型

```sh
orange model list --provider deepseek     # 可用的模型 id（来自 models.dev 目录快照）
orange model set --app orchestrator        deepseek:deepseek-v4-pro
orange model set --app direction_clarifier deepseek:deepseek-v4-pro
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3
orange model set --app venue_assessor      dashscope:qwen-max
```

| 角色 | 做什么 | 建议 |
|---|---|---|
| `orchestrator` | Web 对话页的主 agent | 强推理模型 |
| `direction_clarifier` | 澄清清单、领域扫描综述 | 强推理模型 |
| `explorer` | 生成想法卡（三个视角并行） | 中档、便宜的模型 |
| `literature_scout` | 文献相关的辅助工作，例如为你添加的研究点拟定检索关键词（见第 8 节） | 长上下文、便宜的模型 |
| `novelty_critic` | 对照检索结果判断新颖性 | 最好和 explorer 不是同一家族 |
| `judge` | 评审团打分、推理验证 | **至少 3 个模型、至少 2 个家族**（见下） |
| `venue_assessor` | 对照目标期刊画像评估 | 强推理模型 |

路由分三级：任务级 > 项目级（`orange model set` 不加 `--app`，写进 `orange.toml`）> 全局（`--app`，写进
`~/.orange/config.toml`）。

### 4.3 评审团

评审团用来给想法卡打分和做推理验证，规则是至少 3 个成员、至少 2 个模型家族，避免同一家厂商的模型给自己的
输出打分：

```sh
orange config set --app models.panels.judge '["deepseek:deepseek-v4-pro", "moonshot:kimi-k3", "dashscope:qwen-max"]'
orange model routing
```

`orange model routing` 列出每个角色实际使用的模型和设置来源；评审团一行会显示第一个成员，其余成员显示在
“备选”列。配置无效（成员太少、家族不够、模型 id 写错）时这里会报错。

### 4.4 你自己的模型服务器（实验室或云上的机器）

你自己运行的模型服务器，比如实验室 GPU 服务器或自己租的云主机上的 vLLM、Ollama、LM Studio、SGLang，
和其他服务商一样添加，填上地址并加 `--self-hosted`：

```sh
orange provider add lab --kind local --base-url http://gpu-box:8000/v1 --self-hosted
# vLLM 启动时用了 --api-key？在提示时粘贴这个 key（会存进钥匙串），或者之后再设置：
orange provider key lab --key-stdin
orange provider test lab
orange model set explorer lab:Qwen/Qwen3-32B          # 填服务器上报的模型名
```

- 这个标记的意思是“这台服务器是我自己在运行的”。只有加了标记的服务器，才会在设置了
  `privacy.local_models_only = true` 的项目里被当作本地模型；`orange provider list` 和 Web 设置页里
  “数据去向”那一列会显示“你的服务器 gpu-box”。
- 没加标记的网络服务器（比如学校共享的模型接口）不会被当作本地模型，因为那是别人的机器。之后可以用
  `orange provider self-hosted lab` 加上标记，用 `orange provider self-hosted lab --off` 取消（Web 设置页
  “模型服务商”里也有按钮；用 vLLM、Ollama、LM Studio 预设添加、填了实验室地址的服务商也有这个按钮）。
  云厂商的地址不能加这个标记。
- 标记只对你标记时的那个地址有效。之后如果改了这个服务商的 `base_url`，它会重新被当作网络上的服务器，
  直到你再标记一次；`orange provider list` 和设置页会提示这一点。只允许本地模型的项目拒绝使用你服务器上的
  模型时，错误信息里会给出解决的命令。
- 通过公网用明文 `http://` 访问的地址不能加这个标记，因为提示词会不加密地传输。请改用 `https`、服务器在
  VPN 或实验室网络里的地址，或者下面的 SSH 隧道。（在实验室网络里用 `http://gpu-box:8000` 或
  `http://10.x.x.x` 没有问题。）
- **服务器没有对外开放端口时，推荐用 SSH 隧道。** 在一个保持打开的终端里运行：

  ```sh
  ssh -N -L 8000:localhost:8000 alice@gpu-box      # 需要跳板机时加 -J alice@bastion
  orange provider add lab --kind local --base-url http://127.0.0.1:8000/v1
  ```

  这时地址在这台电脑上，不加标记也算本地模型。Orange 看不到隧道的另一头连到哪里，所以只对你自己运行的
  服务器使用隧道。
- 手动编辑 `~/.orange/config.toml` 时，要同时写上 `self_hosted = true` 和 `self_hosted_host = "gpu-box"`
  （也就是 `base_url` 里的主机名）；只写前一个不算数。
- key 不会通过明文 `http` 发往公网地址；走公网时请用 `https`（或者隧道）。

## 5. 文献 API 与目标期刊

```sh
orange api list
orange api add openalex --kind openalex --mailto you@example.com
orange api add crossref --kind crossref --mailto you@example.com
orange api add semantic_scholar --kind semantic_scholar --key-stdin    # 有 key 时
orange api test openalex
```

填写 `--mailto` 后，OpenAlex 和 Crossref 会把你的请求放进礼貌访问池，速度更稳定。

目标期刊决定了期刊评估对照哪些标准：

```sh
orange venue list --kind tier                     # 15 个等级类画像（CCF A/B/C、SCI Q1/Q2、EI、北大核心……）
orange venue list --search 机器学习
orange venue show tier/ccf-b-ai-ml-conf           # 等级、范围、评审标准、证据门槛
orange venue target add tier/ccf-b-ai-ml-conf --priority primary
orange venue target add tier/sci-q2-ml-datasci-journal --priority fallback
orange venue target remove tier/sci-q2-ml-datasci-journal
```

保存规则：一个研究点只要在**任一**目标上达到 `venues.save_threshold`（默认 `borderline`，即“接近”）就会保留。
否则状态为“未达任何目标”（below_bar），并附上每个目标的差距清单。

## 6. 研究方向

```sh
orange direction set "……一段话描述你的方向……"
orange direction set -f my-direction.md       # 从文件读取（"-" 表示标准输入）
orange direction set -e                       # 用 $EDITOR 编辑
orange direction show
```

`direction/direction.md` 是你写的文件，以它为准；也可以直接编辑这个文件。

Orange 用 6 项清单检查方向：领域、问题、方法、数据、指标、算力。是否缺项由代码统计，不由模型决定：

- **缺 3 项及以上 → 粗略方向。** 用 `orange direction scan` 扫描领域。它会检索近三年的高被引和最新文献，综合出
  3–8 个子方向，每个子方向列出热度、竞争程度、算力需求、期刊匹配度和关键文献（关键文献必须出自真实检索结果）。
  结果写在 `direction/scan.md`。然后用 `orange direction select 1,3` 选择子方向。选好之前，探索不会开始。
- **缺 2 项及以下 → 具体方向。** 每个缺项都会在收件箱里生成一个阻塞问题。回答记录在
  `direction/clarifications.md`，后续所有 agent 都会读到。

修改方向后，Orange 会重新检查清单，并把已有研究点标记为“需要重新检查”（列表里的 `~`）。

## 7. 自动探索

```sh
orange explore start --hours 2 --budget 30 --max-rounds 10 --depth quick --follow
```

| 参数 | 含义 | 默认值（`orange.toml`） |
|---|---|---|
| `--hours` | 时间窗（小时） | `explore.max_hours` = 8 |
| `--budget` | 本次窗口的费用上限（项目货币） | `budget.explore_window` = 50 |
| `--max-rounds` | 最多轮数（≤ 50） | `explore.max_rounds` = 10 |
| `--depth` | 验证深度 `quick` / `standard` / `deep` | `points.verify_depth` = standard |
| `--gpu-hours` | 验证实验的 GPU 时长上限 | — |
| `--prevent-sleep` | 探索期间不让电脑休眠 | 关 |
| `--follow` | 启动后实时观看 | 关 |

每一轮包括：读取上下文（方向、已有研究点、负面记忆、经验教训）→ 三个探索者并行生成想法卡（文献空白、方法迁移、
新数据 / 基准）→ 去重 → 每张卡做文献检索和新颖性粗筛 → 评审团按 N/S/F/V/C 打分 → 用 UCB 选出 top-k →
验证 → 期刊评估 → 记录经验。时间、预算、轮数用完，或者连续 3 轮没有新点时停止，并生成报告。

验证深度：

- `quick`：扩展文献检索、新颖性复核，再由 2 个家族的模型做推理验证。所有家族都通过才算“已验证（推理）”，
  意见分歧则为“不确定”。期刊评估按目标优先级逐个进行，任一目标满足保存规则就停止。
- `standard`：在 quick 基础上本该加一个最小验证实验（MVE）。v0.1 还没有实验执行器，所以会退回推理验证，
  并记录原因 `mve_fallback_reasoning`。
- `deep`：推理验证用 3 个家族；**每个**目标都做期刊评估，并加入额外的评审模型。

控制探索：

```sh
orange explore status            # 最近一次探索的进度
orange explore status --follow
orange explore pause             # 在下一个检查点（轮次或研究点之间）暂停
orange explore resume
orange explore cancel
orange explore report            # 默认看最近一次；也可以指定作业：orange explore report J0005
```

同一个项目同一时间只能有一个进行中的探索（包括暂停中的）。探索是持久化作业：关机或服务重启后，
下次服务启动会从最后完成的步骤继续，已经付费的模型调用不会重做。如果作业恢复时找不到工作空间文件夹（例如外接
硬盘没插），它会显示为“孤立”（orphaned）；文件夹回来后可以 `orange explore resume` 继续，或者 `cancel`。
文件夹还没回来时，`orange explore orphaned` 会列出这些作业（不需要在工作空间里运行），
`orange explore orphaned --abandon 作业ID` 可以放弃其中一个；网页的工作空间页面也会显示它们。

## 8. 管理研究点

```sh
orange point list                          # 默认隐藏已归档
orange point list --status verified,selected --sort score
orange point list --origin user --all      # 只看你添加的，包含已归档
orange point show P0007
```

状态：候选（candidate，agent 生成、已粗筛）、未验证（unverified，你添加的）、排队中（queued）、验证中、已验证、
不确定（inconclusive）、未达任何目标（below_bar）、已否决（rejected）、已选中（selected）、已归档。
列表最后一列的标记：★ 已置顶 · ? 需要你的输入 · ‖ 已暂停 · ! 失败 · ~ 需要重新检查 · ± 评审意见分歧。

```sh
orange point add "一句话想法" --hypothesis "可证伪的假设" --dataset MIRACL --paper 2401.01234
orange point verify P0007 P0008            # 可以一次验证多个
orange point verify P0007 --depth deep     # 深度验证（多一个模型家族复核，并评估所有目标）
orange point pin P0007                     # 置顶：验证时优先
orange point select P0007 --venue tier/ccf-b-ai-ml-conf --yes   # 选定要做的点，同时确认方向和主目标
orange point archive P0009 --reason "和组里的另一个项目重复"
orange point restore P0009
```

- 你添加的点：`points.verify_mode = "auto"`（默认）时立即进入验证队列，`manual` 时等你执行 `point verify`。
  假设或方法为空时，Orange 会先补全卡片；缺少关键信息时，只会就这个点提问，不会阻塞其他点。
  回答后，如果没有探索在运行，Orange 会自动为这个点开始一次验证。
- **Orange 怎样查找已有工作。** 它只把简短的关键词查询发给 OpenAlex、Crossref 和 arXiv，不会发送你写的句子：
  先从标题、问题、方法和声称的增量里挑关键词，组成几条各含 4 个词的查询；再加一条查询，只要论文含有其中最重要的
  10 个关键词中的任意一个就会返回。然后沿着 OpenAlex 的引用关系查看排名靠前的论文引用了谁、又被谁引用
  （只发送论文的公开编号）。最后在你的电脑上，用整张研究点卡片给所有结果重新排序。没有摘要的论文没法这样比较：
  如果标题里包含某条查询的全部关键词，它保留原来的位置，否则排在有摘要的论文后面，新颖性检查可能会漏掉它。
  agent 生成的点还会用探索者自己写的查询。你添加的点会先请 `literature_scout` 模型按领域里的常用说法给出 2–4 条关键词查询（一次便宜的模型调用；
  模型能看到卡片，和 Orange 用到的其他模型一样，文献服务只收到这些关键词）。这些查询会记作该点的检索查询
  （见 `evidence.md` 的来源部分），下次验证直接复用。不需要时可以用
  `orange config set literature.query_expansion false` 关闭；没有给 `literature_scout` 指定模型时会自动跳过。
- 已有结论（已验证、低于标准、已否决）的点被标记为“~ 需要重新检查”（方向变了，或者你改过 point.md 并 `point sync`）后，
  可以再用 `orange point verify` 重新验证；没有变化的结论不会重复验证。
- agent 生成但没通过门槛的点会归档成“负面记忆”，附上原因，以后不会再被提出来。

**直接编辑 `point.md`。** `points/P0007-<slug>/`（标题含中文等非拉丁字符时目录名只有编号，如 `points/P0013/`）下的 `point.md`、`evidence.md`、`critique.md`、`venue-fit.md`
是由事件日志生成的视图。在 `point.md` 里只修改 `orange:begin` 和 `orange:end` 标记之间的内容（标题、问题、
假设、动机、方法），然后运行：

```sh
orange point sync P0007
```

Orange 会导入改动的字段；如果这期间该点在别处被改过，会提示冲突。

## 9. 收件箱

```sh
orange inbox               # 待回答的问题；“阻塞”表示有东西在等它
orange inbox --all         # 包括已回答和已取消的
orange answer Q0003 --option 2
orange answer Q0003 "用 MIRACL 的 5 种低资源语言子集，指标用 Recall@20"
orange answer Q0003 --option 1 "补充说明……"     # 选项加备注
```

是否阻塞由代码规则决定（设置项 `points.ask_policy`：`balanced` 或 `strict`）。方向级问题（例如研究范围）会阻塞
整个探索；研究点级问题只阻塞那个点。

## 10. 预算与费用

```sh
orange budget                       # 总花费，默认按角色分类
orange budget --by stage            # 也可以按 point / model / day
orange budget raise 20              # 给项目追加预算
orange budget raise 5 --job J0005   # 给某个暂停的作业追加
orange explore resume
```

所有模型调用都会记账（`budget.currency` 默认人民币，美元价格按 `budget.usd_to_cny` 换算）。价格未知的模型
记为“未知”，不会算成 0。预算用完时作业会暂停（原因：预算），追加后可以继续。

如果 Orange 在模型调用进行到一半时被强行关掉（`kill -9`、进程崩溃），服务商通常照样会对这次请求收费。
作业恢复后会把这一步重新调用一次，两次都会记账：没拿到结果的那次标为“估算”，金额按重做那次计算。账本因此和
服务商的账单一致。多出来的这笔钱是崩溃造成的，不是重复记账。

### 10.1 成本报告：一个研究点要花多少钱？

```sh
orange budget report                      # 整个项目
orange budget report --job J0005          # 某一次探索或验证作业
orange budget report --since 2026-11-01   # 只看这一天（UTC）及以后的调用
orange budget report --json               # 全部数字，方便脚本处理
```

报告按研究点、按验证、按环节列出费用、token（输入加输出）和文献请求次数的中位数（P50）和第 90 百分位数
（P90），文献请求还按服务（OpenAlex、Crossref、arXiv 等）分开列：

- **每个研究点**：花在这个研究点本身上的钱，包括补全卡片、复查新颖性、评审团打分、推理验证和期刊适配。
- **每个研究点（含分摊）**：再加上产生这个研究点的那次探索的平均分摊（想法生成和初筛发生在研究点出现之前）。
- **每次验证**：验证一个研究点一次。
- **按环节**：账本里每个环节、每种计数单位各一行，后面再按服务列出各环节的文献请求。“计数单位”一栏说明按什么计：
  一个作业里的一个研究点；探索轮次中还没成为研究点的一张卡片（初筛和评审团的第一轮打分都发生在这时）；或者整个
  作业（生成想法、领域扫描）。所以“评分”会有按卡片计的一行；验证时如果给研究点重新打分，还会另有按研究点计的一行。

第一行把一次验证的费用中位数和 `budget.verify_cost_target`（默认 5，单位是 `budget.currency`）做对比。这是
目标，不是上限：超过了也不会停下任何作业。可以用 `orange config set budget.verify_cost_target 3` 修改，也可以
在 Web 设置的“预算”里修改，那里也用一张小表显示同样的数字。

文献请求按作业和研究点计数：发给服务的每一次请求都算，重试也算；Orange 自己缓存里取到的结果不花钱，单独计数。
作业以外的查询（对话页里的查询、`orange api test`）不算在报告里。这个版本之前跑过的探索没有文献计数（报告里会注明）。

## 11. Web 看板

```sh
orange web            # 打开浏览器（一次性登录链接）
orange web --no-open  # 只打印链接
```

Web 和 CLI 看到的是同一份数据，并通过 SSE 实时更新：概览、研究点看板、研究点详情（可以导出写作包，见第
15 节）、收件箱、方向页、探索面板（启动、暂停、继续、取消、报告）、设置（模型路由、服务商与 key、文献 API、
预算、目标期刊）、对话页（由 `orchestrator` 角色驱动，可以调用 Orange 的工具；有副作用的操作会先请你确认）。

登录链接只能用一次，而且很快就会过期；之后浏览器靠 HttpOnly cookie 保持登录。需要新链接时再运行一次 `orange web`。

## 12. 设置

```sh
orange config show                          # 项目设置（orange.toml）
orange config show explore.max_rounds
orange config set explore.max_rounds 20
orange config set points.verify_mode manual
orange config show --app                    # 全局设置（~/.orange/config.toml，不含 key）
orange config set --app locale.ui_locale zh-CN
```

值可以是数字、`true`/`false`、`null`（恢复默认）、JSON 列表或文本。常用项：

| 键 | 含义 |
|---|---|
| `locale.ui_locale` / `agent_language` / `paper_language` | 界面语言 / agent 写作语言 / 论文语言 |
| `points.verify_mode` | `auto` 或 `manual` |
| `points.verify_depth` | `quick` / `standard` / `deep` |
| `points.ask_policy` | `balanced` 或 `strict` |
| `explore.max_rounds`, `explore.top_k`, `explore.idle_rounds_stop`, `explore.max_hours` | 探索限制 |
| `budget.currency`, `budget.usd_to_cny`, `budget.project_limit`, `budget.explore_window` | 预算 |
| `budget.verify_cost_target` | 验证一个研究点的费用中位数目标，由 `orange budget report` 检查（10.1） |
| `venues.save_threshold` | `borderline` 或 `meets` |
| `literature.external_search` | `off` / `keywords_only` / `full`：允许发给外部文献服务的内容。设为 `full` 时，新颖性检查还会把卡片的标题、问题和方法发给 OpenAlex 做语义检索 |
| `literature.query_expansion` | `true`（默认）/ `false`：是否让 `literature_scout` 为你添加的研究点建议检索关键词 |
| `privacy.local_models_only` | `true` 时这个项目只允许本地模型：这台电脑，或者你标记为自己服务器的模型服务器（4.4） |
| `executors.default` | 本项目实验使用的计算服务器（`local` 或服务器 id，见第 14 节） |
| `models.panels.judge` | 评审团（JSON 列表） |

也可以直接编辑 `orange.toml`，它本身就是项目设置的权威来源。下载镜像（`mirrors.*`）是全局设置，见
[1.1 国内网络：使用镜像](#11-国内网络使用镜像)。

## 13. 知识库与 Skill

```sh
orange kb add ./my-kbpack               # 一个含 kbpack.toml 的文件夹；--scope user 表示对所有项目生效
orange kb list
orange skill add ./my-skill             # 一个含 SKILL.md 的文件夹
orange skill list                       # 按层级列出：内置、用户、项目
```

### 13.1 用自己的论文比较 PDF 解析器

知识库导入 PDF 时用的是内置的快速解析（第 0 层）。想知道它对你领域的论文效果如何，或者想看看 MinerU、
Docling 这类更重的解析器值不值得装，可以在 Orange 的源码目录里运行比较脚本（安装版里没有这个脚本）：

```sh
# 一个文件夹里放上你的 PDF；结果写到 --out，里面有提取出的全文，只留在本机，不要提交或分享
uv run --with pypdfium2 --with pdfminer.six python scripts/bench_pdf_parsers.py bench \
    --input ~/papers --out ~/orange-bench/out-mine
# 用浏览器打开 ~/orange-bench/out-mine/html/index.html：每页一行、每个解析器一列，逐页对照
```

没有参照文本时，脚本报告速度（秒/页）、内存、乱码比例和页眉页脚比例，再生成并排对照的网页，方便你用眼睛判断。
如果你手上有论文的 LaTeX 源码，把文件放成 `~/papers/<名字>/paper.pdf` 和 `~/papers/<名字>/src/*.tex`，
脚本就会以源码为参照，另外算出文本召回率和准确率、阅读顺序、公式和表格的还原程度。

MinerU 和 Docling 体积大（各自连同模型约 2–3.5 GB），脚本会把它们装进仓库之外的独立环境，不会动 Orange 自己的依赖：

```sh
uv run python scripts/bench_pdf_parsers.py setup --root ~/orange-bench/env mineru docling
uv run --with pypdfium2 --with pdfminer.six python scripts/bench_pdf_parsers.py bench \
    --input ~/papers --out ~/orange-bench/out-mine --tier1-root ~/orange-bench/env --offline --no-network
```

这样跑的是 MinerU 的 basic 档和 Docling 的默认流程。更慢的版本只有点名才会跑，比如
`--parsers mineru-standard`（MinerU 加上视觉语言模型，每页约 4 秒），或者
`--parsers docling-formula --timeout 3600`（Docling 加上公式模型，在笔记本上每页要一分钟以上）。

`--no-network` 让解析器在断网的系统沙箱里运行（连本机的连接也会被挡住），可以确认它们不会把你的论文或使用数据发出去。
解析器如果跑在另一台机器上（比如带 GPU 的服务器），可以用 `--command 名字='命令 {pdf} {out}'` 接入；这时 PDF
会离开本机，请只在你有意这样做时使用，而且不要加 `--no-network`。方法和我们在 10 篇 arXiv 论文上的结果见
`docs/dev/PDF-PARSER-BENCH.md`。

## 14. 计算服务器与实验结果

Orange 现在还不会自己运行实验（这个功能在计划中）。它已经能做的是：记住你用来计算的服务器，检查能不能连上，
并把你在那里算好的结果连同来源信息导入项目，写进证据账本（`results/ledger.jsonl`），以后论文里的数字都从这个
账本引用。

### 14.1 连接计算服务器

```sh
orange compute add gpu-box --host gpu-box.lab.example.edu --user alice \
    --identity-file ~/.ssh/id_ed25519 --label "实验室 A100"
# 需要经过跳板机：          --jump alice@bastion.example.edu
# 端口不是 22：             --port 2222
# --host 也可以填 ~/.ssh/config 里的别名
orange compute test gpu-box       # 用 ssh 连接，显示系统、Python、CPU、内存和 GPU
orange compute list
orange compute default gpu-box    # 本项目的实验使用 gpu-box（[executors] default）
orange compute remove gpu-box
```

- Orange 从不保存密码或私钥。它使用你的 SSH agent、你的 `~/.ssh/config`，或者你给出**路径**的密钥文件。
  如果在终端里运行 `ssh alice@gpu-box` 会要求输入密码，请先把密钥加载到 agent 里（`ssh-add ~/.ssh/id_ed25519`）。
- Orange 不会替你接受陌生的主机密钥。第一次请先在终端里手动连接一次（`ssh alice@gpu-box.lab.example.edu`），
  确认指纹后回答 `yes`，再运行 `orange compute test`。测试结果里会给出要输入的完整命令。
- 常见的测试结果：“还不在你的 SSH 已知主机列表里”（先手动连接一次）、“拒绝登录”（检查密钥或 agent）、
  “没有及时响应”（检查 VPN、端口、跳板机）、“找不到主机名”（检查拼写、VPN）。如果提示主机密钥**变了**，
  修改 `~/.ssh/known_hosts` 之前请先问一下服务器管理员。
- 设置了跳板机（`--jump`）时，跳板机也按同样的方式检查：不会弹出提示，连接超时也一样。连跳板机用的密钥来自
  你的 agent 或 `~/.ssh/config`。请先手动用 `ssh -J alice@bastion alice@gpu-box` 连接一次，让两台机器的
  主机密钥都记录下来。测试最多花费每台机器一个连接超时（默认 10 秒），再加 20 秒。
- Web 设置页的**计算服务器**里有同样的列表（添加、测试、删除）。
- 服务器是整台电脑共用的设置（`~/.orange/config.toml` 里的 `[compute.backends.<id>]`），项目只记录自己用哪一台。

### 14.2 导入结果

照常在服务器上运行实验，把这次运行的文件夹拷回来（`scp -r`、`rsync -a`），然后：

```sh
orange run import ~/Downloads/run-42 --title "LoRA 秩扫描" --point P0007 --backend gpu-box
orange run import ~/Downloads/run-43 --experiment E0001 --label rank=16   # 加到同一个实验里
orange run list
orange run show R0001
orange run mark R0001 for_paper
orange run mark R0002 void --reason "测试集混进了训练数据"
```

文件夹里可以有：

| 文件 | 内容 |
|---|---|
| `run.json` | 来源信息：`git_commit`、`git_dirty`（以及 `git_dirty_sha256`）、`contract_sha256`、`config_sha256`、`env_lock`（`{path, sha256}`）、`data_manifest_sha256`、`seeds`（或 `seed`）、`hardware`、`started_at`、`ended_at`、`exit_code`、`cost`、`argv`、`labels`；其他键原样保留 |
| `metrics.jsonl` | 每行一个 JSON 对象：`{"name": "bleu", "value": 31.5, "split": "test", "seed": 7, "step": 200}` 或 `{"step": 200, "loss": 0.31, "acc": 0.92}` |
| `metrics.json` | 最终值：`{"acc": 0.93}` 或 `{"acc": {"value": 0.93, "split": "test"}}` |
| `stdout.log`、`stderr.log`、`cmd.sh` | 日志和命令行 |
| `artifacts/…` 以及其他文件 | 放到 `artifacts/` 下 |

在训练脚本末尾生成 `run.json` 的一个小函数（`seed` 和 `started` 是你自己的变量；时间可以是 ISO 字符串，
也可以是 Unix 秒数）：

```python
import json, platform, subprocess, sys, time

def write_run_json(seed: int, started: float, exit_code: int = 0) -> None:
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
    json.dump({"git_commit": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain")),
               "seed": seed, "argv": sys.argv, "started_at": started, "ended_at": time.time(),
               "exit_code": exit_code,
               "hardware": {"hostname": platform.node(), "os": platform.platform()}},
              open("run.json", "w"))
```

- 文件夹会被复制到 `experiments/E0001-<标题>/runs/R0001/`，原来的文件夹不会被改动。指标值写进
  `results/ledger.jsonl`：每个指标（以及每个数据划分、每个随机种子）一条，优先用 `metrics.json` 里的最终值，
  没有就用最后一次记录的值。账本只由 Orange 追加，不要手动编辑。
- 缺少来源信息时照样可以导入，但这次运行会被标记为**不完整**；`orange run show` 会列出缺了哪些。来源信息完整，
  数字才能复现。
- 你的 `run.json` 会原样保留在 Orange 自己的记录旁边，文件名是 `run.source.json`。如果两个文件会变成同一个
  名字（比如 `x.txt` 和 `artifacts/x.txt`），两个都会保留：后一个放进 `artifacts/_renamed/`，导入时会告诉你。
- `metrics.jsonl` / `metrics.json` 里没有写 `seed` 的值，如果 `run.json` 里只有一个随机种子（`"seed": 3`），
  就用这个种子。
- 同样的文件只导入一次。如果你又导入了同一个文件夹（比如复制大文件夹时命令被中断了，或者文件夹拷了两份），
  Orange 会告诉你哪次运行已经包含了这些文件；确实需要第二份时用 `--allow-duplicate`。作废的运行，它的文件可以
  再导入。
- 请等运行结束后再导入：如果某个文件在复制过程中发生了变化（比如还在写的日志），Orange 什么都不导入，并请你
  稍后再试。
- `for_paper`（论文用）标出论文应该使用的运行。`void`（作废）必须写原因，而且不能撤销：作废的运行永远不能被引用。
  如果它其实有效，请重新导入为一次新的运行。
- 安全措施：文件夹里有指向外面的链接时，Orange 拒绝导入；`.git` 文件夹会被跳过；大小有上限（10 000 个文件、
  4 GB）。读不了的文件会让导入停下并给出文件名；磁盘满了也会干净地停下。产物文件（模型检查点等大文件）不进项目的
  git 历史；`run.json` 记录了每个文件的大小和 SHA-256。
- Web 端在研究点页面上显示它的运行记录（只读）。

## 15. 写作包

Orange 现在还不会自己写论文（这个功能在计划中）。研究点可以动笔时，先导出一个**写作包**：一个文件夹或一个
zip，里面是写论文需要从 Orange 拿到的全部材料，不该放的东西一样也没有。你自己、合作者或写作工具都可以从它开始；
以后的写作环节也会读取同样的写作包。

```sh
orange paper pack P0007                              # → papers/packs/writing-pack-P0007-<时间>/
orange paper pack P0007 P0012 --venue venue/iclr     # 多个研究点，并指定目标期刊
orange paper pack P0007 --zip --out ~/Desktop        # 打成一个 zip，放进已有的文件夹
```

不加 `--venue` 时，用这些研究点共同的主目标；没有的话用项目的主目标。包里有：

| 文件 | 内容 |
|---|---|
| `README.md` | 包里有什么、怎么用，以及如实说明：哪些论点已验证，哪些结论不明或还没验证，未解决的问题和提醒。用 agent 写作语言（`locale.agent_language`）写成 |
| `manifest.json` | 格式版本、Orange 版本、生成时间、各研究点及导出时的修订号、哪些内容没放进来以及原因、每个文件的 SHA-256 |
| `outline.md` | 按论文类型（实证型；没有任何实验时为理论型）生成的大纲骨架，遵循内置的 paper-drafting skill；没填的地方保留明显的 TODO |
| `points/P0007/card.md`、`card.json` | 研究点卡片：问题、假设、方法、数据集、声称的贡献、各项评分和评审理由、结论、期刊判断和短板、批评意见、验证评审、未解决的问题 |
| `references/references.bib`、`references.json` | 只含项目文献库里已核验、且没有撤稿记录的文献，每条都带核验记录。查不到是否撤稿的文献（比如没有 DOI 的预印本），以及有编辑部关注声明的文献，也会收进来，但会在 README 的提醒、`manifest.json` 和卡片上标出来，引用前请先核对 |
| `references/excluded.json` | 不能引用的文献：已撤稿、未核验，或者还不在文献库里 |
| `evidence/` | 和这些研究点关联的运行记录（14.2）：各自的 `run.json` 和证据账本里的条目。作废的运行不放进来 |
| `venue/requirements.md`、`profile.json` | 目标期刊的范围、篇幅或页数限制、评审标准、证据要求和 AI 使用政策 |

- 不存在的研究点会被拒绝。没通过验证的研究点照样会放进包里，但会给出提醒；README 会要求把它的论点写成待检验
  的假设。
- 第三方 PDF 和抽取出来的全文永远不会放进写作包，运行产物和日志也不会。你添加研究点时给的本地文件路径（比如
  “下载”文件夹里的某个 PDF）不会写进 `card.json`，DOI 和 arXiv 编号会保留。运行记录的 `run.json` 只有在它是
  工作空间里的普通文件、而且是有效的运行记录时才会复制，绝不通过链接读取；否则不放进来并给出提醒，这条运行的账本
  条目照常收入。
- Orange 不会覆盖任何东西：目标位置已经存在时直接拒绝。`papers/packs/` 不进项目的 git 历史，因为写作包随时
  可以重新导出。同一状态下导出两次，文件完全相同，只有 `manifest.json` 里的 `created_at` 不同。只有一个例外：
  目标期刊画像里的某些信息过了有效期以后，再导出时 `README.md` 和 `venue/requirements.md` 会注明这一点，
  `manifest.json` 也会列出这些字段（`venue.outdated`）。文件夹名或 zip 文件名里带有导出时间。
- `--out` 要写运行 Orange 那台电脑上的绝对路径（可以用 `~`）；如果是已有的文件夹，写作包会放进这个文件夹里。
  Orange 自己的文件夹（`.orange`、`.orange-cache`、`.git`）不能作为目标。
- 在 Web 端，研究点详情页上有 **导出写作包** 按钮（打成 zip，并给出下载链接）。要把多个研究点放进同一个包，
  在 **研究点** 页面切换到 **列表**，勾选这些研究点后一起导出（最多 20 个）。

## 16. 维护

```sh
orange doctor                # 体检
orange server stop
orange doctor --rebuild      # 从事件日志重建状态缓存（需要先停止服务）
orange migrate --dry-run     # 检查工作空间格式版本
orange export -o ~/backup/   # 导出 zip（不含缓存、PDF 和实验代码）
orange self update           # 显示升级命令（带上安装时记下的镜像设置）；Orange 不会自动更新
```

## 17. 常见问题

**设置了 `ORANGE_RUNTIME=demo` 却没有进入演示模式。** 演示模式在服务启动时决定。先 `orange server stop`，再在同一个
终端里运行命令。`orange doctor` 的 “服务器” 一行会显示 `runtime: demo`。

**Linux 服务器上没有钥匙串。** Orange 会改用口令加密的 `~/.orange/secrets.enc`。也可以设置
`ORANGE_SECRETS_BACKEND=file`，或者用 `ORANGE_SECRET_<ID>` 环境变量提供 key（例如 `ORANGE_SECRET_DEEPSEEK`）。

**提示“已经有一个探索在进行”。** 同一项目同时只能有一个探索，暂停中和孤立的也算。先 `orange explore status`
看看，再 `resume` 或 `cancel`。

**探索暂停了。** 看状态面板里的原因（`orange explore status`）：预算用完时先用
`orange budget raise 金额 --job 作业ID` 追加（项目预算用完则不加 `--job`），再 `orange explore resume`，
预算追加之前的 `resume` 会被拒绝；你手动暂停的直接 `resume`。

**想把 Orange 的数据放在别处。** 设置 `ORANGE_HOME`。工作空间本身可以放在任何文件夹；但不建议放在 iCloud、
Dropbox 等同步盘里，`orange doctor` 会提示这一点。

**Web 页面显示“尚未构建”。** 说明安装来源里没有 Web 构建产物（例如从 git 安装）。请改用发布版 wheel 安装，
或者在源码目录运行 `scripts/build_web.sh` 后用 `sh packaging/install.sh --source . --force` 重新安装。
