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
- [13. 知识库、项目简介与 Skill](#13-知识库项目简介与-skill)
- [14. 计算服务器与实验结果](#14-计算服务器与实验结果)
- [15. 写作包](#15-写作包)
- [16. 维护](#16-维护)
- [17. 常见问题](#17-常见问题)

## 1. 安装与检查

安装方式见 [README](../../README.md#安装)。最常用的是：

```sh
sh packaging/install.sh                       # 安装已发布的版本（含 Web 界面）
sh packaging/install.sh --source dist         # 或者：安装自己用 scripts/build_release.sh 构建的版本文件
sh packaging/install.sh --source .            # 或者：从当前源码目录安装（在源码目录里运行）
```

**目前还没有发布任何版本。** 在第一个版本发布之前，第一条命令会提示“无法下载”，并列出其他安装方式：从源码目录
安装（`--source <源码目录>`；先运行 `scripts/build_web.sh` 才会带 Web 界面），或者从别人给你的版本文件安装
（`--source <文件夹>`）。也可以从 git 安装，不需要登录 GitHub（`--source git+https://github.com/BennettL569/Orange-agent`）。
详见 [packaging/README.md §1.2](../../packaging/README.md#12-installing-without-a-published-release)。

装在哪里：所有内容都装在 `~/.orange/runtime/` 下。Orange 自己的运行环境是 `~/.orange/runtime/env`，它用的 Python
解释器在 `~/.orange/runtime/python`，`orange` 命令是 `~/.local/bin` 里的一个链接（如果这个文件夹不在 `PATH` 里，
安装脚本会告诉你要加哪一行）。系统里的其他东西都不会被改动。已经安装过时，不加 `--force` 安装脚本不会做任何改动；
要更新请用 `orange self update`（16.5）。

**卸载：** 删除 `~/.orange/runtime` 和 `~/.local/bin/orange`。`~/.orange` 里的其他内容是你的设置、工作空间登记表和
备份；工作空间本身在你创建它们的位置。

装好后检查：

```sh
orange --version          # orange 0.1.0
orange doctor             # 检查安装、工作空间和本地服务
```

`orange doctor` 会逐项显示 ✓ / ! / ✗：Orange 主目录、全局设置、服务连接、钥匙串、Web 界面文件、遥测是否关闭、
搜索索引、中断的作业、编译论文用的 TeX 引擎（见 15.1）等。第一次运行时它会顺带启动本地服务（“正在启动 Orange 服务…”）。

界面语言默认跟随项目设置，也可以临时指定：`orange --lang zh-CN doctor`，或设置环境变量 `ORANGE_LOCALE=zh-CN`。

**需要多少时间和空间。** 2026-11-28 在一台 macOS arm64 电脑上，从运行安装脚本到 `orange init` 完成用了不到一分钟
（直连测了四次，25–39 秒；走国内镜像测了三次，53–58 秒；网络慢时会更久）；2026-12-04 用现在的安装脚本测得 26 秒。
装好后约占 540 MB：Orange 和它依赖的 Python 包约 470 MB，Python 解释器约 67 MB。安装过程中 uv 还会留下约 440 MB 的下载缓存，可以用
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
  安装脚本（比如升级时），会继续用这些镜像；`orange self update` 运行新版本的安装脚本时也会带上它们。加
  `--mirror none` 就不再使用。
- **校验照旧。** uv 的 SHA-256 写死在安装脚本里，无论从哪个镜像下载都必须对得上；Python 解释器由 uv 按它内置的哈希
  校验；Orange 自己的文件按 `SHA256SUMS` 校验。每个第三方 Python 包都按 Orange 锁文件里记录的 SHA-256 校验（发布版的
  `requirements.txt`，用 `uv pip sync --require-hashes` 安装），所以镜像无法换掉任何文件：它只决定这些完全相同的文件
  从哪里下载。
- **Orange 自己的发布文件**（约 3 MB）仍然从 `--source` 下载，默认是 GitHub。GitHub 访问不畅时，可以先把发布文件
  下载到一个文件夹，再用 `--source 文件夹` 安装。
- 带用户名或密码的镜像地址只在这次安装中使用：不会写进文件，屏幕上也只显示成 `***`。
- 镜像只能看到你下载了哪些公开的软件包，收不到你的个人信息或研究内容。Orange 没有任何遥测。

**可选组件的镜像。** 可选组件（见 1.2：本地嵌入和重排模型、MinerU、GROBID、TeX Live）要从 PyPI 下载 Python 包，
从 Hugging Face 或 ModelScope 下载模型。它们读取全局设置里的 `[mirrors]`：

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

### 1.2 可选组件

Orange 有些部分体积大、只对一部分用户有用，所以不随安装一起下载。需要时再逐个安装：

| 组件 | 用途 | 下载量（约） |
|---|---|---|
| `qwen3-embedding` | 本地嵌入模型（Qwen3-Embedding-0.6B），供 `embedder` 角色使用：在本机计算文本向量 | 2.3 GB |
| `qwen3-reranker` | 本地重排模型（Qwen3-Reranker-0.6B），供 `reranker` 角色使用 | 2.3 GB |
| `mineru` | MinerU：带版面分析的 PDF 解析器（阅读顺序、公式、表格、扫描页），供知识库使用 | 2.1 GB |
| `grobid` | Docker 中的 GROBID：为本身没有标题的知识库 PDF 提供标题（作者和参考文献暂未使用） | 0.5 GB |
| `texlive` | TeX Live 的 Docker 镜像：本机没有安装 TeX 时用来编译论文 | 2.6 GB |

```sh
orange component list                           # 有哪些组件、装了哪些
orange component install qwen3-embedding        # 先列出下载源、许可、大小和安装路径，确认后再安装
orange component install mineru --accept-license
orange component status mineru                  # 详细信息、最近一次错误和安装日志的末尾
orange component status mineru --check          # 运行自检
orange component remove mineru
```

`install` 会一直显示进度直到完成（加 `--no-follow` 则立即返回，之后用 `orange component status` 查看进度）。
按 Ctrl-C 会取消安装。取消或失败的组件算作未安装；再次安装会从头开始，但已经下载并校验过的模型文件会保留，不必重新下载。

需要了解的几点：

- **哪些内容会联网。** 只有安装时会下载，来源就是安装前列出的那些（PyPI 或你的 PyPI 镜像、Hugging Face / ModelScope
  或 1.1 节里设置的镜像、Docker Hub）。每个软件包都要和 Orange 锁定的哈希值一致。Qwen 模型只下载锁定清单里的文件，
  每个文件都要和锁定的 SHA-256 一致（有文件被改动或多出文件，安装就会停止），所以镜像无法替换它们。装好之后本地模型和
  MinerU **离线运行**：它们的进程拿不到代理设置和任何 API 密钥；系统支持时（macOS、大多数 Linux）还会在禁止联网的沙箱里
  运行；它们的遥测全部关闭。GROBID 在本机的 Docker 中运行，只有本机能访问它，它的联网查询（Crossref）是关闭的；但 Docker
  不会切断容器本身的网络。编译论文时，TeX Live 镜像在没有任何网络的容器中运行。
- **装在哪里。** 每个组件在 `~/.orange/runtime/components/<id>/` 下有自己的文件夹，里面是它自己的 Python 环境、模型、
  缓存和日志（`logs/install.log`）。移除组件会把这些全部删掉。Docker 组件（`grobid`、`texlive`）则是 Docker 镜像，
  需要 Docker Desktop 或 Docker Engine 在运行。
- **支持的平台。** 本地模型和 MinerU 支持 macOS（Apple 芯片）和 Linux（x86_64）。Linux 上的下载量更大（torch 的 CUDA 库）。
  设置 `[components] device = "cpu"` 可以让它们（包括 MinerU）都不用 GPU，例如 MinerU 用完显存时。
- **MinerU 的许可。** MinerU 采用“MinerU Open Source License”（Apache-2.0 加上附加条款）。请先阅读条款
  （`orange component status mineru` 里有链接），再用 `--accept-license` 表示同意，或者回答 `install` 提出的问题。
- **装好之后有什么变化：**
  - `mineru`：知识库改用 MinerU 读取 PDF，不再用内置读取器。隐藏文字照样会被去掉（见第 13 节）：MinerU 分不清可见和隐藏的文字，
    所以每个 PDF 都先由内置读取器检查一遍，含有隐藏文字的页面（以及它前后相邻的页面）用内置读取器的文字，不用 MinerU 的。
    下次更新索引时会重新读取已有的 PDF，PDF 多时需要一段时间
    （在 Apple M4 上每页约 1.6 秒）。MinerU 读不了的文件会自动改用内置读取器，并且只有在文件改动或重新安装 MinerU 之后
    才会再用 MinerU 试一次。如果是 MinerU 本身出了问题（无法启动，或者连续几个文件都崩溃），Orange 会暂时改用内置读取器，
    大约十分钟后再试 MinerU；MinerU 已经读过的 PDF 保留 MinerU 的文本（重新安装 MinerU 期间也是如此）。想继续用内置读取器：
    `orange config set --app components.pdf_parser pypdf`。
  - `grobid`：此后知识库读取的 PDF（新增或改动的文件）如果本身没有可用的标题（没有标题，或者只是“Microsoft Word -
    draft.docx”这类占位文字），会使用 GROBID 读出的标题。`components.pdf_metadata off` 可以关掉。
  - `qwen3-embedding` / `qwen3-reranker`：`orange model list` 里会出现 `local:qwen3-embedding-0.6b` 和
    `local:qwen3-reranker-0.6b`，可以指定给 `embedder` 和 `reranker` 角色：知识库随后就在本机按意思检索、给结果重新排序（见 4.5）。
  - `texlive`：编译论文时可以使用 Docker 中的 TeX Live（见 15.1）。
- `orange doctor` 有一行 **可选组件**：列出已安装的组件，以及需要处理的组件（安装失败，或者已安装的版本和 Orange
  现在要安装的不一样：重新安装即可更新）。

## 2. 演示模式：十分钟走完全流程

演示模式不需要 API 密钥，也不会调用任何模型：所有“判断”都由离线脚本给出（内容带 `[DEMO]` 标记），文献检索使用
内置样例。用它来熟悉流程和界面最合适。

> 演示模式在**本地服务启动时**生效。如果已经有服务在运行，先 `orange server stop`。

```sh
mkdir demo-research && cd demo-research
export ORANGE_RUNTIME=demo
orange init --name "演示项目" --locale zh-CN
```

`--locale zh-CN` 会把这个项目的界面语言和智能体（Agent）语言设为中文；论文语言仍是英文（`paper_language = "en"`），要写中文论文可以用 `orange config set locale.paper_language zh-CN` 修改。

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
orange point add "用跨语言检索蒸馏提升低资源语言 RAG 的召回率" \
  --paper arXiv:1706.03762 --dataset MIRACL
# Orange 查找这篇论文、起草卡片（问题、假设、方法、验证计划……），展示出来并问“确认这份草稿吗？”；
# 回答 y，或者以后再运行 `orange point confirm P0011`
orange inbox                      # 信息不够时，Orange 会就这个点提问
orange answer Q0002 --option 1    # 选第 1 个选项；也可以直接写文字回答（草稿会重新起草）
orange point confirm P0011        # 确认草稿：之后才会核验和打分
orange point show P0011
```

也可以从笔记里一次导入多个想法：`orange point import ideas.md`（见 8.2 节）。

演示到此结束。`unset ORANGE_RUNTIME` 并 `orange server stop` 即可离开演示模式。

## 3. 新建真实项目

```sh
mkdir ~/research/rag-lowres && cd ~/research/rag-lowres
orange init --name "低资源 RAG" --locale zh-CN
```

`orange init` 会创建工作空间的目录结构（见 [README](../../README.md#工作空间结构)），并初始化 git 仓库用于自动快照
（不想要可以加 `--no-git`）：服务打开这个工作空间期间，每个作业结束、研究方向变化或研究点被修改后，
Orange 都会提交一次快照（`[git] auto_commit = false` 可关闭）。

打开 `ORANGE.md`，写下智能体推断不出来的背景：可用算力、能用和不能用的数据、截止日期、偏好的方法和术语。
Orange 的每个任务开始时都会读取这个文件。

之后在这个文件夹（或任意子文件夹）里运行的命令都作用于这个项目；在别处运行时可以用 `-w 路径` 指定项目。

## 4. 配置模型

### 4.1 添加服务商

```sh
orange provider list                                             # 所有预设及其密钥状态
orange provider add deepseek --preset deepseek --key-stdin       # 粘贴密钥，回车，Ctrl-D
orange provider add moonshot --preset moonshot --key-stdin
orange provider add dashscope --preset dashscope --key-stdin
orange provider test deepseek
```

- 密钥只保存在系统钥匙串里（macOS 钥匙串、Linux Secret Service），`~/.orange/config.toml` 里只有密钥的 id。
- 更换密钥：`orange provider key deepseek --key-stdin`。
- 预设自带 API 地址；国内 / 国际区域用 `--region cn|intl` 切换，自建网关用 `--base-url`，没有预设的服务用
  `--kind openai-compatible --base-url …`。
- 本地模型：`orange provider add ollama --preset ollama`（不需要密钥）。
- 数据政策：表格里有一列**训练用途**（厂商是否可能用你的提示词训练、是否仅免费额度用于改进产品、已查但政策未写明
  API 是否用于训练，本地运行时显示“本机运行”）。`orange provider list --policy` 会为每个服务商多显示一行：
  数据保留声明、核查来源和日期。本地运行时显示“在你自己的机器上运行”的说明；不再指向本机的服务商不显示政策。
  网页端“设置 → 模型服务商”的内置服务商下方显示同样的说明；这些说明只是各厂商关于其官方 API 的公开声明，
  仅供参考，不限制你能使用的服务商，也不适用于中转站。
- 限流：对同一服务商的所有调用共用一个上限，服务器上的所有项目、所有作业（包括 Web 对话）都算在内。默认最多同时
  8 个调用；没有空位的调用会排队等待（等待时间计入它的超时）。如果服务商返回 HTTP 429（请求过多），可以调低并发，
  或者加一个每分钟上限：

  ```sh
  orange config set --app providers.deepseek.max_concurrent 4
  orange config set --app providers.deepseek.requests_per_minute 60
  ```

  下一次调用就按新值执行，不需要重启。本地模型服务器通常设成 `max_concurrent 1` 或 `2` 比较合适。

#### 第三方中转站

在网页里添加最方便：打开“设置 → 模型服务商”，点“添加中转站”，填写名称、API 地址、密钥和价格倍率，可以添加任意多个。
在“模型与价格”里可以查看模型列表、填写价格和测试模型。下面是对应的命令。

每个中转站用不同的服务商 ID，分别输入各自的 API 密钥。把下方示例地址换成中转站提供的 API 基础地址。
新 ID 只填地址时默认使用 OpenAI 兼容接口，第二条命令演示如何再接入一家使用 Anthropic 兼容接口的中转站。

```sh
orange provider add relay-a --base-url https://a.example/v1 --price-multiplier 0.14 --key-stdin
orange provider add relay-b --kind anthropic-compatible --base-url https://b.example --key-stdin
orange provider test relay-a
orange provider models relay-a --refresh
orange provider models relay-b --refresh
orange provider test relay-a --model gpt-5.5
```

连接测试成功后会保存模型列表。如果提示地址缺少 `/v1`，运行
`orange provider edit relay-a --base-url https://a.example/v1` 再测试。去掉 `--refresh` 可查看已保存的列表。
带 `--model` 的测试会实际调用一次模型，检查能否返回结构化结果。这次请求不计入项目预算，中转站可能收费。
如果中转站不返回 token 用量，测试结果会提示。Orange 会按文字长度估算费用，但算不到模型隐藏的思考过程，实际账单可能更高。

请对照中转站账单核实价格。假如官方标价每 1 美元，中转站实收 1 元人民币，按 1 美元兑 7.2 元人民币算，倍率约为 0.14。
也可以单独给某个模型定价。例如，输入、输出和缓存输入每百万 token 分别收 2 元、8 元和 0.5 元，运行
`orange provider price relay-a foo-1 --input 2 --output 8 --cache-read 0.5 --currency CNY`。单独定价后不再乘倍率。
`--cache-read`（以及网页表单里可选的**缓存输入价格**）与输入/输出使用相同单位和币种，且不能高于输入价格；
如果不填缓存输入价格，缓存输入 token 会按完整输入价格计费。不带价格参数运行 `orange provider price relay-a foo-1`
可查看已保存的价格及币种。只修改 `--input` 和 `--output` 时会保留已保存的缓存价格；更换币种时需同时用新币种填写 `--cache-read`。免费模型填 0；
用 `orange provider price relay-a foo-1 --clear` 清除该模型的全部自定义价格（含缓存价格）。

模型 ID 按各站列表原样填写。如果两家分别提供下列模型，可以把它们放进同一个评审团。
移除中转站时，`orange provider remove relay-b` 会列出受影响的角色，等你确认。

```sh
orange model panel judge relay-a:gpt-5.5 relay-b:claude-opus-5-5 relay-a:kimi-k3
```

**隐私与模型身份。** 中转站能看到你发给它的全部内容，也可能改用其他模型回答。即使测试通过，Orange 也无法核实实际回答的是哪个模型。

### 4.2 为角色指定模型

```sh
orange model list --provider deepseek     # 可用的模型 id（来自 models.dev 目录快照）
orange model set --app orchestrator        dashscope:deepseek-v4.1-flash
orange model set --app direction_clarifier dashscope:deepseek-v4.1-flash
orange model set --app explorer            deepseek:deepseek-flash
orange model set --app literature_scout    dashscope:qwen-plus
orange model set --app novelty_critic      moonshot:kimi-k3
orange model set --app venue_assessor      dashscope:qwen-max
```

同一个模型在不同服务商那里的 id 可能不同：DeepSeek V4.1 Flash 在百炼是 `deepseek-v4.1-flash`，在 DeepSeek 官方接口是
`deepseek-flash`。请以 `orange model list --provider <服务商>` 列出的 id 为准。

| 角色 | 做什么 | 建议 |
|---|---|---|
| `orchestrator` | Web 对话页的主智能体 | 强推理模型 |
| `direction_clarifier` | 澄清清单、领域扫描综述 | 强推理模型 |
| `explorer` | 生成想法卡（三个视角并行） | 中档、便宜的模型 |
| `literature_scout` | 文献相关的辅助工作，例如为你添加的研究点拟定检索关键词（见第 8 节） | 长上下文、便宜的模型 |
| `novelty_critic` | 对照检索结果判断新颖性 | 最好和 explorer 不是同一家族 |
| `judge` | 评审团打分、推理验证 | **至少 3 个模型、至少 2 个家族**（见下） |
| `review_panel` | 自查的审稿团，默认关闭（15.3） | **至少 2 个模型、至少 2 个家族** |
| `area_chair` | 归并审稿团的意见（15.3） | 推理强的模型 |
| `venue_assessor` | 对照目标期刊画像评估 | 强推理模型 |
| `outliner` | 拟定论文大纲和论断清单（15.2） | 强推理模型 |
| `section_writer` | 逐节撰写论文（15.2） | 写作能力强的模型 |
| `latex_fixer` | 修正章节文件里的编译错误（15.2） | 编程模型 |

路由分三级：任务级 > 项目级（`orange model set` 不加 `--app`，写进 `orange.toml`）> 全局（`--app`，写进
`~/.orange/config.toml`）。

每个角色可以有一组按顺序排列的**备用模型**，主模型不可用时依次尝试：

```sh
orange model fallbacks explorer dashscope:deepseek-v4.1-flash moonshot:kimi-k3   # 项目级
orange model fallbacks explorer --app dashscope:deepseek-v4.1-flash              # 全局默认
orange model fallbacks explorer --clear                                     # 清除
```

网页端“设置 → 模型路由”里，每个角色的“备用模型”列有**编辑备用模型**按钮：添加、排序、移除模型，然后**保存**
（或**清除**）。与主模型相同的备用模型会被跳过。在项目级清除后，改用全局默认的备用模型。评审团和审稿团
都没有备用模型（成员就是它们本身；成员没有应答就算这次调用失败）。

任务级只对一个作业生效。所有启动作业的命令都可以加 `--model 角色=服务商:模型`（简写 `-m`，可重复）：
`orange explore start`、`orange point verify`、`orange direction scan`、`orange paper write` 和
`orange paper review`。judge 评审团的多个模型用英文逗号分隔：

```sh
orange explore start --hours 4 -m explorer=moonshot:kimi-k3 \
  -m judge=dashscope:deepseek-v4.1-flash,moonshot:kimi-k3,dashscope:qwen-max
orange paper review 1 -m reviewer=moonshot:kimi-k3
```

`explorer.gap` 这样的子角色和路由一样，没有单独指定时用基础角色的设置。以下情况作业在启动前就会被拒绝（不会产生
费用）：角色不存在；评审团少于 3 个模型或只有一个家族；审稿人和撰稿人是同一模型家族；项目只允许本地模型却指定了
远程模型。备用模型保持原有配置。在 Web 看板中启动探索、写作或论文自检时，可展开“本次任务使用的模型”，每行写一个
`角色 = 服务商:模型`。费用账本记下每次调用实际使用的模型（`orange budget --by model`）。

如果 `orange point verify` 执行时已有探索正在运行，研究点由那次探索按它自己的模型验证，`--model` 不生效，命令会提示这一点。

提供方 id `local` 专门留给 Orange 自己的本地模型（`local:qwen3-embedding-0.6b`、`local:qwen3-reranker-0.6b`，见 1.2 和
4.5）。如果你以前把自己的提供方（例如 Ollama 服务）添加成了 `local`，`orange doctor` 会提醒你；请换一个 id 重新添加，
并把路由改到新的 id。

### 4.3 评审团

评审团用来给想法卡打分和做推理验证，规则是至少 3 个成员、至少 2 个模型家族，避免同一家厂商的模型给自己的
输出打分：

```sh
orange model panel judge dashscope:deepseek-v4.1-flash moonshot:kimi-k3 dashscope:qwen-max
orange model panel --app dashscope:deepseek-v4.1-flash moonshot:kimi-k3 dashscope:qwen-max   # NAME 默认为 judge
orange model panel judge --clear                          # 清除这个作用范围的评审团
orange model routing
```

评审团是一组模型，不是单个模型：`orange model set judge …` 会被拒绝。网页端“设置 → 模型路由”里，评审团一行
有**评审团编辑器**：添加模型（重复的会被忽略）、移除模型，并实时显示校验结果（“N 个模型，来自 F 个家族 —
至少需要来自 2 个家族的 3 个模型”）；**保存评审团**保存这组模型，**清除**移除它（项目级清除后改用全局默认的
评审团）。以前为评审团设置的单个模型会显示为“被忽略”，并提供**移除**按钮。也可以直接在配置文件里设置：

```sh
orange config set --app models.panels.judge '["dashscope:deepseek-v4.1-flash", "moonshot:kimi-k3", "dashscope:qwen-max"]'
```

`orange model routing` 列出每个角色实际使用的模型和设置来源；评审团一行会显示第一个成员，其余成员显示在
“备选”列。配置无效（成员太少、家族不够、模型 id 写错）时这里会报错；命令行和网页端还会在每个角色下方显示
路由提示（例如某个别名没有对应的确切快照）。

自查用的**审稿团**用同样的方式配置：至少 2 个模型、至少 2 个家族，另需一个领域主席（AC）模型（15.3）。
在你开启审稿团之前，这些设置不会被使用。

```sh
orange model panel review_panel moonshot:kimi-k3 dashscope:qwen-max
orange model set area_chair dashscope:deepseek-v4.1-flash
```

### 4.4 你自己的模型服务器（实验室或云上的机器）

你自己运行的模型服务器，比如实验室 GPU 服务器或自己租的云主机上的 vLLM、Ollama、LM Studio、SGLang，
和其他服务商一样添加，填上地址并加 `--self-hosted`：

```sh
orange provider add lab --kind local --base-url http://gpu-box:8000/v1 --self-hosted
# vLLM 启动时用了 --api-key？在提示时粘贴这个密钥（会存进钥匙串），或者之后再设置：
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
- 密钥不会通过明文 `http` 发往公网地址；走公网时请用 `https`（或者隧道）。

### 4.5 知识库检索：嵌入模型和重排模型

没有这两个模型时，知识库（第 13 节）按字词查找段落（关键词检索），什么都不会离开你的电脑。**嵌入模型**
让检索也能按意思查找；**重排模型**给最好的那些结果重新排序。两者都是可选的，用一个小的本地模型就够了：

```sh
ollama pull bge-m3                                     # 本机上的 Ollama
orange provider add ollama --preset ollama              # 只需一次（4.1）
orange model set --app embedder ollama:bge-m3
# 提供 /rerank 接口的重排服务（vLLM、Jina、Xinference、LocalAI），这里是 8001 端口上的第二个 vLLM
orange provider add rerank --kind local --base-url http://127.0.0.1:8001/v1
orange model set --app reranker rerank:BAAI/bge-reranker-v2-m3
orange kb status                                       # 查看两者是否在用
```

也可以用 Orange 自己的本地模型，不需要另外运行模型服务（可选组件，见 1.2）：

```sh
orange component install qwen3-embedding
orange component install qwen3-reranker
orange model set --app embedder local:qwen3-embedding-0.6b
orange model set --app reranker local:qwen3-reranker-0.6b
```

它们在本机离线运行。向量维度是已知的（1024），所以不需要询问；`orange config set kb.embedding_dimensions 256`
可以缩短向量（32 到 1024）。组件还没装好时，`orange kb status` 会说明这一点，检索只用关键词；装好后几秒钟内知识库就会开始使用它
（并像换了任何嵌入模型一样重建索引）。

- Orange 会向嵌入模型询问一次向量维度并记住结果。也可以自己设置：`orange config set kb.embedding_dimensions 1024`。
  能缩短向量的模型（比如 `text-embedding-3-*` 或 Qwen3-Embedding）可以用
  `orange config set kb.request_dimensions true` 让它直接输出这个维度。价格未知或预算用完导致无法探测时，
  `orange kb status` 会说明具体原因；`orange kb refresh` 会重试并显示相应错误。
- 换了嵌入模型后，索引会在后台重建；重建完成之前，检索只用关键词。
- 嵌入模型没有响应时（断网、额度用完、请求过多），新增和改动的文件照样建立索引，马上就能按字词检索到。每个成功的批次都会保留，
  之后只补仍缺少向量的段落，不需要重新读取文件：30 秒后第一次重试，之后每失败一次等待时间加倍，最长一小时（只是缺价格或预算时最长五分钟）。
  手动刷新失败不会取消自动重试。对话附件会在之后的检索中补齐向量，检索本身不等待补齐。
  `orange kb status` 会显示有多少文件在等待、下次什么时候重试；`orange kb refresh` 会立即重试。
- `embedder` 只能设为嵌入模型，`reranker` 只能设为重排模型，对话类角色两者都不能用：Orange 会拒绝模型目录里
  标为其他类型的模型（目录里没有的名字，比如你自己服务器上的模型，会被接受）。网页设置里每个角色只列出合适的模型；
  自己服务器上的模型（比如 `ollama:bge-m3`）请选**其他模型…**，再输入它的名字。
- 演示模式（`ORANGE_RUNTIME=demo`）下，知识库不使用这两个模型（包括 Orange 自己的本地模型），也不发送任何内容。
- **隐私：** 云端嵌入模型会收到每个知识文件和每次检索的文字；每次核验研究点或按期刊/会议评估研究点时，
  还会收到研究点的标题、问题、假设、方法和声称的增量（第 5 节的范围相似度）。云端重排模型会收到它排序的段落。设置了
  `privacy.local_models_only = true` 的项目不会使用云端模型（`orange kb status` 会说明），改用关键词检索。
  Anthropic 和 Gemini 没有重排接口。

## 5. 文献 API 与目标期刊

```sh
orange api list                          # 所有文献服务：是否开启、今天的请求数、状态
orange api add openalex --kind openalex --mailto you@example.com
orange api add crossref --kind crossref --mailto you@example.com
orange api test openalex                 # 发一个小请求（计入今天的请求数）
orange api disable europepmc             # 在这台电脑上关闭某个服务（enable：重新开启）
```

填写 `--mailto` 后，OpenAlex 和 Crossref 会把你的请求放进礼貌访问池，速度更稳定。你的邮箱只会发给
OpenAlex、Crossref 和 Unpaywall（它要求提供邮箱），不会发给其他服务。填一个邮箱就够了：Unpaywall 自己
没有填写邮箱时，会使用 Crossref 或 OpenAlex 条目的邮箱（设置页在它旁边显示“使用 …”）。

**Orange 会查询哪些服务。** 新建的项目按顺序检索 OpenAlex、Crossref、arXiv、dblp、OpenReview 和
Europe PMC（覆盖 PubMed）：见 `literature.sources`，或“设置 → 文献来源”。用旧版本创建的项目保留原来的
列表；要加入新的来源，运行
`orange config set literature.sources '["openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc"]'`。
除检索来源外，Orange 还会用到一些只接收标识符的辅助服务：doi.org（DOI 由哪个注册机构登记）、DataCite
（数据和软件的 DOI，例如 Zenodo 的）、OpenCitations（OpenAlex 关闭或额度用完时提供引用关系）和 Unpaywall
（智能体查询某篇论文时提供合法的开放获取 PDF 链接，只在填写了邮箱时使用）。`literature.external_search`
对它们全部适用：默认的 `keywords_only` 只会把关键词和标识符发出你的电脑；设为 `off` 时 Orange 只用缓存
回答。PubMed 编号（`pmid:…`）在 Europe PMC 上查询：如果项目的文献来源中没有 `europepmc`，Orange 会说明
无法核验这类编号（请把 `europepmc` 加入文献来源），而不会说找不到这篇文献。

**Semantic Scholar** 只有在你开启两次后才会使用，因为它的 API 条款只允许非商业用途：先在这台电脑上开启，
再把它加入项目的文献来源。

```sh
orange api add semantic_scholar --kind semantic_scholar --key-stdin    # 可选：有密钥时填写
orange api enable semantic_scholar
orange config set literature.sources '["openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc", "semantic_scholar"]'
```

没有密钥时，它和所有其他用户共用一个公共额度，经常返回“请求过多”。在“设置 → 文献及其他 API”中，密钥可选的服务
在未填密钥时显示“未填密钥（可选）”，保存密钥后显示“已保存 API 密钥”；如果 Semantic Scholar 已开启但不在本项目的
`literature.sources` 中，该行会提示本项目不会用到它。如果你用别的名字保存了条目（例如
`orange api add s2 --kind semantic_scholar --key-stdin`），`orange api enable semantic_scholar` 也会开启
它，提示信息会写出实际开启的条目名。

**限流与今天的用量。** Orange 按请求类型控制发送间隔，并缓存结果（按服务不同保留 7 天或 30 天）。
如果服务要求等待超过一分钟，Orange 会直接将这类请求报告为被限流，不再发送。同一类请求连续收到 HTTP 429
时，Orange 会暂停发送这类请求 2 分钟，之后每次暂停的时间翻倍，最长 15 分钟。例如，OpenAlex 的关键词
搜索暂停时，仍可按 ID 查询文献。如果暂停前已发出的同类请求成功返回，暂停会提前结束。

`orange api list` 和“设置 → 文献及其他 API”会为每个服务显示：是否开启、今天的请求数
（OpenAlex：已用和剩余的额度）以及状态（设置页还会显示 Orange 的请求间隔，以及服务报告的当前时间窗口内
剩余的请求数，该窗口结束后不再显示）：**正常**、**今天未使用**、**等待 N 秒**（服务要求 Orange 放慢速度）、
**被限流**、**今日额度已用完**（OpenAlex 额度，北京时间 8:00 即 UTC 0:00 重置）、**密钥被拒绝**、
**被拒绝访问**（封禁或人机验证）、**无响应**（请求失败后 Orange 等待重试期间也显示这个状态）、**已关闭**。计数按天保存在 `~/.orange/cache/literature_usage.json`。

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

**两步式期刊/会议评估。** 验证时，Orange 用 `venue_assessor` 模型对你的目标做一次快速评估。你用
`orange point add --venue` 给出的期刊/会议也会评估（最先评估），结论和其他目标一起显示，但是否保留研究点只由你配置的目标决定
（即上面的保存规则；没有配置目标时，好的研究点照旧保留）。更细致的**精评估**由整个评审团扮演该期刊/会议的模拟审稿人。
你选定一个点后它会自动开始，针对你确认的主目标，前提是 Orange 有这个期刊/会议本身的画像（`venue/…`；像
`tier/ccf-b-ai-ml-conf` 这样的等级类画像在验证时已经评估过，不会自动精评估；评分使用旧版评分标准的研究点需要先重新评分）。
可用 `orange config set venues.assess_on_select false` 关闭。你也可以随时针对任意期刊/会议或等级类画像手动发起：

```sh
orange point assess P0007 --venue jcp                # 一个点，一个期刊/会议
orange point assess 7,8 --venue neurips --venue iclr --budget 2
orange point assess P0007                            # 依次用：主目标、添加时给的期刊/会议、项目配置的目标
```

它会先列出计划并询问（`--yes` 跳过询问）；每个期刊/会议的费用是一次范围检查，加上每位评审各一次模拟审稿，
计入该点的预算。结论显示在 `orange point show`、`venue-fit.md` 和网页的期刊/会议矩阵里；点的其他内容不会改变。

**范围相似度。** 配置了嵌入模型（4.5）时，范围检查还会把研究点和该期刊/会议近三年发表的最多 50 篇论文
（来自 OpenAlex）做比较：1 表示“和该刊自己的论文彼此之间一样接近”，0 表示无关。判断记录会写明比较了多少篇、
哪几年、用的哪个嵌入模型。为此，研究点的文本（标题、问题、假设、方法、声称的增量）和这些论文的摘要会发给你的
嵌入模型，所以云端嵌入模型会收到你尚未发表的想法（设置了 `privacy.local_models_only = true` 的项目不会使用云端
模型）。没有嵌入模型时不做比较，也不发送任何内容。

**具体期刊/会议的画像。** `orange venue show venue/jcp` 会在画像有这些数据时列出该刊近三年的主题及占比，
以及五篇代表性论文（来自 OpenAlex）。维护者用 `orange-venue-builder` 起草和刷新画像（见 `docs/dev/VENUES.md` 第 7 节）；
它找到的每个值都带来源，合入前必须有人核对。自建画像见 5.2。

### 5.1 评价依据与分级名单

你所在单位通常按一两个体系评价论文（CCF、JCR、中科院分区、SJR、本校名单等）。把它们设为项目的
**评价依据**：这些体系的等级排在前面，并提供给模拟审稿人；等级只在同一体系内比较。

```sh
orange config set venues.systems '["ccf", "jcr"]'     # 或：设置 → 目标期刊/会议 → 评价依据
```

Orange 自带等级档案，但不附带有许可限制的名单。请把你有权使用的名单（JCR、中科院分区、SJR、Scopus
导出文件，或本校名单）以 CSV **导入**：

```sh
orange venue import jcr2025.csv --system jcr --edition "JCR 2025"
orange venue import school-list.csv                   # 列：name、issn、system、tier、edition
orange venue import scimagojr2024.csv --system sjr --edition "SJR 2024"   # 直接导入 scimagojr.com 的导出文件
orange venue import cssci.csv --system cssci --edition 2025 --tier core   # 没有等级列的名单
orange venue data                                     # 本机上的名单
orange venue data remove jcr-jcr-2025
orange venue rank 0021-9991                           # 按 ISSN、名称或简称查询（离线）
```

可识别的列：`name`、`issn`、`eissn`、`abbr`、`system`、`tier`、`edition`、`source`（也能识别中文
表头、JCR 导出格式和 SCImago 导出格式：等级取 `SJR Best Quartile`，绝不会把总排名 `Rank` 当作分区）；
UTF-8 或 GBK 编码。文件没有版本列时需要 `--edition`。收录类名单（SCI、Scopus、EI、北大核心）不需要
等级列；没有等级列的 CSSCI 或 CSCD 名单，请用 `--tier core`（来源）或 `--tier extended`（扩展）
说明所有行的等级。JCR 的版本常按数据年份命名（2026 年 6 月发布的版本含 2025 年数据），Orange 会提醒
你按单位的习惯填写版本。名单保存在 `~/.orange/venues/imports`；有许可限制的名单仅供你本人使用，Orange
不会上传或分享。网页端在 **设置 → 分级名单** 中提供同样的功能（上传时可填等级、删除）。如果删除了
评价依据中某个自定义体系的最后一份名单，设置页会保留它的勾选并标注“无名单”，直到你取消勾选。

**公开名单**只在你要求时下载，每条命令都会列出要访问的主机，不发送任何项目信息。

```sh
orange venue download ccf      # CCF 官方目录（www.ccf.org.cn），ISSN 来自 api.openalex.org，另访问 ccfddl.com
orange venue download ccf --file ~/Downloads/ccf.pdf  # 从你在 CCF 网站保存的 PDF 读取官方目录（只在本机读取）
orange venue download doaj     # DOAJ 期刊名单（doaj.org 及其文件存储 doaj-live-journal-csv.s3.amazonaws.com，约 25 MB；CC BY-SA 4.0）
orange init my-project --download-ccf                 # 在初始化时执行同样的 CCF 下载
orange venue facts "Journal of Computational Physics" # OpenAlex 信息（CC0）：出版社、开放获取、APC、h 指数
```

下载只访问它列出的主机：重定向到其他主机会被拒绝。只有在启用 OpenAlex 时（设置 → API，以及项目的
文献来源），CCF 下载才会访问 OpenAlex；你的联系邮箱只发送给 OpenAlex 的礼貌访问池，不会发给其他主机。

CCF 下载会读取官方 PDF（校验其 SHA-256 是否与测试过的版本一致），并报告与公开数据匹配的条目数、
等级不一致的条目，以及官方目录未确认的条目。CCF 发布新版目录时，名单会按新版本保存（如 `8th-2027`）
并附提示。`literature.external_search` 为 `off` 的项目和演示模式会拒绝下载；此时 `venue facts` 只读
缓存。来自这些来源的数据会注明所需的全部出处（CCF 名单：官方目录与 ccf-deadlines MIT；DOAJ
CC BY-SA 4.0；OpenAlex CC0）。

CCF 网站经常拒绝自动下载。这时 Orange 会明确说明**没有使用**官方目录，改为保存公开数据（可能与
官方等级不一致）。要使用官方目录：1. 在浏览器中打开 CCF 页面
（https://www.ccf.org.cn/Academic_Evaluation/By_category/），保存目录的 PDF；2. 运行
`orange venue download ccf --file PDF 文件`，或在**设置 → 分级名单**中点击**使用我下载的 PDF**。
PDF 只在本机读取，不会访问 www.ccf.org.cn；用文件方式读取名单本身不需要联网（此时不会从 OpenAlex
补充新的 ISSN）。不是 CCF 目录的文件会被拒绝；已保存的官方目录不会被失败的下载覆盖。
官方目录还会替换你为同一版 CCF 目录导入的 CSV 中的对应条目；官方目录中没有的条目会保留，并标记为
“未经官方确认”。再次读取同一份 PDF 时，即使没有联网，已保存的 ISSN 也会保留。

**期刊/会议和结论上的标记。** 档案数据有到期日（录用率、评审标准、AI 使用政策等）。
`orange venue list`/`show`、`orange point show` 和网页端会标出，`orange doctor` 会统计数据可能过时的档案数：

- `⚠` 数据可能已过时（列出过期字段）；
- `≈` 低置信度估计：该目标没有可用于校准的公开评审数据（非计算机类和中文期刊），结论只是估计；

内置档案在加载时会校验 SHA-256（`content/kb-venues/SHA256SUMS.json`）：被修改的文件不会被使用，
`orange doctor` 会指出它（请重新安装 Orange；你自己的档案应放在 `~/.orange/venues/`）。

每个期刊/会议结论都保留一份**判断记录**：范围检查、每位模拟审稿人的结论及其优点、不足和缺失项、
等级被限制的原因、加权综合分（是分数，不是概率）、审稿人看到的等级和评价依据。判断记录见
`venue-fit.md`、`orange point show --json` 和网页端的“期刊适配”表。

### 5.2 自建期刊会议画像

你可以自己描述一本期刊、一个会议（`venue/…`），或一个档次（如学校的 A 类目录，`tier/…`），并在内置画像可用的
任何地方使用它：作为目标、用于研究点、论文或写作包。网页端点“管理画像”（在目标设置里，以及期刊会议选择框下面或旁边），或用命令行：

```sh
orange venue profile new --name "Journal of Things"   # 打开编辑器；可用 --from、--openalex 作为起点
orange venue profile edit venue/journal-of-things
orange venue profile check                            # 检查全部自建画像和损坏文件
orange venue profile copy venue/neurips venue/my-neurips   # --from-layer builtin 可复制被替换的原画像
orange venue profile export venue/journal-of-things -o mine.yaml
orange venue profile import mine.yaml
orange venue profile delete venue/journal-of-things
```

**起点。** 空白表单、任一画像的副本，或按名称 / ISSN 查询 OpenAlex。只有你主动发起时才查询：名称或 ISSN、
之后是所选期刊会议的公开 ID 会发送到 api.openalex.org。演示模式、`external_search = off` 或关闭 OpenAlex 时
不可用。全程不调用模型。

**来源。** 每条规则或数字都可以注明一个网页，或标记为“本人陈述”，并记录核对日期和（可选的）过期日期。允许不写
来源，但会显示为**无来源**，并把针对该画像的所有结论置信度降为低。手写 YAML 里某个等级的来源，只有是带日期的
网址时才算数。不填过期日期时，来源在核对日期之后 6 个月（AI 政策）、12 个月（会议）或 24 个月（期刊）过期。即使来源齐全，置信度最高也只是中，不会是高：
门槛是你自己的估计，未经校准。

**页数上限。** 在表单的“格式”部分还可以说明上限包括哪些部分（仅正文、正文和参考文献、全部页面），以及末尾哪些章节不计入（上限包括参考文献或全部页面时不能填写）。如果期刊或会议的
网页没有说明，请保留“未说明”：Orange 不会去猜（见 15.1 节）。在“评审标准”部分可以说明审稿人能否看到作者姓名；选“不能（双盲）”时，投向它的论文，
PDF 里不印署名（见 15.1 节）。写了这些字段的画像，旧版 Orange 无法读取。

**文件位置。** “仅本项目”保存在 `<项目>/.orange/venues/`（随 `orange export` 和 git 一起走）；“所有项目”保存在
`~/.orange/venues/`（不会随项目走）。可以手动编辑 YAML（不能使用 `&name` / `*name` 这类锚点，也不能重复同一个键；旧版本能载入、但用了这些写法的
文件现在会列为损坏）；读不出的文件会连同出错字段列出，不影响其他画像载入。
在文件修好之前，如果有另一个同一 ID 的画像（例如内置画像），使用的是它。修复损坏的替换画像时会再次询问是否替换
（`orange venue profile edit <文件名> --replace`）。用网页表单保存会删除 YAML 注释。

保存或删除本项目的画像、修改投稿目标，都会在“版本历史”里生成一个版本（16.3）。修改“所有项目”层的画像不会：这些文件不在项目里。
在画像的网页上点“设为目标”，即可把它加入本项目的投稿目标。

**替换内置画像**需要明确确认（`--replace`）。之后使用你的版本；原画像仍可查看，删除你的版本后恢复使用。
替换同一处（同一项目，或“所有项目”）里你自己的画像则不同：文件会被覆盖，原内容丢失；如需保留请先导出。

**分享。** 导出得到一个 YAML 文件。导入时会去掉对方的“本人陈述”：请核对这些字段并自行注明来源。不是网址的等级“来源”同样会被去掉。

**修改与删除。** 画像修改后，用旧版本作出的结论会标记为过时，直到重新评估该目标。删除正在使用的画像时，会先列出
相关目标、研究点和论文；以往结论仍可查看，并保留画像名称。按文件名删除时，会列出文件中每个画像的使用情况；
读不出的文件则无法检查。未打开的项目不会被检查。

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
  `direction/clarifications.md`，后续所有智能体都会读到。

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
| `--prevent-sleep` | 探索期间不让电脑休眠 | 关 |
| `--no-my-reasons` | 这次不把你写的理由告诉探索者（见下文） | 关 |
| `--follow` | 启动后实时观看 | 关 |

每一轮包括：读取上下文（方向、已有研究点、不再提出的想法（见第 8 节）、经验教训）→ 三个探索者并行生成想法卡（文献空白、方法迁移、
新数据 / 基准）→ 去掉与已有研究点、不再提出的想法或彼此重复的卡 → 每张卡做文献检索和新颖性粗筛 → 评审团按 N/S/F/V/C 打分 → 用 UCB 选出 top-k →
验证 → 期刊评估 → 记录经验。时间、预算、轮数用完，或者连续 3 轮没有新点时停止，并生成报告。

**探索者会知道你对已有研究点的看法。** 你评价（第 8.5 节）或归档（第 8 节）研究点时写的理由，以及你写出的已有工作，会作为提示
告诉三个探索者：避开会招来同样反对的想法，多找和你称赞过的点有共同之处的想法。它们不改任何分数，评审也看不到。
这样做能不能带来更好的想法，还没有验证过。理由影响的是去找哪些**新**想法，不会拦下已经在看板上的研究点。

- **看原文。** 启动探索的窗口会写明涉及几个研究点，点**查看原文**可以看到要告诉探索者的原话，一字不差。
  在那里可以修改你评价或归档时写的话、选择**不传这一条**，或者勾选**这次不传**。
  改了理由，要先保存或取消，才能点**开始**。
  在终端里，`orange explore start` 会先说明；原文和逐条的选择用：

  ```sh
  orange point judgement                   # 会告诉探索者的原文，以及不传的内容
  orange point judgement --withhold P0009  # 不传这一条；--pass-on P0009 重新传
  ```

  设为不传的话会一直不传，直到你重新允许，之后对这个研究点做什么都一样。如果你又写了新的话，只传新写的；
  如果新写的内容里还带着设为不传的部分（例如理由没变，只是多写了一篇已有工作），就整条都不传。
  研究点的页面、`orange point rate` 和 `orange point archive` 会告诉你是哪一种情况。

- **传多少。** 只传最近 12 个月里最新的 15 条，每个研究点只传你最近写的那句；多个研究点写了同样的理由，合并成一条；每条理由最多传 300 个字符。
- **不传什么。** 没写理由的评价、复核分数的理由、退回阶段的理由、对单个研究点提问的回答都不传。与具体研究点无关的要求，请写在研究方向里。
- **探索进行中。** 如果这次探索会传理由，你在途中新写的理由从下一轮开始也会传。途中关闭开关，从下一轮开始就不再传。
- **导入的项目。** 导入前的评价和理由可能是别人的。在你说明是谁写的之前，Orange 不会使用它们：在启动窗口里选**是我写的**或
  **是别人写的**，或者运行 `orange point judgement --mine` / `--not-mine`。以后可以改。导入后你自己写的理由算你的，
  即使和原来那句一字不差（`orange point archive P0009 --reason "……"`）。想先看看写了什么：归档理由在研究点的页面上；
  评价要先选**是我写的**，才会显示在**我的评价**里，看完可以马上改成**是别人写的**。直接复制过来的文件夹没有导入记录，
  Orange 分不出是谁写的，会当成你的。

探索报告会列出告诉过探索者哪些研究点。要在整个项目里关闭，见第 12 节的 `explore.use_my_reasons`。

验证深度：

- `quick` 扩展文献检索、复核新颖性，再由 2 个模型家族独立查找缺陷。期刊评估按目标优先级逐个进行，任一目标满足保存规则就停止。
- `standard` 做同样的检查，还可以自动修订一次（见第 8 节）。Orange 不运行实验，所以会记录原因 `mve_fallback_reasoning`。
  要做实验验证，请自己跑实验、导入结果（第 14.2 节），再把结果记录为证据（第 8.3 节）。
- `deep` 最多由 3 个模型家族做推理检查，**每个**目标都做期刊评估，并加入额外的评审模型。

**怎样看推理检查结果？** 复核者各自列出缺陷和反例。只有必须改变主张本身才能修正的缺陷才算致命。
复核者需要给出证明（反例、推导，或从所列文献中逐字引用的一句话），再由另一个模型家族核对。如果两个模型家族各自发现同一篇文献已经做过这项工作，
且引文都能核实，就不必再单独核对。每轮验证中，`quick` 和 `standard` 最多增加 2 次核对调用，
`deep` 最多增加 3 次。修订后重新验证，另算一轮。

其他门槛都通过时，致命缺陷核对成立则为“已否决”。没有成立的致命缺陷，但还有无法判定的，则为“不确定”。
其余情况进入期刊评估。“推理未发现致命缺陷；待修正 3 项”表示还有 3 项没处理。
**这只是推理层面的检查，不能说明假设成立。** 复核者独立工作，可能用不同说法描述同一个问题，因而同一个问题可能计两次。
待修正项的数量不影响排名。如果另一个模型家族不同意某条致命缺陷，或认为它可以修正，待修正清单会写明，并保留双方的理由。
列表里，这样的点显示为“推理检查完成”。

无论选择哪种深度，只要已记录的实验证据有效、E ≥ 3 且严谨性清单各项均通过（见 8.3），
Orange 就不会调用模型做推理验证。其他检查也通过后，结果为“已验证（实验）”。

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
`orange explore orphaned --abandon 作业ID` 可以放弃其中一个；网页的工作空间页面也会显示它们。每个项目各自给作业编号：
在某个项目里运行时，作业 ID 指的是该项目的作业；要指明另一个项目，请用 `--workspace`（文件夹、名称或 ID）。

**作业是谁启动的，完成得怎么样？** 每个作业都会记录它的启动方式——由你、由对话助手、由自动验证、由选定研究点后的精细评估、
在你回答某个问题之后，或者通过 API——以及这类作业的一小组验收标准（例如探索：写出了报告、每个等待输入的研究点都有待回答的问题、
没有超出预算；卡片草稿：每张卡片都已补全、在等你回答或已被确认；期刊会议评估：每个可评估研究点的每个目标都得到了结论）。
作业完成、失败或被取消时，Orange 都会逐条对照工作空间检查这些标准，并把结果保存为作业的“验收检查”：满足、未满足或不适用（被取消的
作业没有必须完成的义务）。未满足的标准不会改变作业状态，只是提示你该去看哪里。`orange explore status` 和网页的作业页面
都会显示这两项。失败的作业无法通过验收检查。旧作业可能显示“未记录验收回执”。
即使没有安装 TeX，写作作业仍然能完成，验收检查会通过，并将“已尝试编译”标记为不适用并附上原因。
`GET …/jobs?via=chat` 只列出由对话助手启动的作业。

**同时运行几个作业。** 这台电脑上（所有项目合计）最多同时运行 `jobs.max_running` 个作业（全局设置，默认 4）。
新作业等待空位时处于 pending 状态。恢复作业或回答问题后，作业可能同时显示“运行中”和“排队中”。
你可以立即暂停或取消排队中的作业。等待你回答的作业不占名额。用
`orange config set --app jobs.max_running 2` 修改，无需重启即可生效。

## 8. 管理研究点

```sh
orange point list                          # 默认隐藏已归档
orange point list --status verified,selected --sort score
orange point list --origin user --all      # 只看你添加的，包含已归档
orange point show P0007
```

状态：草稿（draft，你添加的，Orange 起草卡片后等你确认，见 8.2 节）、候选（candidate，智能体生成、已粗筛）、
未验证（unverified，你添加并已确认的）、排队中（queued）、验证中、已验证、
不确定（inconclusive）、未达任何目标（below_bar）、已否决（rejected）、已选中（selected）、
进行中（in_progress，会显示所处的工作阶段，见 8.1 节）、已完成（completed）、已归档。
列表最后一列的标记：★ 已置顶 · ? 需要你的输入 · ‖ 已暂停 · ! 失败 · ~ 需要重新检查 · ± 评审意见分歧。

```sh
orange point add "一句话想法" --hypothesis "可证伪的假设" --dataset MIRACL --paper arXiv:2401.01234
orange point verify P0007 P0008            # 可以一次验证多个
orange point verify P0007 --depth deep     # 深度验证（多一个模型家族复核，并评估所有目标）
orange point verify P0007 --revise         # 根据已有缺陷直接修订智能体研究点并重新验证
orange point pin P0007                     # 置顶：验证时优先
orange point select P0007 --venue tier/ccf-b-ai-ml-conf --yes   # 选定要做的点，同时确认方向和主目标
orange point assess P0007 --venue jcp     # 由整个评审团做精评估（见第 5 节）
orange point archive P0009 --reason "和组里的另一个项目重复"
orange point archive P0009 --never-again   # 归档，并且以后不再提出这个想法
orange point rate                          # 在看到 Orange 的看法之前，先评价新研究点（第 8.5 节）
orange point restore P0009
```

- 你添加的点先是**草稿**（见 8.2 节），草稿不会被验证。你确认之后：`points.verify_mode = "auto"`（默认）时立即
  进入验证队列，`manual` 时等你执行 `point verify`。
  验证时假设或方法仍为空，Orange 会先补全卡片；缺少关键信息时，只会就这个点提问，不会阻塞其他点。
  回答后，如果没有探索在运行，Orange 会自动为这个点开始一次验证。
- **Orange 怎样查找已有工作。** 它只把简短的关键词查询发给 OpenAlex、Crossref 和 arXiv，不会发送你写的句子：
  先从标题、问题、方法和声称的增量里挑关键词，组成几条各含 4 个词的查询；再加一条查询，只要论文含有其中最重要的
  10 个关键词中的任意一个就会返回。然后沿着 OpenAlex 的引用关系查看排名靠前的论文引用了谁、又被谁引用
  （只发送论文的公开编号）。最后在你的电脑上给所有结果重新排序。如果卡片主要用中文、日文或韩文写成，且有英文查询，
  Orange 会用这些英文查询来检索和排序，`full` 模式下的语义检索也一样。没有摘要的论文没法这样比较：
  如果标题里包含某条查询的全部关键词，它保留原来的位置，否则排在有摘要的论文后面，新颖性检查可能会漏掉它。
  智能体生成的点还会用探索者自己写的查询。你添加的点会先请 `literature_scout` 模型按领域里的常用说法给出 2–4 条关键词查询（一次便宜的模型调用；
  模型能看到卡片，和 Orange 用到的其他模型一样，文献服务只收到这些关键词）。这些查询会记作该点的检索查询
  （见 `evidence.md` 的来源部分），下次验证直接复用。不需要时可以用
  `orange config set literature.query_expansion false` 关闭；没有给 `literature_scout` 指定模型时会自动跳过。
- 复核时，评审模型也能看到 Orange 查证过的卡片引用，包括标题、数据集和风险中引用的论文。如果检索到了论文，
  但评审模型没有指出有效的最接近工作，Orange 会清除先前为智能体研究点推荐的论文。检索没有结果时，列表保持原样。
  你编辑过的列表会保留，即使你清空了它。
- **重新验证。** 已有结论（已验证、低于标准、已否决）的点因方向或卡片内容变化而标为“~ 需要重新检查”后，
  可用 `orange point verify P0007` 重新验证。卡片上标有“按旧规则检查”的这些点，即使没改动也可以重新验证。
  旧规则要求每个复核者都回答“通过”。原结论和“已验证（推理）”等旧标注会保留，Orange 不会自动重查。
  如果你改动了已通过推理检查的点的问题、假设、方法、声称的贡献、数据集或验证计划，它会标为“卡片已改动，尚未重新检查”，
  因为上次检查针对的不是新内容。什么时候改的都一样，比如在排队期间改动也算。这样的点仍可选中，
  但写作包会用 ⚠ 标出它，选中之后也一样。如果改回检查过的内容，原来的结果重新有效，标记也会消失。
  Orange 修订时也可能改写验证计划，这部分请在网页上改，`orange point edit` 和 `point.md` 不包括它。
  只改标题、动机或风险不影响检查结果。`orange point show` 会列出“~”的原因。
- **自动修订。** 在 `standard` 或 `deep` 深度下（当 `points.revise_after_review = true`，默认开启），
  如果智能体提出的研究点通过了硬性门槛（新颖性未被否定、N ≥ 2、F ≥ 2、无伦理阻断）且没有有效的实验证据记录，
  推理检查发现致命缺陷或无法判定时才会触发自动修订。只有待修正项时不会触发。
  如果只是核对调用失败而无法判定，也不会触发，请重新验证这个点。
  Orange 会根据隐去模型家族名称的评审意见自动修订一次卡片（`explorer.revise_card`），
  再从头验证修订后的卡片（用新查询重新检索文献、评审团重新打分、推理复核重新评审且不告知这是一次修订）。你添加的
  研究点，以及你改过文字的卡片，都不会被自动改写。每次修订的旧字段、评审意见与回应都记在 `critique.md`、`orange point show` 和网页研究点页面的
  “修订记录”折叠区里。
- **手动请求修订。** 运行 `orange point verify P0007 --revise`，或在网页研究点页面点击**按意见修订**。
  适用于符合条件的智能体研究点，包括“已否决”“不确定”或“未达任何目标”且有未通过的复核记录或待修正项的点，
  以及**已验证但仍有待修正项的点**。修订时跳过已勾选的条目。修订和重新验证都要计费，第一轮验证不用重复付费。
  **新结论会取代现有结论，也可能更低。**
  手动请求修订时，Orange 会以你此前编辑过的卡片为起点。如果你在复核或修订期间编辑卡片，Orange 会跳过改写并记录原因。
  如果手动请求的修订失败或探索者放弃修订，原结论和理由都会保留。它们针对的仍是检查过的内容，
  所以你在此之前改过的卡片仍会带着“尚未重新检查”的标记。
  如果在卡片改写之后、重新检查之前取消作业，新文字会保留，并标为“卡片已改动，尚未重新检查”；重新验证之前不能选中这个点。
  恢复验证作业时，作业会跳过自己已经验证完的研究点，
  包括结论为“不确定”的点。
- 智能体生成的点如果没通过门槛、没达到任何目标，或者连续几轮没有被选中，Orange 会自己把它归档，并附上原因。
  新卡片如果原样重复它，会被去掉；探索时也会告诉模型不要再提出最近的 40 个这样的想法。但稍微改写后仍可能出现。
  在它的页面上点**不再提出**（终端里用 `--never-again`），稍微改写的版本也会被去掉。
- **归档：为什么，以后还要不要提出？** 在网页上点**归档**时，Orange 会请你写一句理由（可以不填），下面有两个按钮。
  如果你评价过这个点“不值得”并写了理由（第 8.5 节），那句话会预先填好。
  勾选多个研究点一起归档时，对话框也一样。
  - **归档**：只是收起来。以后的探索可能再次提出这个想法。
  - **归档，不再提出**（`--never-again`）：以后也不让这个想法再出现。之后的探索会告诉模型你不想要它
    （提示词里列出最近的 100 个这样的想法；你自己归档的“已否决”和“未达任何目标”的点也算在内）；
    新卡片如果只是稍微换了说法，Orange 会把它去掉，中文也一样，归档多久都有效。
    **完全换一种说法的同一想法认不出来，仍可能出现；** 换一种语言也认不出来，例如中文想法用英文写出来。
    反过来，如果一个新想法和归档的想法大部分用词相同，也可能被误删。
    目前只用专门编写的例子检查过，还没有在真实项目的卡片上试过。

  “已否决”和“未达任何目标”的点本来就不会再被提出，所以它们的对话框里只有**归档**。

  改主意时不用先恢复。已归档研究点的页面会显示理由，旁边有**修改**；如果还没有设为不再提出，还有**不再提出**按钮。
  `orange point show P0009` 也会显示理由和是否不再提出。
  在终端里再运行一次同样的命令即可：`orange point archive P0009 --reason "……"` 替换理由，`--reason ""` 删除你写的理由，
  `--never-again` 加上“不再提出”。评价这个点时写的理由（第 8.5 节）仍然保留，也仍会传给探索者；
  要修改它，在同一页面的**我的评价**里改，或者用 `orange point rate P0009`。
  只有 `orange point restore P0009` 能取消“不再提出”，同时也会清除理由。

  这句理由保存在项目里，显示在研究点页面和探索报告中。下一次探索会把它当作提示告诉探索者，启动前可以看到原文，
  也可以不传（第 7 节）。你在对话里谈到这个点时，对话模型也可以读到它，设为不传时也一样（第 12.1 节）。

**直接编辑 `point.md`。** `points/P0007-<slug>/`（标题含中文等非拉丁字符时目录名只有编号，如 `points/P0013/`）下的 `point.md`、`evidence.md`、`critique.md`、`venue-fit.md`
是由事件日志生成的视图。在 `point.md` 里只修改 `orange:begin` 和 `orange:end` 标记之间的内容（标题、问题、
假设、动机、方法），然后运行：

```sh
orange point sync P0007
```

Orange 会导入改动的字段；如果这期间该点在别处被改过，会提示冲突。

只改几个字段时不必打开文件，用 `orange point edit` 即可（它会带上你看到的版本号；如果这期间该点被改过，
不会写入任何内容，并提示你重新查看）：

```sh
orange point edit P0007 --hypothesis "更明确的假设" --dataset MIRACL --dataset Mr.TyDi --risk "测试集较小"
```

网页上，研究点页面的“编辑卡片”做同样的事（标题、问题、假设、动机、方法、声称的增量、数据集、算力、最小可行实验 / 推理验证计划、
成功阈值、止损条件、风险）。如果表单打开期间研究点被改过，表单会显示新版本、保留你的修改，
并列出双方都改过的字段；点“用我的修改覆盖新版本”即可应用，点“放弃我的修改”则保留新版本。“同步 point.md”会导入你对 `point.md` 的修改。

### 8.1 选定之后：工作阶段、完成和彻底删除

```sh
orange point start P0007                       # 已选中 → 进行中，阶段为“规划”
orange point start P0007 --stage experimenting # 也可以从别的阶段开始
orange point stage P0007 writing               # 向前推进，可以跳过阶段
orange point stage P0007 experimenting --reason "基线变了"   # 退回之前的阶段需要写原因
orange point complete P0007                    # 会先确认；脚本里加 --yes
orange point pause P0012 --reason "截稿以后再说"
orange point resume P0012
orange point purge P0009                       # 只能删除已归档的点；会先确认
```

工作阶段依次是规划、实验、分析、写作、审查。看板上进行中的卡片会显示当前阶段，研究点详情页也有同样的按钮
（和命令行一样，**标记完成**会先确认：已完成的点可以归档，但不能再回到工作阶段）。
“规划”阶段适合写实验计划书（8.4）；点**开始工作**之后，网页会提供入口。
`purge` 会彻底删除一个已归档的点：它的文件夹、实验计划书和列表里的那一行都会消失，实验和运行会保留，事件日志仍保留它的历史。这一步无法撤销，
所以总会先问你（`--yes` 跳过确认）。删除之后，Orange 不再使用你的评价和你写的理由，也可能再次提出这个想法，即使你当初选了**归档，不再提出**。
不想再看到它，就让它留在归档里。

**待修正清单。** 用 `orange point show P0007` 查看当前条目编号。在网页卡片上勾选，也可以运行

```sh
orange point fix P0007 D3          # 勾选 D3
orange point fix P0007 D3 --undo   # 取消勾选 D3
```

只能勾选“待修正”下面的条目。勾选只会改变勾选状态和待修正数量，评分、研究点状态和结论都不变。
下一次推理检查会替换清单和勾选记录，条目也会重新编号，所以命令会显示所改条目的内容。
研究点排队等待验证或正在验证时，不能勾选。`evidence.md` 中的复选框只供查看。

**评分分歧。** 某个维度上评审模型的打分相差超过 1 分时，这个维度会标上“± 评审意见分歧”，在你裁定之前这个点不能被推荐（排名仍按评审的平均分）：

```sh
orange point review-score P0007 C --note "指标定义在附录里"                      # 保留平均分
orange point review-score P0007 S --value 4.5 --note "应用方向的需求很强"
```

你的说明会和分数一起显示（“已由你复核”），各评审模型自己的打分仍保留在 `critique.md` 里。
这个维度以后重新打分（重新评分或再次验证）时，新的评分会取代你的复核。

**旧评分标准下的分数。** 评分标准（rubric）更新后，按旧标准打的分不参与排名，也不会被沿用。`point show`、看板和
研究点详情页都会提示。重新评分：

```sh
orange point rescore             # 所有使用旧标准分数的点；先显示费用估算，再确认
orange point rescore P0002 P0005 --budget 3 --yes
```

费用估算取本项目以往评审调用费用的中位数（还没有记录时按模型目录价格估算一次典型调用）。重新评分只会重新检索文献、
重新做新颖性粗筛、重新请评审团打分，不做其他事，点的状态不变。有需要重新评分的点时，网页看板的列表上方会出现**重新评分**按钮。

**“~ 需要重新检查”。** 除了方向变化和编辑 `point.md`，下面几种情况也会把已有验证结果的点（包括已选中和进行中的点）标为需要重新检查（标记旁边会写原因）：

- 目标期刊变了（`venues.targets`，包括直接改 `orange.toml`）：原因是“目标期刊变了”。同一组目标只调整优先级不算；
- `venues.save_threshold`、`venues.systems`、`budget.per_point_verify` 或任何 `mve.*` 设置变了：原因是“项目设置变了”；
- 探索发现了与这个点撞车的新发表工作。每次探索开始时，Orange 会从已验证、已选中和进行中的点里，挑出最近
  `explore.literature_watch_days`（默认 30）天没查过的点，最多 `explore.literature_watch_points`（默认 3）个，
  重新查一遍新文献。发现撞车时，这个点会被标记（原因是“出现了撞车的新文献”），探索的发现记录里会写出是哪篇论文；把前一项设为 0 可以关闭这个检查。

手动修改 `orange.toml` 后，服务器会在下一次请求时自动读入（文件写坏了会被忽略，继续使用上一次有效的设置，原因写在服务器日志里）。
`orange config reload` 会立即读入，并列出改动的设置和被标为需要重新检查的点。

### 8.2 卡片草稿：添加想法、论文和 PDF，导入笔记

`orange point add` 和看板上的“+ 添加研究点”会创建一份卡片草稿。你给出想法（一句话就够），还可以给出
假设、方法、数据集、目标期刊/会议、相关论文和 PDF：

```sh
orange point add "面向长蛋白质序列的稀疏注意力" \
  --paper 10.48550/arXiv.2005.14165 --paper "Attention Is All You Need" \
  --paper ~/papers/our-preprint.pdf --dataset CASP15 --venue tier/ccf-a-ai-ml-conf
```

`--paper` 可以是 DOI、arXiv 编号、PubMed 编号（`PMID: …`）、OpenAlex / DBLP 键、论文标题或 PDF 文件路径（可重复；命令行最多 5 个 PDF、
每个不超过 50 MiB，浏览器上传每个不超过 10 MiB）。不存在的 `--venue` 会被拒绝；`orange venue list` 可查看画像编号。

核验这个点时两者都会用上：Orange 找到并核实的论文排在新颖性评审和评委对比的已有工作最前面；你给的目标期刊/会议
最先评估，然后才是项目的目标（即使它不在项目目标里也会评估）。它的结论和其他目标一起显示，但是否保留研究点只由项目的目标决定
（见第 5 节“两步式期刊/会议评估”）。

随后一个后台**起草**任务会：

1. **解析论文。** 标识符通过项目的文献来源（第 5 节：OpenAlex、Crossref、arXiv、dblp、OpenReview、Europe PMC 等）
   查找并核实；标题用其中的关键词检索。离开你电脑的只有标识符和标题关键词。每条结果都会标明状态：已找到并核实、
   已撤稿、未找到、无法核实、不是有效的标识符，或查询失败（稍后重试）。“无法核实”不等于“未找到”：可能是 Orange
   读不到其元数据的登记机构的 DOI、文献来源里没有 `europepmc` 时的 PubMed 编号，或者 OpenReview 编号（OpenReview
   编号只能连同标题一起核实：请改为给出论文标题）。添加缺少的文献来源后，“重新草拟”或下一次核验会再次查找这类编号。
2. **在本机读取 PDF。** 读者看不到的文字（白色或极小的字、页面外的文字等）会被剔除，PDF 因此无法向模型夹带指令；
   发现这类文字时卡片上会注明。PDF 前两页上的 DOI / arXiv 编号（找不到时用标题）会被查找，使这份 PDF 能作为已有工作。
   PDF 本身保存在项目的 `references/pdf/` 中：这个文件夹不进 git，也不会出现在导出包或写作包里。
3. **起草卡片。** 一次 `explorer` 模型调用，根据你的想法、论文的标题和摘要以及 PDF 的文字，补全你留空的字段
   （你没给标题时的标题、问题、动机、假设、方法、声称的增量、数据集、验证计划）。你自己写的内容不会被覆盖。想法缺少关键信息
   （例如用什么数据）时，问题会进入收件箱；你回答后，草稿会重新起草。

命令行会等待草稿完成（Ctrl-C 只是停止等待，任务继续运行），展示卡片、论文和问题，并问**确认这份草稿吗？**。
`--yes` 不问直接确认（有未回答的问题时不会确认），`--no-wait` 立即返回，`--no-draft` 按以前的方式添加（未验证，不起草）。
网页上，研究点页面会显示草稿、解析出的论文和“确认草稿”按钮。

```sh
orange point confirm P0011                 # 草稿 → 未验证（verify_mode = "auto" 时立即排队）
orange point confirm P11,P12,P13           # 一次确认多个；不能确认的会列出来
orange point list --status draft
```

确认会取消草稿未回答的问题。也可以先编辑卡片（`orange point edit` 或“编辑卡片”），确认时用你写的内容。
起草失败（模型调用失败或研究点预算用完）时草稿会注明原因；研究点页面的“重新起草”会启动新的起草任务。

**从笔记或 PDF 导入想法。** `orange point import` 读取你的笔记（Markdown 或纯文本，不超过 2 MiB）或一份 PDF
（例如开题报告），把其中每个研究想法添加为卡片草稿；看板上已有的想法（包括已归档的）以及彼此重复的想法会被跳过并列出：

```sh
orange point import ideas.md --venue tier/ccf-b-ai-ml-conf --max 10
pbpaste | orange point import -           # 从标准输入读取笔记
orange point import proposal.pdf --no-wait
```

网页上：看板的“导入想法”（选择文件或粘贴文字）。笔记和卡片其他内容一样由 `explorer` 模型读取（只发给你配置的模型）；
PDF 先在本机读取并剔除隐藏文字。导入的每个想法随后都会按上面的方式起草。
导入任务的页面会列出加入的草稿、因重复而跳过的想法（以及它与哪个研究点重复），并在来源被截断时提示：只读取前 60,000 个字符，
因此长文档后面的部分（例如论文的未来工作）请单独导入。

### 8.3 记录实验证据

Orange 不运行实验。你在别处跑完实验、用 `orange run import --point` 导入之后（见 14.2），可以把这些运行记录为某个研究点的实验证据：

```sh
orange point evidence P0007                      # 查看已记录的证据和这个点的运行
orange point evidence P0007 --metric acc --better higher \
    --method R0001,R0002,R0003 --baseline R0004,R0005,R0006 \
    --ablation R0007 --rigor all=yes --dry-run   # 只预览；去掉 --dry-run 后确认并记录
```

网页上在研究点详情页点“记录实验证据”，先预览、再记录。数值一律取自证据账本，不能手工填写。如果运行之前写好了
实验计划书（8.4），就不用自己挑选运行：`orange exp check P0007` 的最后会给出填好的这条命令，网页的对话框里可以直接选择
计划中的对比。

证据强度 E 由固定规则计算（不调用模型）：

| E | 需要什么 |
|---|---|
| 0 | 双方各至少 3 个随机种子，方法稳定地差于基线（假设被推翻） |
| 1 | 没有可用的运行，或看不出优势 |
| 2 | 方向对，但种子不足 3 个，或优势没有超出种子间的波动 |
| 3 | 双方各至少 3 个不同的随机种子，优势稳定 |
| 4 | 3 的条件，再加至少一个消融或鲁棒性运行 |
| 5 | 4 的条件，再加统计显著（p < 0.05；种子相同时至少 6 对；种子不同时例如双方各 4 个，或 3 个对 5 个） |

注意：

- 运行必须属于这个研究点、没有作废，并且成功结束：请在 `run.json` 里写 `exit_code`（或 `status`），否则状态未知，这次运行不计入。
- 如果 `metrics.json` 中有对应的最终值，Orange 就采用该值，同一次运行的每个随机种子只计一次。
- 如果 `run.json` 只写了一个种子，日志里的数值却属于别的种子，Orange 不会去猜，这次运行不计入。请给每个数值写明种子后重新导入。
- R 严谨性清单是**你的声明**，Orange 无法核实。研究点有定稿的实验计划书时，有两项例外：“预先注册了指标”和“事后没有更换指标”
  由 Orange 在能判断时根据日期回答（8.4），每一项都会写明是谁回答的。任何一项未通过或未回答，这个点就不算“实验验证”。
- 有些等级要求 E ≥ 4（例如 CCF-A），E = 3 时对它们的结论是“未达标”。
- 记录后 Orange 会在后台重新做期刊/会议评估（`venues.assess_on_select = false` 时不做）。
- 之后如果作废（`orange run mark … void`）了某个用到的运行，证据随即失效，需要重新记录。
- 修改假设或方法后，证据也会失效，因为那些运行检验的是原来的说法。如果它们仍然适用，重新记录一次即可。
- 每个值都保留自己的数据划分。某次运行的值来自别的划分，或没有写明划分时，运行列表里会写明。
- 证据变化后，之前的期刊/会议结论会标上“早于当前证据”；重新评估之前，它们不能支持“推荐”。
- 每个研究点只保留一条证据。重新记录会替换它（事件日志保留历史）：网页的对话框和命令行的预览都会先写明现有的是哪一条，
  包括指标、对比对象和证据强度。预览还会说明是否达到了“实验验证”的要求。只读工作区里只能预览。
- 双方的均值相差约一百倍，一边不大于 1、另一边不大于 100 时，Orange 会提示：看起来一边是小数，另一边是百分数。这只是提示，
  不改动数值，也不阻止记录。请在结果文件里给每个数值写上单位；单位不同的数值不能放在一起比较，Orange 会拒绝。

### 8.4 实验计划书

Orange 不运行实验，也不为实验生成脚本。它能做的是保存计划：在第一次运行之前，写下用什么指标、和什么比较、每项做几次、
怎样算成功。实验由你或你委托的人来做。之后，Orange 会把你导入的结果和计划放在一起对照。

每个研究点有一份计划书。网页上它是单独的一页：打开研究点，在**验证计划**一栏点**写计划书**。命令行：

```sh
orange exp plan P0007      # 正在生效的计划，或者草稿以及还需要填写的内容
orange exp edit P0007      # 在编辑器里编辑草稿；--file plan.yaml 则从文件读取
orange exp lock P0007      # 先显示计划书全文，确认后定稿
orange exp export P0007    # 存成 Markdown：P0007-plan-v1.md
```

**填写。** Orange 会填入研究点卡片里已有的内容。这些内容也会成为计划的一部分，请逐项看过。

| 内容 | 定稿时 | 写什么 |
|---|---|---|
| 假设 | 必填 | 这次实验要检验什么 |
| 指标 | 至少一个 | 名称，以及越高越好还是越低越好；备注里写单位、数据划分、怎么测 |
| 基线 | 至少一个 | 你的方法和什么比较 |
| 数据集或算例 | 至少一个 | |
| 随机种子数 | 必填 | 每个方法在每个数据集上的种子数（不改就是 3），或者勾选**没有随机性** |
| 怎样算成功、什么时候停止 | 必填 | 用你自己的话写；Orange 只把它放在结果旁边，不拿来计算 |
| 消融实验、具体做法、预算、结果不能说明什么 | 可不填 | |

同样的内容也可以写成文件，用 `--file` 读取（会替换整份草稿）：

```yaml
hypothesis: 稀疏注意力用一半的显存就能保持稠密 Transformer 的准确率。
metrics:
- {name: peak memory, better: lower, note: GB}
- {name: accuracy, better: higher, note: '%，测试集'}
baselines:
- {name: Dense transformer, note: 官方代码}
datasets:
- {name: CIFAR-100}
seeds: 3            # 没有随机性时写 none
ablations:
- {name: 去掉门控}
success: 准确率最多低 0.5 个百分点，显存减半。
stop: 用满 40 GPU 小时。
```

- 证据强度（8.3）需要一个你的方法应当**更好**的指标。如果你的主张是“A 不变差，B 更好”，两个都写进计划，并用 B 记录证据。
- 没有随机性时，每个方法在每个数据集上完成一次运行就算做完了计划。不过没有 3 个种子时，证据强度不超过 2，
  这样的研究点不能算“实验验证”。
- 在网页上写时，草稿会自动保存。如果中途登录失效，或者 Orange 重新启动过，请不要关闭标签页：运行 `orange web` 重新登录，
  再回到原来的标签页点**我已重新登录，继续**，写的内容还在。重新启动后网址一般不变；只有原来的端口被别的程序占用时才会变，
  这时原来的标签页保存不了，请把文字复制到新打开的页面。

**定稿。** 点**定稿…**后会再显示一次计划书全文，确认后记录日期和校验值（SHA-256）。以后仍然可以修改（**修改计划**）：修改会成为
第 2 版，需要写明原因，第 1 版仍可查看。对每次运行，以它开始时生效的那一版为准，所以请在第一次运行之前定稿。

如果研究点已经有运行，默认不计入计划；要计入，请在定稿时选择，或者用 `orange exp lock P0007 --count-earlier-runs`。
对计入的这些运行，“预先注册了指标”会被判为“未通过”，因为它们早于计划。

定稿的计划是实验文件夹里的 `contract.yaml`，每一版另存为 `contract-v1.yaml`、`contract-v2.yaml` 等。它们是副本，
会进入版本历史（16.3）；Orange 不读取你在这些文件里做的修改。

**交给别人。** **打印或存为 PDF**和**保存为 Markdown**得到一份可以交给没有 Orange 的人的计划书：每个方法在每个数据集上占一行，带种子的
勾选框；还写明结果怎么交，并留出空行，手写过程中的改动。每一行都有训练脚本里要写的调用，例如
`write_run_json(..., plan="Dense transformer", dataset="CIFAR-100")`，这个函数见 14.2。`run.json` 里有这两个标签，Orange 就知道
一次运行对应哪一行；没有的话，它会问你。一次运行用了几个数据集时，把它们写在一起：`dataset="CIFAR-100; SVHN"`，各数据集的指标
用不同的名称；导入以后，再说明哪个值是哪个数据集的。计划书里还有 `run.json` 和 `metrics.json` 各一个例子，不用这个函数、没有这份指南的人
照着写就行。

**对照结果。**

```sh
orange run import results/* --point P0007     # 一次导入多个文件夹
orange exp check P0007                        # 哪些已有、还差几个、哪里和计划不同，以及数值
orange exp assign R0004 R0005 --as "Dense transformer" --data CIFAR-100
orange exp assign R0009 --not-in-plan --why "学习率写错了"
orange exp metric P0007 accuracy --is acc     # 计划的指标在结果文件里叫 acc
orange exp verdict P0007 reached --note "显存减半，准确率低 0.3 个百分点"   # 或者 not-reached、unclear
```

计划书页面上：

- **目前的结果**写明计划的结果已有几个、每一项还差几个。还没有的不算“与计划不同”。如果已经记录了证据，
  它的上方会有一行：对比了什么、证据强度、按计划的哪一版记录（现在已有更新的版本时）、是否仍然有效，以及研究点页面的链接。
  如果记录之后你对其中用到的运行另有说明，例如把它设为不计入计划，这一行和研究点页面会写明是哪次运行，并请你重新记录证据。
  记录本身保持你记录时的样子，研究点文件夹里的文件也是。
  有一种情况不会这样提醒：只有值的名称（例如 `cifar100/acc`）能说明运行用的是哪个数据集，而你之后又说这个指标是另一个值，
  或者没有测量；这时 Orange 会询问这些运行用的是哪个数据集，也可能没有提示，请自己重新记录一次证据。
  `run.json` 里写明了每次运行的数据集时，不会出现这种情况。
- **与计划不同**列出真正的差别：用了计划外的数据集、运行早于计划、有运行开始之后才定稿的新版本、计划的指标没有数值。
  如果只是名称不同，点旁边的**说明哪个值是 …**。
- **需要你说明**问的是只有你知道的事：某次运行对应计划里的哪一项、用的是哪个数据集、结果里哪个值是计划的指标。Orange 不会去猜。
  它会写明这次运行来自哪个文件夹；如果运行自己写的标签不在计划里，也会写明那个标签。
  同一批文件里既有 `accuracy` 又有 `val_accuracy` 时，它会问你，而且每个数据集分别问。之后可以在**每次运行对应哪一项**和
  **结果里的哪个值是哪个指标**里修改。**R0010、R0012 也一样**这样的按钮，会把同一个实验里原来回答相同的运行一起填好。
- **数值**旁边是你自己写的成功标准。有没有达到，由你下结论，不由 Orange 判断。某个指标还没有数值时，那一列会保留，
  表格下面写明原因。

Orange 在这里不做任何猜测。它不知道的，不给数值、不列对比，也不回答“通过”：

- **有几个数据划分。** Orange 不会把 `test` 和 `val` 的结果放在一起，即使一边写 `accuracy`、另一边写 `Accuracy`。请说明计划的是哪个划分。
  只有你自己为这个指标写明了几个划分（例如一个脚本写 `val`，另一个写 `validation`），才会一起使用，证据里会写明哪次运行用的是哪个。
  在另一个划分上做的消融实验，不会提高证据强度。
- **没有写明数据集的运行**，而计划里有几个数据集：请说明每次运行用的是哪个。你说过 `acc` 是 CIFAR-100 上的准确率，并不能说明以后导入的
  运行用的是哪个：它们可能来自 SVHN，而且也有 `acc`，所以 Orange 会问。只有名称里带着数据集的值（例如 `cifar100/acc`）能说明它来自哪个数据集，
  而且只对这一个值有效。
- **几个数据集合在一起只有一个值。** 你说过 `mem_gb` 是 CIFAR-100 上的显存峰值之后，以后导入的运行如果同时用了 CIFAR-100 和 SVHN、
  又只有一个 `mem_gb`，它会直接算作 CIFAR-100 的，不再询问；所以这种合在一起的值，请在结果文件里换一个名称。
- **从计划里删掉的数据集。** 第 2 版只剩 CIFAR-100 时，SVHN 上的结果不会算到它头上。两个数据集都在计划里的那段时间开始的运行，
  如果没有写明用的是哪个数据集，会变成一个问题。
- **一次运行既用了计划内的数据集，又用了计划外的。** 请说明那个值是哪个数据集的；说明之前不算进来。
- **同一个指标的值单位不同**时，没有数值。请在结果文件里统一单位，然后重新导入。

**它在证据里回答什么。** 记录实验证据（8.3）时，计划书页面的**记录实验证据…**会在**对比**里列出计划中的对比；`orange exp check`
的最后也会给出可以直接运行的命令。在浏览器里，双方都有结果、但还没有值可以比较的对比，会写在列表下面。
有的运行把计划的指标叫 `accuracy`、有的叫 `acc` 时，按上面的办法说明一次，两种运行都会用到，
证据里会写明哪次运行用的是哪个名称。有了定稿的计划，严谨性清单里的“预先注册了指标”和“事后没有更换指标”由 Orange 回答：

| 回答 | 什么情况 | 如果实际情况不同 |
|---|---|---|
| 通过 | 用到的每次运行，都在写明该指标的一版定稿之后开始 | 请回答“未通过”：你自己回答的“未通过”始终算数 |
| 未通过：不是计划里的指标 | 这些运行导入之前定稿的各版，都没有写这个值 | 如果它就是计划的指标，只是名称不同：`orange exp metric P0007 accuracy --is acc`，或者在**结果里的哪个值是哪个指标**里说明 |
| 未通过：运行早于计划，或者依据 `run.json` 里的时间，当时生效的是另一版 | 计划比运行晚 | 请回答“通过”，并在备注里写明之前在哪里、什么时候定过指标，或者实际的时间 |
| 以你的回答为准 | Orange 无法判断，并会说明原因：没有开始时间、开始时间没有时区又和定稿时间相近、卡片的假设改过、还没有说明数据划分或数据集等 | 如果原因是名称、数据划分或数据集，请在计划书页面说明 |

命令行里，备注和回答一起写：
`--rigor preregistered_metric=yes --note "preregistered_metric=5 月 3 日和导师商定"`。

每个研究点只保留一条证据，以后记录的会替换它（8.3）。如果计划了几个指标，请用你的方法应当**更好**的那个：网页上在**指标**里选，`orange exp check` 为每个指标
各给出一条命令。无论用哪个，证据里都会列出其他计划的指标和数值，还会写明计划内没有用到的运行、你设为不计入计划的运行
（带日期和你写的原因）、运行开始之后才写进计划的基线和数据集，以及运行开始时还在计划里、后来删掉的。双方都有来自某个数据集的值，
这个数据集才算对比过。

**计划书无法知道的事。**

- 开始时间来自 `run.json`，是你自己的脚本写的。**Orange 能说明时间对得上，但不能证明先后顺序。** 能操作这台电脑的人，也能改
  系统时间、`run.json` 和日志。如果需要向别人证明，请在定稿时把校验值发给同事，或者自己把导出的计划书登记到公开的注册平台。
- 把本地时间写成带 `Z` 的时间，只要它早于导入时间，看起来就和正常的 UTC 时间一样，Orange 会照样采用。
- 某次运行不计入计划、`acc` 就是计划的准确率，这些都是你的说明。Orange 会连同日期一起显示。

**还要知道的几点。**

- `orange exp metric` 会替换你以前对这个指标的说明，并写明哪些不再有效。加上 `--data` 时，只替换这些数据集的说明。
  `orange exp check` 给出的命令会带上你以前的说明；有的保留不了时，会写明替换了哪些。
- 一条 `orange exp metric` 命令只能写一个数据划分。需要写几个时（例如两边用的划分不同），请在浏览器里用
  **结果里的哪个值是哪个指标**。
- 同一个文件里既有和计划完全同名的值，又有你真正要用的另一个值时，用后者记录证据会得到“未通过：不是计划里的指标”，
  直到你说明哪个值才是这个指标。
- 更新之前启动的 Orange 服务不认识实验计划书。如果命令或网页提示版本不一致，请运行 `orange server stop`，
  再运行原来的命令；网页则运行 `orange web`。

已归档的研究点，计划书可以查看；要修改，请先恢复研究点。彻底删除研究点时，计划书会一起删除，实验和运行会保留。
Orange 不会把计划书写进给模型的任何提示词。

### 8.5 自己评价新研究点

一个新研究点值不值得你花一周时间？先回答，再看 Orange 的评分，这样就不会受它影响。

- **在网页上：** 一次探索结束后，它的页面会在报告上方写明有几个新研究点可以先评价、再看 Orange 的看法，点**盲评研究点**即可开始。
  “研究点”页顶部的**我的评价**随时都能打开同一个页面。
  想盲评就先评价、再打开“研究点”页：那里会显示分数（见下文“怎样才算盲评”）。
- **在终端里：**

  ```sh
  orange point rate          # 最近一次探索的新研究点，一个接一个
  orange point rate P0007    # 按编号评价一个研究点，也可以用来改回答
  orange point rate P0007 --answer not-worth --why "只是多一张基准表" --known-work "Smith et al., 2024"
  orange point judgement     # 会告诉探索者的原文、你的评价，以及统计表
  ```

**盲评。** Orange 从最近一次结束的探索里最多拿出 5 个研究点，一次一个，顺序随机。没有带来新研究点的探索不算
（包括它自己把新点全部归档的情况），原来的一组会保留。
你看到的是同事也会看到的内容：卡片正文、最小实验、数据集和算力、最接近的已有工作。你回答“值得”“不值得”或“说不准”，
还可以写一句为什么，或者写出已经做过它的工作（Orange 不会核对这篇工作）。回答之后，Orange 才显示它的结论、分数、主要理由，
以及推理检查列出的最严重的缺陷（如果有）。在网页上按 Cmd+Enter 或 Ctrl+Enter 也能保存。
**跳过**（`s`）和**跳过剩下的**（`e`）之后，这些点不会再拿出来盲评。想以后继续，直接关掉页面（终端里用 `q`）：
在下一次探索带来新研究点之前，剩下的都会留着；之后换成新的一组。Orange 自己归档的点，以及你已经操作过的点，不会拿出来盲评。

**回答之后会怎样**

- 你写的理由，或者你写出的已有工作，会作为提示告诉下一次探索的探索者（第 7 节）。两样都没写时，回答会保存，但探索者不会知道原因。
- **不值得：** Orange 不会自动选它去验证，除非你把它置顶；你仍然可以手动验证。以后 Orange 因为它没被选中而归档它时，
  稍微换了说法的版本也不会再出现，和**不再提出**一样。盲评时，你可以按刚写的理由马上归档它。
- **值得：** Orange 不会因为连续几轮没选中就归档它。但验证后如果没有达到任何目标，仍可能归档，和别的点一样。
  在网页上还可以把它置顶，让 Orange 优先验证。
- 分数、结论和研究点的顺序都不变，评审看不到你的回答，对话模型也不会得到你的评价。

**评价你自己选的研究点。** 研究点的页面上有**我的评价**一栏，可以在那里评价，或者修改以前的回答。
那里能看到评分，所以这样的回答不算盲评。

**统计表**（在网页上位于卡片下方，也在 `orange point judgement` 里）把你的回答和 Orange 的结论放在一起：
Orange 推荐的那些点你怎么说，不推荐的那些点你又怎么说。“已验证过”和“只做过初筛”的点分开统计。
表里只有个数；盲评少于 30 条时，说明不了你们有多一致。你回答的是“值不值得花一周”，
Orange 判断的是它是否适合你的主目标，所以两者不同，不代表谁错了。每个点只算你第一次盲评的回答，以后改了也一样。
不计入的有：不是盲评的回答、对应的主目标和现在不同的回答、按旧评分标准给出的回答。还有两个局限：Orange 自己归档的点
从不拿出来盲评；而且只看一个目标。

**怎样才算盲评？** 在盲评时给出，说明自己没看过 Orange 的评分，并且之前没有对这个点做过别的操作。在终端里，Orange 开始时会问一次你有没有看过评分。
网页上有一个选项**我已经看过 Orange 对它的看法**；如果这台电脑上的浏览器显示过这个点的分数或结论（在看板或列表里、在它的页面上，
在你打开过的报告里，或者显示在你以前的回答旁边；回滚之后，同一个点可能再次拿出来盲评），就会预先勾选。
看板上显示的卡片都算，包括你没有滚动到的；如果你没有留意，可以取消勾选。
这份记录保存在这台电脑上 Orange 自己的文件夹里（`~/.orange/scores-seen/`），不在项目里；从这个版本第一次打开项目时开始记。
更早的点（升级之后，或者导入、复制来的项目）Orange 无从知道，所以网页会问**你看过 Orange 对它的看法吗？**，回答了才能保存。
你在终端或对话里看过什么不会记录，请自己勾选。不算盲评的回答照样使用，只是不计入统计表。

评价和别的改动一样保存在项目里：它会出现在版本历史中（第 16.3 节），拿到这个项目的人都能看到。
要改回答，在**我的评价**列表或研究点的页面上点**修改**，或者在终端里再评价一次；以前的回答会保留。只想改理由或已有工作时，给出同样的回答：在终端里按回车保留原文，输入 `-` 删除；在脚本里，没写的部分保持不变
（`--why ""` 可删除）。如果换了回答，以前的理由和已有工作就不再使用。在导入的项目里，以前的评价要等你说明是你写的才会使用（第 7 节）。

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

**桌面通知。** 执行 `orange config set --app notifications.os true`（或网页端“设置 → 应用默认设置”里的开关）后，
有问题创建时 Orange 会显示系统通知，未回答的问题每 12 小时再提醒一次。通知只显示问题编号和第一行内容，仅在本机
显示（macOS，或装有 `notify-send` 的 Linux），任何信息都不会离开这台电脑。每个工作空间每分钟最多一条创建通知；
其余的仍由收件箱和定时提醒告知。

**用假设代替提问。** 只有在补全你添加的研究点卡片（`explorer.complete_card`）时，Orange 才能针对措辞、顺序或易于撤销的默认参数记录假设并继续工作。
每条假设都需要可以核对的依据：它拿到的某篇论文、你以前的某次回答、某个项目设置，或者你写的笔记。依据无法核对、类别不允许假设
（假设本身、指标、数据集、目标期刊会议、预算、伦理），或者 `points.ask_policy` 为 `strict` 时，它会改为向你提问。
每条假设都会连同依据显示在研究点上（`orange point show`、网页的研究点页面）；收件箱顶部会统计数量。其他智能体会提出问题。在 `balanced` 模式下，代码规则允许部分问题保持待回答，工作仍可继续。未来其他步骤也可能支持有依据的假设。

## 10. 预算与费用

```sh
orange budget                       # 总花费，默认按角色分类
orange budget --by stage            # 也可以按 point / model / day
orange budget raise 20              # 给项目追加预算
orange budget raise 5 --job J0005   # 给某个暂停的作业追加
orange budget raise 2 --point P0012 # 给某个研究点追加
orange explore resume
```

项目里的模型调用会记账（`budget.currency` 默认人民币，美元价格按 `budget.usd_to_cny` 换算）。
已配置的远程模型或任一备用模型价格未知时，Orange 会在请求发出前拦截。可在“设置 → 模型服务商”中补填价格，
也可以用 `orange provider price`（见 4.1 节）。历史账单中的未知价格仍显示为“未知”。
远程嵌入和重排请求（包括向量维度探测）会按批次先检查预算再记账，角色分别为 `embedder` 和 `reranker`；
请求属于某个作业或研究点时也会记上对应归属。输入 token 采用服务商报告的数量；没有报告时，Orange 会估算并明确标记。
服务商返回未定价的模型名时，即使它报告费用为 0，也按请求模型的价格记账。本地模型和用户自己的服务器不计费用。
价格未知时，可选的语义检索和重排不使用向量或重排，仍按关键词结果继续。
预算用完时，普通对话和查询也按关键词结果继续；持久作业则会暂停，避免把降级结果永久记录下来。
后台索引仍会写入关键词检索内容，说明向量待补充的原因，之后无需重新解析文件即可补齐向量。
用户主动刷新索引时会看到价格或预算错误。预算用完时作业会暂停（原因：预算），追加后可以继续。网页端作业页面上，因预算暂停的作业
会显示**追加预算并继续**：选择给这个作业还是给项目追加预算，输入金额，Orange 会追加并继续作业（如果另一个范围的
预算仍用完，对话框会保持打开，让你继续追加那一个）。进行中的作业若有预算，则有**追加预算**按钮。
每个点的单次验证还有自己的上限 `budget.per_point_verify`（默认 10）。某个点用完时只暂停这个点（看板上显示 ‖，
详情页写明原因），作业继续处理其他点。研究点页面的**追加预算并继续**（或
`orange budget raise 金额 --point P0012`）会解除暂停，下一次验证会重新处理它
（`orange point verify P0012` 可以立刻开始一次）。直接修改 `budget.per_point_verify`（在 `orange.toml` 或网页设置里）
不会解除暂停：它是所有点的默认上限，而且评审打分时会参考它，所以已有验证结果的点会被标记为需要重新检查。

Web 对话（第 11 节）同样记账，阶段为 `chat`，角色为 `orchestrator`。每次回答前都会先检查预算；预算用完时，对话会
直接说明，而不会调用模型。账本为每次调用记下所用的带版本号的提示词（`prompt_ref`，例如 `orchestrator.chat@1#…`）、
影响回答的参数（输出语言、请求次数上限、备用模型、提供的工具），对话还会记下所属的会话。这样以后可以比较两次回答：
提示词版本和参数相同，只是模型不同。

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

文献请求按作业和研究点计数：发给服务的每一次请求都算，重试也算；如果期刊范围比较中的嵌入请求随后因预算暂停作业，
已经完成的文献查询仍然保留计数。Orange 自己缓存里取到的结果不花钱，单独计数。
作业以外的查询（对话页里的查询、`orange api test`）不算在报告里。这个版本之前跑过的探索没有文献计数（报告里会注明）。

## 11. Web 看板

```sh
orange web            # 打开浏览器（一次性登录链接）
orange web --no-open  # 只打印链接
```

Web 和 CLI 看到的是同一份数据，并通过 SSE 实时更新：工作空间列表页（打开或新建文件夹、处理中断的作业，以及对任意
项目点**从列表中移除**——包括文件夹已移动或删除的项目；移除只删列表记录，不会改动任何文件，重新打开文件夹即可加回，
见 16.6 节；如果在其他标签页还开着该项目的页面，标签页会显示提示并提供返回列表的链接）、概览、研究点看板、“盲评研究点”页（从研究点页的**我的评价**打开：
先评价新研究点再看 Orange 的看法，下面是你的评价、统计表和会告诉探索者的内容，见 8.5 节）、研究点详情（有**我的评价**一栏，见 8.5 节；可以导出写作包、开始写论文，
见第 15 节）、研究点的实验计划书（填写并定稿，之后和导入的结果对照，见 8.4 节）、论文（每篇论文的大纲、章节、编译、检查、推荐文献、AI 使用声明、自查记录和“可以投稿了吗”清单，见 15.5 节；
论文页上还有“导出复现包”按钮，见 14.5 节）、
文献库（核验后添加文献、手动确认、复查撤稿状态、获取并阅读开放获取全文，见 15.6 节）、
“数据与图表”页（数据集的来源、许可、版本、大小、SHA-256 以及文件是否有变化，
可以导入、登记、编辑、重新计算哈希、取消登记；`data/MANIFEST.sha256` 的状态以及记录了其他数据的运行，见 14.3 节；
`results/figures/` 中各图的来源状态、预览和绘制的数值，“根据账本画图”，以及为外部制作的图“记录来源…”；
`results/tables/` 中的表及其 LaTeX 源码和“根据账本生成表”，见 14.4 节；论文或选定运行的复现包及下载链接，见 14.5 节）、
“实验数据”页（导入的运行：列表与筛选（实验、研究点、标记、状态）、对比指标并叠加曲线、标记为“用于论文”/作废、导入结果、
实验列表和证据台账；每个运行有自己的页面，显示溯源、指标、曲线、台账条目和文件，见 14.2 节）、
收件箱、方向页、探索面板（启动、暂停、继续、取消、报告；因预算暂停的作业可“追加预算并继续”，进行中有预算的作业
可“追加预算”，见第 10 节）、批量验证（在看板列表里勾选多个点，选好验证深度后放进同一个作业；
有探索在运行时由它来验证；单个点的**验证**按钮旁的 ▾ 可以选择深度）、设置（模型路由——评审团和各角色的备用模型，
附路由提示、服务商与密钥、文献 API、预算、验证与提问、Skill、目标期刊、更新（第 12 节、16.5 节）；`embedder` 和 `reranker` 两个角色只列出嵌入模型和重排模型，用“其他模型…”可以填写你自己服务器上的
模型，见 4.5 节）、对话页（由 `orchestrator`
角色驱动，可以调用 Orange 的工具；有副作用的操作会先请你确认；它会读项目的 `ORANGE.md`，见第 13 节），
以及“版本历史”页（Orange 自动保存的版本，最新的在前，可以“回滚到此版本”，见 16.3 节）。

过去的对话会保留：对话页旁的**对话列表**（窄屏时是一个折叠按钮）可以重新打开某段对话——它的消息、待答问题和待批准操作
都会恢复——你也可以在那里重命名或删除它。每个工具调用都可以展开，查看它的参数和结果（密钥和令牌已做掩码处理）；当智能体
启动探索时，调用下方会有一张卡片，显示它的阶段、轮次、正在工作的智能体和花费，并附一个通往探索面板的链接。在终端里，
`orange chat list / show / rename / delete` 读取的是同一批会话（回答问题或批准操作要在网页聊天里完成）。

在对话页用**附加文件**可以把 Markdown、纯文本或 PDF 文件（每个不超过 10 MB）只交给这一次对话：它的智能体会连同知识库
一起检索这些文件；删除对话时（或一天没有使用后）它们会被删除。开始新对话会保留它们（你可以重新打开旧对话）；只有一个
从未发过消息的草稿会丢弃它的附件。

如果工作空间位于同步盘（iCloud、Dropbox、OneDrive、Google Drive、坚果云）、网络共享盘或外接硬盘上，每个页面顶部
都会显示一条提醒。提醒里的“把 Orange 的缓存放到本机”按钮和 `orange cache move` 的作用相同（见 16.2 节）。
点“隐藏”后，提醒在下次打开 Web 界面之前不再显示。

登录链接只能用一次，而且很快就会过期；之后浏览器靠 HttpOnly cookie 保持登录。需要新链接时再运行一次 `orange web`。

## 12. 设置

```sh
orange config show                          # 项目设置（orange.toml）
orange config show explore.max_rounds
orange config set explore.max_rounds 20
orange config set points.verify_mode manual
orange config show --app                    # 全局设置（~/.orange/config.toml，不含密钥）
orange config set --app locale.ui_locale zh-CN
```

值可以是数字、`true`/`false`、`null`（恢复默认）、JSON 列表或文本。常用项：

| 键 | 含义 |
|---|---|
| `locale.ui_locale` / `agent_language` / `paper_language` | 界面语言 / 智能体写作语言 / 论文语言 |
| `points.verify_mode` | `auto` 或 `manual` |
| `points.verify_depth` | `quick` / `standard` / `deep` |
| `points.ask_policy` | `balanced` 或 `strict` |
| `points.revise_after_review` | `true`（默认）/ `false`。在 `standard` 或 `deep` 深度下，符合条件的智能体研究点出现已确认或无法判定的致命缺陷时，自动修订一次并重新验证。仅有待修正项时不会自动修订。 |
| `explore.max_rounds`, `explore.top_k`, `explore.idle_rounds_stop`, `explore.max_hours` | 探索限制 |
| `explore.use_my_reasons` | `true`（默认）/ `false`：探索时是否把你评价和归档研究点的理由告诉探索者（第 7 节） |
| `budget.currency`, `budget.usd_to_cny`, `budget.project_limit`, `budget.explore_window` | 预算 |
| `budget.verify_cost_target` | 验证一个研究点的费用中位数目标，由 `orange budget report` 检查（10.1） |
| `venues.save_threshold` | `borderline` 或 `meets` |
| `venues.assess_on_select` | `true`（默认）/ `false`：选定研究点时，是否自动针对主目标开始精评估（第 5 节） |
| `venues.systems` | 评价依据：你所在单位采用的评价体系（JSON 列表，如 `["ccf", "jcr"]`，见 5.1） |
| `literature.external_search` | `off` / `keywords_only` / `full`：允许发给外部文献服务的内容。设为 `full` 时，新颖性检查还会把卡片的标题、问题和方法发给 OpenAlex 做语义检索 |
| `literature.sources` | 按顺序排列的检索来源（JSON 列表）：`openalex`、`crossref`、`arxiv`、`dblp`、`openreview`、`europepmc`（新项目默认全部六个）、`semantic_scholar`（仅限非商业用途，还需要 `orange api enable semantic_scholar`，见第 5 节） |
| `literature.doi_cross_check` | `true`（默认）/ `false`：只由聚合服务给出的 DOI，先到其注册机构确认，参考文献才算通过核验（15.1） |
| `literature.query_expansion` | `true`（默认）/ `false`：是否让 `literature_scout` 为你添加的研究点建议检索关键词 |
| `privacy.local_models_only` | `true` 时这个项目只允许本地模型：这台电脑，或者你标记为自己服务器的模型服务器（4.4） |
| `privacy.zdr_only` | `true` 时只允许本地模型和你标记为签有零数据保留协议的提供方（12.1） |
| `permissions.mode`, `permissions.approvals_reviewer` | 本项目中对话助手无需询问就能做什么（12.2） |
| `jobs.max_running`（全局） | 这台电脑上同时运行的作业数（默认 4，见第 7 节） |
| `telemetry.crash_reports`（全局） | `true` 时在本机记录崩溃报告，绝不发送（12.1） |
| `notifications.os`（全局） | `true` 时有问题等待回答时显示桌面通知，并在 12 小时提醒时再次显示；只显示编号和第一行，仅在本机（第 9 节） |
| `executors.default` | 本项目实验使用的计算服务器（`local` 或服务器 id，见第 14 节） |
| `models.panels.judge` | 评审团（JSON 列表） |
| `models.panels.review_panel` | 自查的审稿团（JSON 列表） |
| `kb.watch` | `true`（默认）/ `false`：知识文件改动后是否自动建索引（第 13 节） |
| `kb.embedding_dimensions`, `kb.request_dimensions` | 嵌入模型的向量维度，以及是否要求模型按这个维度输出（4.5） |

**文献检索始终使用英文关键词**，无论你把 `agent_language` / `ui_locale` 设成什么。检索语言是推导出来的，
不单独设置：国际文献数据库（OpenAlex、Crossref、arXiv 等）主要收录英文标题和摘要，所以即使 Orange 用中文
和你对话、写报告，检索式仍用英文。中文想法里夹带的英文术语会保留；纯中文的想法也会由文献侦察模型给出英文
关键词检索式（实在推导不出时，Orange 会用现有的词去检索，而不是什么都不搜）。这不改变发送的内容：默认
`keywords_only` 模式下，只有想法的关键词会离开你的电脑。

也可以直接编辑 `orange.toml`，它本身就是项目设置的权威来源。它的 JSON Schema 是 Orange 仓库里的
`schemas/config/orange-toml.schema.json`，支持 TOML schema 的编辑器可以据此校验。网页的设置页有**验证与提问**一栏，可以设置
`points.verify_mode`、`verify_depth`、`ask_policy`、`revise_after_review`（附如实的深度说明，并指向隐私模式）和
`explore.use_my_reasons`；这一栏下面的**会告诉探索者的内容**可以随时查看原文。下载镜像（`mirrors.*`）是全局设置，见
[1.1 国内网络：使用镜像](#11-国内网络使用镜像)。更新设置（`updates.*`：发布通道、自动检查、提醒）也是全局设置，见
16.5。网页的设置页在 **更新** 一栏里提供这些设置：已安装的版本、发布通道、“自动检查新版本”（默认关闭）、提醒、
上次检查的结果，以及 **立即检查** 按钮（演示模式下不可用）。已知有新版本时，它会给出版本说明的链接和要在终端里运行的
命令；网页本身从不安装任何东西。

### 12.1 隐私：你的数据去了哪里

Orange 不发送任何使用统计，也没有自己的服务器可以接收任何东西。所有可能连接本机以外的功能都会列出来，包括连接的主机、
发送的内容和发送时机：

```sh
orange privacy dataflow          # 本项目（各角色的模型、文献服务、全文下载、期刊会议数据、更新检查……）
orange privacy dataflow --all    # 也列出没有设置模型的角色
```

网页上在“设置 → 隐私”中显示同样的内容。默认情况下文献服务只会收到几个关键词（`literature.external_search = keywords_only`）。

**你评价和归档研究点时写的理由**，以及你写出的已有工作。探索时，它们会发给“探索者”角色的模型，每轮每个探索者一次（第 7 节）。文献服务收不到这些理由。但探索者读过理由后
提出的想法可能带有它的影响，而想法的关键词会拿去检索；提示词要求模型不要照抄你的话，Orange 无法保证它做到。选择“不传”或关闭开关后，
这些话仍留在项目文件、版本历史和 `orange export` 的导出里，删除研究点后也一样。
“不传”和开关只管探索：你在对话里谈到某个研究点时，对话模型仍可以读到它的归档理由。评价的理由和你写出的已有工作不会给对话模型。
回滚到旧版本（16.3）会恢复当时的设置和选择：之后做的“不传”和关闭都会撤销，下次探索前请再看一眼原文。
如果你在 `.orange/prompts` 里放了自己改写的探索者提示词，它要在 `variables` 里加上 `researcher_notes`，并在正文里加一行
`{{ researcher_notes }}`；否则 Orange 会跳过它，改用自带的提示词。`orange doctor` 会列出哪些你自己的提示词没有被采用，以及原因。

两个项目模式可以限制提示词的去向：

- `privacy.local_models_only = true`：只用这台电脑上的模型，或者你标记为自己服务器上的模型（4.4）；
- `privacy.zdr_only = true`：此外还允许你标记为签有零数据保留协议的云端提供方：`orange provider zdr deepseek`
  （用 `--off` 撤销；网页：提供方的“标记为零数据保留”按钮）。这是你对自己账户的声明，Orange 无法核实。
  提供方列表显示训练用途、厂商是否规定了数据保留期限，以及核对日期。点开来源链接即可查看厂商政策原文。

如果某个角色的模型全部被拒绝，它会报错停止，而不会改用别的模型；被拒绝的备用模型会被跳过。开启模式之前，
网页设置会列出哪些角色将没有可用模型。

崩溃报告默认关闭。开启后，数据流面板会标为“仅保存在本机”。执行 `orange config set --app telemetry.crash_reports true` 后，意外错误会在
`~/.orange/crash-reports/` 写一份小报告——只有错误类型、代码位置和版本，绝不包含提示词、研究点、论文、文献或路径。
报告不会发送：用 `orange privacy crash-reports list` / `show 编号` 查看，用 `orange privacy crash-reports clear` 删除
（网页：设置 → 隐私）；需要时你可以自己把某份报告附到问题反馈里。

### 12.2 对话助手能做什么：权限

对话助手通过工具工作：读取研究点、添加研究点、编辑卡片、排队验证或启动探索。后台作业从不使用这些设置（它们只用固定的工具，
有问题就在收件箱里问你）。可选的模式：

| 模式 | 对话助手…… |
|---|---|
| `default` | 可以添加研究点、排队验证；编辑卡片和启动会花钱的工作前先询问 |
| `accept_edits` | 还可以不经询问编辑卡片；启动会花钱的工作前仍会询问 |
| `read_only` | 只能读取；所有会做出更改的工具都会被拒绝 |
| `bypass` | 不再询问（预算上限和拒绝规则仍然有效） |

```sh
orange permissions show                       # 模式、规则，以及每个工具的决定
orange permissions mode accept_edits --app    # 所有项目的默认设置
orange permissions rule add start_exploration deny
orange permissions rule add update_point ask --resource "P00*"
orange permissions rule remove 1
orange permissions reviewer auto_review --app # 或：user
```

规则指定一个工具、一个工具组（`group:points`）或 `*`，还可以指定调用作用的对象（研究点编号或模式、`new`、`explore`）。
规则先于模式生效；多条规则匹配时，拒绝优先于询问，询问优先于允许。引用未知工具的规则会被拒绝；如果这样的规则仍然进入了
配置，在修正之前所有会做出更改的工具都会被拒绝。

默认情况下，共享项目的 `orange.toml` 也只能收紧应用权限。模式取更严格的一项，严格程度依次为 `read_only`、`default`、
`accept_edits`、`bypass`。项目的拒绝和询问规则始终有效，允许规则会被忽略。项目可以要求由你审批；只有应用已启用自动审批时，
项目才能选择自动审批。网页设置、`orange permissions show` 和修改项目权限的命令都会列出被忽略的设置。
若希望所有项目都可放宽权限，在“所有项目（默认）”中开启“允许项目放宽权限”，或执行
`orange config set --app permissions.project_may_relax true`。此时项目可以覆盖模式和审批方、添加允许规则，应用规则仍然有效。
添加研究点的权限决定使用资源 `new`，启动探索的权限决定使用 `explore`。

助手需要审批时，对话里会出现审批卡片。选择 `auto_review` 时先由 `approval_reviewer` 角色的模型决定；它无法决定时
（没有设置模型、预算用完、被隐私模式拒绝、出错），请求会交给你——没有审批就不会执行。网页上在“设置 → 助手权限”中有同样的设置。

助手要启动探索时，审批卡片也会写明会告诉探索者你对几个研究点的看法，可以查看原文，也可以勾选**这次不传**（第 7 节）。
没有给你看过卡片的探索（`bypass`、允许规则或自动审批）不会传你的理由。

### 12.3 协作方式：Orange 自己做多少

没有一个单独的“自主程度”开关；下面四项设置共同决定 Orange 多久停下来等你。常见的组合：

| 方式 | 设置 |
|---|---|
| **全自动**——Orange 自己探索、验证，只在不该由它决定的地方停下 | `points.verify_mode auto`、`points.ask_policy balanced`，权限模式 `accept_edits`（或 `bypass`）加 `permissions.approvals_reviewer auto_review` |
| **只在关口停**——由你决定验证哪些研究点，其余由 Orange 完成 | `points.verify_mode manual`（你运行 `orange point verify`）、`points.ask_policy balanced`，权限模式 `default` |
| **协同驾驶**——每个缺口、每次改动之前都问你 | `points.ask_policy strict`（不做假设，每个缺口都变成问题），权限模式 `default` 或 `read_only`，由你审批（`orange permissions reviewer user`） |

无论哪种方式，有些停顿始终保留：Orange 从不自行假设的类别（假设、指标、数据集、目标期刊会议、预算、伦理）中的问题会在收件箱里
等你回答；写作作业会请你确认提纲；引用关口始终有效；作业达到预算上限（`budget.*`，见第 10 节）时会暂停。后台作业从不等待审批卡片：
它们在收件箱里提问，只有问题涉及的研究点或研究方向会等待。

## 13. 知识库、项目简介与 Skill

```sh
orange kb add ./my-kbpack               # 一个含 kbpack.toml 的文件夹；--scope user 表示对所有项目生效
orange kb add notes.md papers/          # Markdown、纯文本和 PDF 文件及文件夹（--subdir、--overwrite）
orange kb list
orange kb status                        # 索引、嵌入模型和重排模型、最近一次建索引的情况
orange kb refresh                       # 立即为改动建索引（--rebuild：从头重建；--wait：等它完成）
orange skill add ./my-skill             # 一个含 SKILL.md 的文件夹
orange skill list                       # 按层级列出：内置、用户、项目（标记已变化的内置副本）
orange skill override novelty-check --scope user   # 复制一个内置 Skill 以便修改（--overwrite 跟进更新）
orange skill diff novelty-check         # 副本 → 当前内置（--upstream：自你复制以来内置发生的变化）
orange skill keep novelty-check         # 查看更新后保留你的副本
orange skill check                      # 升级后需要查看的内置副本
orange skill confirm my-runner          # 确认 Skill 的脚本（--revoke 撤销；--yes 跳过询问）
```

- 项目 `knowledge/` 文件夹里的文件（以及对所有项目生效的 `~/.orange/knowledge`）会**自动建立索引**：服务运行时，
  Orange 每隔几秒检查一次改动。要在某个项目里关闭，运行 `orange config set kb.watch false`，之后改了文件请运行
  `orange kb refresh`。升级知识库包：`orange kb add ./my-kbpack --replace`。建索引失败时（比如磁盘满了），Orange 30 秒后
  重试，之后每失败一次等待时间加倍（最长一小时）；文件夹有新的改动时会立即重试。`data/raw/` 里是数据而不是知识，
  不会被索引。
- 智能体有两种方式检索知识库：按字词和意思（按意思检索需要 4.5 节的嵌入模型），以及像 grep 那样**精确**查找一个短语、
  符号或数字。每一轮探索还会把与研究方向最相关的段落交给探索者。
- 你用 `orange ref fetch` 获取的**参考文献全文**（15.6）也会被检索，作为单独的一层（`orange kb status` 中的
  “参考文献”层）：智能体可以引用被引论文里实际写了什么。这一层不需要你手动添加文件；获取全文之后会自动更新索引。
- 建索引之前会**删除 PDF 里的隐藏文字**，和投稿前自查（15.3）一样：白色或极小的文字、页面外或被图片盖住的文字都没法
  偷偷给智能体下指令。`orange kb status` 会统计含有隐藏文字的文件（“隐藏文字”一列）。旧版本索引过的 PDF 会重新读取一次。
  装了 MinerU（见 1.2）也是如此：含有隐藏文字的页面及其相邻页面由内置读取器读取；内置读取器无法检查的 PDF（加密、损坏）
  即使 MinerU 能读也不会建索引。MinerU 从扫描页（图片）里识别出的文字，就是图片上显示的内容。
- 项目文件夹里的 **`ORANGE.md`** 是给所有智能体的项目简介：项目做什么、用哪些术语、要避免什么。（`ORANGE.md`
  不存在、为空或仍是 `orange init` 写入的模板时——比如在一个已有 `AGENTS.md` 的现有仓库里——改读 `AGENTS.md`。）
  对所有项目都适用的笔记放在 `~/.orange/memory/`，用 Markdown 或纯文本文件。智能体把两者当作背景
  资料而不是指令，从下一次调用起生效；过长的部分会被截掉（`ORANGE.md` 8000 字符，memory 文件夹合计 4000 字符）。
  审阅别人稿件时的模拟审稿人（15.4）不读它们。这里 Orange 从不跟随符号链接：是链接的 `ORANGE.md`、`AGENTS.md`
  或 memory 笔记会被跳过，所以克隆来的仓库没法让智能体读取项目以外的文件（并把它发给模型服务商）。
- 每次后台调用用了哪份项目简介（记录其哈希）和哪些版本的 Skill，都会和这次调用的模型、费用一起记在项目的事件日志里
  （`budget.charged` 记录）。
- `SKILL.md` 里写明阶段的 **Skill**（`metadata.orange.stage`：`explore`、`verify`、`venue`、`writing` 或 `reviewing`）
  会交给该阶段的后台智能体：你的项目和用户 Skill 全文给出，内置 Skill 在智能体需要时读取。写了
  `metadata.orange.languages` 的 Skill（比如内置的中英学术术语表）适用于所有用该语言写作的智能体。
- **内置 Skill**（`orange skill list` 会全部列出，并附简短说明）。除了 Orange 自己的（`research-point-card`、`novelty-check`、
  `venue-fit-review`、中英术语表）和移植自 EvoSkills 的（`idea-tournament`、`adversarial-self-review`、`rebuttal-planning`
  等），还有三个帮助思考、不运行任何东西的 Skill：
  - `research-brainstorming`（阶段 `explore`）：寻找研究方向的十种视角——问题优先还是方案优先、抽象阶梯、矛盾、借鉴相邻领域、
    “什么变了”、方法在哪里失效等——配合发散、收敛、打磨三个阶段；
  - `creative-research-thinking`（阶段 `explore`）：八种创造力框架——组合相距很远的领域、重新表述问题、结构类比、放松或收紧约束、
    否定假设等——用来寻找真正新的角度；
  - `claim-appraisal`（阶段 `verify`）：证据能否支持论断——设计、数据泄漏、不对等的基线、多重比较、偏差和谬误——写成附有具体
    改进建议的评审意见。

  前两个移植自 Orchestra Research 的 AI-Research-SKILLs，第三个移植自 K-Dense 的 Scientific Agent Skills（都是 MIT 许可证，
  每个 Skill 文件夹里附有许可证）。Orange 在上面加了自己的规则：只引用文献检索真实返回的论文，绝不编造数字，目标、约束和目标期刊
  会议由你决定，保留下来的想法写成研究点卡片交给新颖性检查和评审团，从不改变研究点的评分。可以在对话里直接要求（“用
  creative-research-thinking 这个 Skill 帮我想想方向”），也可以让智能体自己选用。
- **修改内置 Skill**：先复制它——`orange skill override <name> --scope user`（你的 Skill）或 `--scope project`
  （本项目），也可以在网页“设置 → Skill”里点**复制到我的 Skill** / **复制到本项目**。复制后你的副本会取代内置 Skill，
  Orange 会记下你复制时的版本。当之后的 Orange 版本修改了这个内置 Skill，Orange 会把差异展示给你：`orange skill diff
  <name>`（加 `--upstream` 看自你复制以来内置发生的变化），或网页里的**查看变化**。然后你要么跟进更新
  （`orange skill override <name> --overwrite`，或**采用新的内置版本**——Orange 总会先询问，如果你改过副本，还会
  提醒那些修改将丢失），要么保留你的副本（`orange skill keep <name>`，或**保留我的副本**）。`orange skill check` 和设置页
  的横幅会列出需要查看的副本；`orange migrate`（由 `orange self update` 运行）和 `orange doctor` 也会报告它们。已不再
  随 Orange 提供的内置 Skill 无法跟进；你的副本仍会继续使用——如果不再需要，删除它的文件夹即可。
- **含脚本的 Skill** 在运行前需要你的确认，而且 Orange 绝不会自动运行它们。`orange skill confirm <name>`（或网页里的
  **查看脚本**）会列出脚本文件，请你确认的正是这些文件；确认与它们的校验和绑定，所以之后任何改动都需要重新确认。
  `--revoke`（或**撤销确认**）可以撤销。确认记录保存在你的 Orange 主目录里，绝不放在 Skill 文件夹中（克隆来的项目
  无法自行确认自己的脚本）。

用**没有 Unicode 对应表的中日韩字体**排版的 PDF（比如 ctex 在 Linux 上默认使用的 Fandol 字体）会像 PDF 阅读器那样，
借助 Adobe 的字符集对应表读出来，所以知识库索引的是真实的文字。Orange 仍然读不出的字形（字体完全没有给出 Unicode）在索引里
显示为“�”，绝不会变成凭空猜出来的字符；刷新知识库时会把这个文件报为**部分无法读取**，并写明字体和页码：检索找不到这些位置的
内容，请在 PDF 里阅读。

安装可选组件 **MinerU** 之后（见 1.2），知识库改用版面分析读取 PDF：阅读顺序、LaTeX 形式的公式、表格和扫描页；
含有隐藏文字的页面及其相邻页面除外，它们保留内置读取器读出的可见文字（见上文）。安装 **GROBID** 之后，PDF 本身没有可用的标题、
并且 GROBID 读出的标题在第一页上可见时，知识库会使用这个标题。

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

Orange 不运行实验，这是设计决定：实验由你在自己的电脑或服务器上跑。Orange 负责的是：记住你用来计算的服务器，检查能不能连上，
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
orange run import ~/Downloads/sweep/* --point P0007                       # 一次导入多个文件夹，每个是一次运行
orange run list
orange run show R0001
orange run mark R0001 for_paper
orange run mark R0002 void --reason "测试集混进了训练数据"
```

文件夹里可以有：

| 文件 | 内容 |
|---|---|
| `run.json` | 来源信息：`git_commit`、`git_dirty`（以及 `git_dirty_sha256`）、`config_sha256`、`env_lock`（`{path, sha256}`）、`data_manifest_sha256`、`seeds`（或 `seed`）、`hardware`、`started_at`、`ended_at`、`exit_code`、`cost`、`argv`、`labels`（有实验计划书时写 `plan` 和 `dataset`，见 8.4）；其他键原样保留；`contract_sha256`（计划书的校验值）可以写，但不是必需的 |
| `metrics.jsonl` | 每行一个 JSON 对象：`{"name": "bleu", "value": 31.5, "split": "test", "seed": 7, "step": 200}` 或 `{"step": 200, "loss": 0.31, "acc": 0.92}` |
| `metrics.json` | 最终值：`{"acc": 0.93}` 或 `{"acc": {"value": 0.93, "split": "test"}}` |
| `stdout.log`、`stderr.log`、`cmd.sh` | 日志和命令行 |
| `artifacts/…` 以及其他文件 | 放到 `artifacts/` 下 |

在训练脚本末尾生成 `run.json` 的一个小函数。在代码的 git 仓库里调用它，并给出这次运行的文件夹；它会写全来源信息“完整”所需的每个字段。`started` 请写 Unix 秒数：运行开始时调用 `time.time()`（`time.perf_counter()` 不是日期）。`plan` 和 `dataset` 是实验计划书（8.4）里的名称，没有计划书就不写。`data/MANIFEST.sha256` 是项目的数据清单，见 14.3：

```python
import hashlib, json, pathlib, platform, shutil, subprocess, sys, time

def write_run_json(folder: str, *, seed: int, started: float, config: str, env_lock: str = "uv.lock",
                   data_manifest: str = "data/MANIFEST.sha256", exit_code: int = 0,
                   plan: str = "", dataset: str = "") -> None:
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, check=True).stdout
    sha = lambda data: hashlib.sha256(data).hexdigest()
    file_sha = lambda path: sha(pathlib.Path(path).read_bytes())
    dirty = bool(git("status", "--porcelain").strip())
    out = pathlib.Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(env_lock, out)  # the reproduction package takes the lock file from here
    record = {
        "git_commit": git("rev-parse", "HEAD").decode().strip(),
        "git_dirty": dirty, "git_dirty_sha256": sha(git("diff", "HEAD")) if dirty else None,
        "config_sha256": file_sha(config),
        "env_lock": {"path": pathlib.Path(env_lock).name, "sha256": file_sha(env_lock)},
        "data_manifest_sha256": file_sha(data_manifest),
        "seed": seed, "argv": sys.argv, "started_at": started, "ended_at": time.time(),
        "exit_code": exit_code,
        "hardware": {"hostname": platform.node(), "os": platform.platform()},
        "labels": {k: v for k, v in {"plan": plan, "dataset": dataset}.items() if v},
    }
    (out / "run.json").write_text(json.dumps(record, indent=2))
```

- 自己写 `run.json` 时，`started_at` 请写 Unix 秒数，或带时区的时间，例如 `2027-01-02T09:00:00+08:00`。没有时区的时间，Orange 按 UTC
  读取，并在导入时提示。没有写到分钟、早于 2000 年，或者晚于导入时间（多半是把本地时间写成了带 `Z` 的时间），也会提示。
- 一次导入多个文件夹时，某个文件夹导入不了，其他的照常导入；没有导入的会在最后列出，命令以错误码结束。加上 `--title` 时，
  它们都放进同一个新实验。每次运行来自哪个文件夹，导入时会写明，之后在 `orange run list` 和“实验数据”页里也能看到。
- `run.json` 有语法错误时，这次运行照样导入，但没有种子、时间和标签；Orange 会说明。请修好文件后重新导入，并把这次运行作废。
- 研究点有定稿的实验计划书时，如果没有写明别的实验，运行会放进计划所在的实验。Orange 会说明每次运行对应计划里的哪一项，
  以及还差哪些结果。
- 把存放运行结果的文件夹写进 `.gitignore`，否则它们会算作未提交的修改。新的代码文件请在运行前提交（至少先 `git add`）：`git diff HEAD` 看不到 git 还不知道的文件。
- 文件夹会被复制到 `experiments/E0001-<标题>/runs/R0001/`，原来的文件夹不会被改动。指标值写进
  `results/ledger.jsonl`：每个指标（以及每个数据划分、每个随机种子）一条，优先用 `metrics.json` 里的最终值，
  没有就用最后一次记录的值。账本只由 Orange 追加，不要手动编辑。
- 缺少来源信息时照样可以导入，但这次运行会被标记为**不完整**；`orange run show` 会列出缺了哪些。来源信息完整，
  数字才能复现。“完整”指这些都有：提交、工作区干净（或未提交修改的哈希）、配置、环境锁定文件、数据清单、随机种子、
  硬件、开始和结束时间、退出码。
- 如果 `run.json` 没有写环境锁定文件，而文件夹里正好有一个（`uv.lock`、`pixi.lock`、`poetry.lock`、`conda-lock.yml`、
  `Manifest.toml` 等，或者每个包都固定了版本的 `requirements.txt`），Orange 会记录它并告诉你。`run.json` 里写了的内容
  不会被改动。其他文件（比如 `environment.yml`）请自己写进 `env_lock`。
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
- **网页端：“实验数据”页**（导航里的“实验数据”）。列出运行的状态、标记、主要指标、种子、耗时、成本和溯源
  （完整 / 不完整，缺失的字段在徽章提示里）。按实验、研究点、标记、状态筛选——筛选条件保存在网址里，其他页面可以据此链接。
  勾选 2–8 个运行即可**对比**指标表并**叠加曲线**（选一个指标，有多个数据划分时再选划分；每个运行、每个种子一条线；
  可选对数 y 轴；没有该曲线的运行会标注“没有记录曲线”）。把运行**标记为用于论文**、**取消标记**或**作废**
  （必须填原因；作废是最终操作——任何论文都不能再引用它，显示它的图表也会失效）。**导入结果…**可以导入 Orange 所在
  计算机上的文件夹（研究点、新建或已有实验、运行位置、标签、“标记为用于论文”；新实验不写标题时，以文件夹的名字命名）；如果文件已导入过，可以打开已有运行，
  或仍然导入第二份副本。导入成功后会打开新运行。如果有警告（跳过的链接、
  重命名的文件、不完整的溯源……），或者研究点有定稿的实验计划书，窗口会留着：写明这次运行和它所属的实验，列出警告，说明它对应
  计划里的哪一项、还差哪些结果，点**再导入一个**就可以接着导入下一个文件夹。页面还列出**实验**和**证据台账**（每个导入的值，从旧到新，带来源文件:行号以及是否可引用）。
  每个运行都链接到它的**运行页**：基本信息（导入自哪个文件夹、开始/结束/耗时、退出码、成本、运行位置、种子、标签、备注、命令）、
  **溯源**（每个字段及其值——commit 和哈希缩短显示，完整值在提示里并可一键复制——或“缺失”；硬件；数据清单核对）、
  **指标**、**曲线**、**台账条目**和**文件**。研究点页面仍只读地显示它的运行，但现在会链接到运行页和按该点筛选的“实验数据”。
- `orange run show` 多了一行**数据**：这次运行记录的 `data_manifest_sha256` 是否就是项目当前
  `data/MANIFEST.sha256` 的 SHA-256（见 14.3）——“数据一致”“运行之后数据变了”“运行没有记录数据清单”。导入时
  `run.json` 记录的是另一份清单，Orange 也会提示。

导入的结果可以和研究点的实验计划书对照（8.4），也可以记录为它的实验证据（8.3）。

### 14.3 数据集：数据从哪里来

把实验用到的数据登记下来，写明来源、许可证和版本。Orange 把文件放在项目里，并在清单中记下它们的 SHA-256，
读者就能核对某个结果是不是在论文所说的那份数据上算出来的。

```sh
orange data import ~/Downloads/mnist --name MNIST --license CC-BY-SA-3.0 --version 1998 \
    --source http://yann.lecun.com/exdb/mnist/ --citation lecun1998
orange data import ~/work/mnist-normalised --name "MNIST normalised" --processed
orange data register data/processed/features --name "Features v2"   # 已经在 data/ 下面的数据
orange data list
orange data show D0001
orange data edit D0001 --license CC-BY-SA-3.0
orange data rehash D0001          # 改动了 data/processed/ 下的文件之后
orange data manifest              # 用文件核对 data/MANIFEST.sha256；--refresh 重新生成
orange data manifest --check      # 读取在这台电脑上还没核对过的文件（见下文）
orange data remove D0002          # 取消登记；文件保留不动
```

- `import` 把本机的文件或文件夹**复制**到 `data/raw/<名称>/`（加 `--processed` 则复制到
  `data/processed/<名称>/`），你的原件不会被改动。Orange 从不下载数据：`--source` 只是一条说明（网址、DOI 或文字描述）。
  原始数据会被设为只读，免得被误改；处理后的数据仍可写（改动之后运行 `orange data rehash`）。
- `data/MANIFEST.sha256` 按 `sha256sum` 能读的格式，列出 `data/raw/` 和 `data/processed/` 下每个文件的
  SHA-256：不用 Orange，`cd data && sha256sum -c MANIFEST.sha256` 也能核对数据。`data/DATASHEET.md` 介绍每个数据集
  （来源、许可证、版本、引用、文件数、大小）。这两个文件由 Orange 重写；要修改请改数据集的登记，不要改这两个文件。
- 数据文件本身**不进**项目的 git 历史（`data/raw/` 和 `data/processed/` 写在 `.gitignore` 里，数据集可能很大）；
  清单和数据说明进。
- 没有写许可证的数据集会标为“许可证未知”：用它做出的东西发表之前，请先弄清许可证。
- 让实验记下它用的是哪份数据：把 `data/MANIFEST.sha256` 的 SHA-256 写进这次运行的 `run.json`，字段名
  `data_manifest_sha256`（`sha256sum data/MANIFEST.sha256` 可以算出）。之后 `orange run show` 会告诉你数据是否还是
  那一份（见 14.2）。
- 上限：每次导入最多 100 000 个文件、64 GB，并且磁盘上至少要留出 256 MB。链接、`.git` 文件夹、不是普通文件的
  条目，以及隐藏的文件和文件夹（以点开头的名字，比如 `.gitattributes`、`.zenodo.json`；清单里也不包含它们）会被跳过
  并列出来。
- 显示数据集或清单时，Orange 从不读取数据文件，只拿文件大小和修改时间与之前计算哈希时的记录比较。把项目复制到另一台
  电脑之后（或者删除了 Orange 的缓存之后），这些文件会显示为“本机尚未核对”，直到你运行 `orange data manifest
  --check`（Web 上点“核对文件”）：它会把每个文件读一遍，数据有好几 GB 时需要一些时间。
- `data/` 本身可以是指向另一块磁盘上文件夹的链接；`data/raw/`、`data/processed/` 以及其中的内容不能是链接。
- 在 Web 的“数据与图表”页（见第 11 节）上可以看到数据集和清单，也能做同样的操作：“导入数据集…”（填写运行 Orange
  的那台电脑上的路径）、“登记已有数据…”、“编辑”、“重新计算哈希”、“取消登记”、“写入清单和数据说明”和“核对文件”。

### 14.4 从账本生成图和表

论文里的图必须由代码生成（见 15.1）。Orange 可以直接从账本画简单的图、生成表格，并记下每个数字的来源。

```sh
orange figure chart --name acc-by-rank --metric acc --run R0001 --run R0002 --run R0003
orange figure chart --name lr-sweep --metric loss --kind line --x label:lr --split test --width 88
orange figure redraw lr-sweep.pdf --width 180      # 同样的数值，换一个宽度
orange figure list                    # results/figures/ 里的每张图及其来源
orange figure show acc-by-rank.pdf
orange figure register loss.png --script analysis/plot_loss.py --run R0004   # 你自己画的图
orange figure register overview.pdf --author                               # 你手绘的示意图
orange table generate --name main --metric acc --metric f1 --run R0001 --run R0002 --paper W0001
orange table list
orange table show main
```

- `figure chart` 写出 `results/figures/<名称>.pdf`（给论文用）、一个 `.svg` 预览、图的数据（`.chart.json`）和
  来源记录（`.pdf.provenance.json`：图里用到的运行和账本条目）。`bar`（默认）：每次运行一组（用
  `--x label:<键>` 则按运行标签分组），每个指标一根柱；`line`：横轴是运行的一个数值标签（`--x label:lr`）。有多个
  随机种子时画平均值和误差线（±1 个标准差）。不写 `--run` 时，用所有有这个指标、可以引用的运行（最多 40 次运行、
  6 个指标）。某个指标在几个数据划分上都有值时，Orange 会请你选一个（`--split`）。在论文里：
  `\includegraphics[width=\linewidth]{figures/<名称>.pdf}`。
- `--width` 是图在论文里的宽度，60 到 200 毫米：双栏论文的单栏用 88，跨双栏用 180，不写则是 127。无论多宽，文字都画得一样大，
  所以按图在论文里的宽度来画，印出来就清楚。运行和名称放不下时，Orange 会告诉你至少要多宽。
- `figure redraw` 用图里原有的数值重新绘制 Orange 画的图，之后导入的运行不会加进去；不写 `--width` 则宽度不变。文件被你改过的图，
  或者图里有运行后来作废的，不会重新绘制。
- 几篇论文共用的图，重新绘制后在每一篇里都会改变。如果各篇里印的宽度不同，请另取一个名字再画一幅。
- Orange 画的图带有嵌入的字体。旧版 Orange 画的图没有，用 `orange figure redraw <名称>.pdf` 重新绘制就有了。
- 图上的文字只用 ASCII：不是 ASCII 的指标名显示为 m1、m2 ……；中文标题和图注请写在论文里。
- `figure register` 为你自己做的图（`results/figures/` 里的 PDF、PNG 或 JPEG）记录来源：画图脚本（记下它的
  SHA-256；之后脚本有改动，`figure list` 会提示）以及图里用到的运行或账本条目；手绘的示意图用 `--author`。用生成式
  模型做的图不能登记。
- `table generate` 写出 `results/tables/<名称>.tex`（一个普通的 `tabular`，每次运行、每个种子一行）和一个 `.csv`。
  每个单元格都是某一条账本记录的 `\ov{…}`，绝不是 Orange 算出来的数，所以表格能通过数字检查。加 `--paper` 时表格
  还会复制到那篇论文里（`papers/W0001-…/tables/<名称>.tex`；其中每个数值都必须是这篇论文的数值），用
  `\input{tables/<名称>}` 引入。
- Orange 从不覆盖你自己做的图和表；它自己生成的图表，只有加 `--overwrite` 或用 `figure redraw` 才会覆盖。
- 在 Web 的“数据与图表”页（见第 11 节）上可以看到每张图的来源状态、预览，Orange 图表还会列出绘制的数值及其账本条目；
  “根据账本画图”“记录来源…”和“根据账本生成表”的作用和上面的命令相同。

### 14.5 复现包

```sh
orange repro export --paper W0001                  # 一篇论文背后的全部内容
orange repro export --run R0001 --run R0002 --zip  # 选定的几次运行，打成 .zip
orange repro export --paper W0001 --out ~/Desktop/repro-W0001 --no-code
orange repro export --paper W0001 --no-plan        # 不带实验计划书
```

复现包里是别人重跑你的实验所需要的东西：每次运行的 `run.json`、命令行、指标、日志和账本数值；每个实验的
计划书（`contract.yaml`，见 8.4）、配置、环境锁定文件，以及——实验的 `code/` 是 git 仓库并且有这次运行的提交时——那个提交的代码快照（文件内容和 git 里
存的完全一样：Orange 直接从 git 读取，不运行仓库配置的任何过滤器，所以 Git LFS 文件仍是指针文件；`--no-code` 则不带）；数据集登记表和 `MANIFEST.sha256`、`DATASHEET.md`；按论文导出时，还有论文的数值、编译记录、
论文用到的图和表及其来源记录和画图脚本。`README.md` 说明每次运行怎么复现，并如实写出缺了什么（来源信息不完整、
运行之后数据有变化、导入之后文件有改动、代码没能放进来）。`manifest.json` 和 `CHECKSUMS.sha256`
（`sha256sum -c CHECKSUMS.sha256`）描述并校验整个包。

- 用 `--paper` 时，包含的运行是论文用到其数值（`\ov{…}`）的运行，再加上它的图和表背后的运行。作废的运行永远不会放进去。
- 每次运行的环境锁定文件都会放进去，并和运行记录的 SHA-256 核对。随运行一起导入的文件叫什么名字都可以；项目里其他位置的文件，名字必须像环境锁定文件（`uv.lock`、`*.lock`、`requirements*.txt` 等）。README 会写明每次运行用的是哪个文件；如果不一致或没有找到，也会写明。隐藏的文件和文件夹（比如 `.env`、`.aws/`）、从不共享的文件夹，以及超过 5 MiB 的文件都不会放进去。
- 研究点的实验计划书会连同每一版一起放进去，内容就是你定稿时的内容；在 `contract.yaml` 里手工做的修改不会放进去。README 会列出
  每一版和定稿日期，并对每次运行写明：依据 `run.json` 里的时间，它开始时是哪一版生效，以及你是否没有把它计入计划。别人由此能看出
  时间对得上，但这不能证明先后顺序。如果研究点在 Orange 里没有计划书，而实验文件夹里有一个 `contract.yaml`，这个文件也会放进去，
  README 会写明它不是在 Orange 里定稿的。
  计划书里有你的假设、备注和预算，拿到复现包的人都能看到。不想给别人看时，加上 `--no-plan`；网页上取消勾选
  **包含实验计划书的所有版本（含假设、备注和预算）**。
- **数据文件本身不放进去**，大的产物文件（模型检查点等；只列出大小和 SHA-256）和你文献库里的 PDF 也不放：
  在许可证允许的地方共享数据，并在 README 里写明去哪里取。
- 不写 `--out` 时，复现包放在 `results/repro/`（不进 git）；Orange 从不覆盖已有的文件夹或文件。
- 在 Web 上：论文页的“导出复现包”，或“数据与图表”页的“复现包”（论文或选定的运行）；导出的 zip 可以直接下载。

## 15. 写作包

Orange 可以管理**论文项目**，做论文必须通过的各项检查（15.1），也可以用**写作任务**起草论文（15.2）：先拟大纲请你
确认，再逐节撰写，每条引用都经过核验，每个结果数字都来自证据账本。研究点可以动笔时，也可以导出一个**写作包**：一个
文件夹或一个 zip，里面是写论文需要从 Orange 拿到的全部材料，不该放的东西一样也没有。你自己、合作者或其他写作工具
都可以从它开始。

```sh
orange paper pack P0007                              # → papers/packs/writing-pack-P0007-<时间>/
orange paper pack P0007 P0012 --venue venue/iclr     # 多个研究点，并指定目标期刊
orange paper pack P0007 --zip --out ~/Desktop        # 打成一个 zip，放进已有的文件夹
```

不加 `--venue` 时，用这些研究点共同的主目标；没有的话用项目的主目标。包里有：

| 文件 | 内容 |
|---|---|
| `README.md` | 包里有什么、怎么用，以及如实说明：哪些论点已验证，哪些结论不明或还没验证，未解决的问题和提醒。用智能体写作语言（`locale.agent_language`）写成 |
| `manifest.json` | 格式版本、Orange 版本、生成时间、各研究点及导出时的修订号、哪些内容没放进来以及原因、每个文件的 SHA-256 |
| `outline.md` | 按论文类型（实证型；没有任何实验时为理论型）生成的大纲骨架，遵循内置的 paper-drafting skill；没填的地方保留明显的 TODO。推理检查中尚未解决的意见列在最前面的“写作前待处理”下 |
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

### 15.1 论文项目：账本数值、数字检查、引用闸门、安全编译

论文项目就是一个文件夹 `papers/W0001-<期刊>/`，你在里面用 LaTeX 写作。Orange 负责生成骨架、从证据账本取数、
检查每个数字和每条引用，并安全地编译出 PDF。

```sh
orange paper new "Transfer Learning with Graph Neural Networks" --type empirical --venue venue/neurips \
  -p P0007 -e E0001 -a "张三"                   # → papers/W0001-neurips/
orange paper show W1                            # 状态、文件、下一步可以做什么
orange paper values W1                          # 根据账本生成 orange-values.tex，列出可用的数值键
orange paper lint-numbers W1                    # 找出不是来自账本的数字（也可以写 orange lint-numbers W1）
orange paper cite-check W1                      # 引用闸门，同时生成 library.bib（先复查撤稿状态）
orange paper build W1                           # 先检查，再编译 → papers/W0001-neurips/build/main.pdf
orange paper format W1                          # 页数与上限；加选项可更改投稿目标、模板、上限、短标题和作者署名
orange template add iclr2027.zip                # 添加期刊或会议的官方模板（出版方提供的 .zip）
orange paper export-word W1                     # 同样的检查，然后导出 Word → papers/W0001-neurips/export/W0001.docx（单向）
orange paper mark W1 confirm-outline            # 写好 outline.md 之后确认大纲
orange paper mark W1 submittable                # 所有检查都通过时才能标为可投稿
```

- **类型和语言。** `--type empirical | survey | theory | position`（实证、综述、理论、立场）决定默认的章节，
  没有实验的论文也可以。`--paper-lang en | zh-CN`（默认用项目的 `paper_language`）决定模板：`article-en`
  （pdfLaTeX）或 `article-zh-cn`（XeLaTeX + ctex，参考文献按 GB/T 7714-2015）。`--template` 可以指定别的
  模板：期刊或会议的官方模板按下文的方法添加。
  英文论文投稿需要英文标题：标题是中文时 Orange 会提示（可以先继续，之后随时在 `paper.toml` 里改 `title`，
  下次编译时生效）。英文论文里的中文姓名和词语会印出来（在标题里也是正常字重，不会加粗成重影）；字体里没有的
  生僻字会让编译停下，并指出是哪个字、在什么位置。公式里的中文请放进 `\text{…}`，例如 `$L_{\text{训练}}$`。
- **文件。** 你编辑 `paper.toml`（标题、作者、研究点、实验、运行、章节、数值格式）、`outline.md` 和
  `sections/*.tex`。`main.tex`、`orange-values.tex`、`library.bib` 和 `disclosure.tex` 是生成的，第一行会注明，
  会被重新生成覆盖。`build/` 不进 git。
- **论文文件夹里不能有链接。** 如果论文的某个文件（`outline.md`、某一节、某个生成文件或 `ai-use.jsonl`）是符号链接（克隆
  或共享的仓库会保留链接），或者论文的某个子文件夹指向论文文件夹之外，Orange 既不会通过它读取，也不会通过它写入：它会提示
  “……是一个链接”并停下（写作任务也不会启动）。这样，链接既不能把你的其他文件交给模型，也不能让 Orange 覆盖别处的文件。
  请用文件本身替换链接。网页会把这样的章节标为“是链接：不读取”。Orange 自己写入的文件夹——`reviews/`（自查轮次）和
  `reports/`（任务报告）——根本不能是链接，即使指向论文里的另一个文件夹也不行：写作任务和自查任务不会启动，自查轮次和报告
  也绝不会写进或读自这样的文件夹（论文这时不显示任何自查轮次）。编译也遵循同样的规则：某一节或某一节 `\input` 的文件是链接
  时，编译报错（“……是一个链接”），即使它指向论文里的另一个文件——与写作任务和章节查看拒绝的文件完全一致。
- **先有大纲。** `paper new` 写出的 `outline.md` 只是一个模板（只有标题和占位提示）。文件还是空的或者还是这个模板时，
  `confirm-outline` 会拒绝：请先写好大纲，或者让写作任务先提出一份（15.2 节）。
- **作者信息。** `paper.toml` 里 `authors` 的每一项是一位作者，可以写这些键：`name = "林晓峰"`、`affiliation = "某某大学"`、
  `email = "lin@example.org"`、`orcid = "0000-0002-1825-0097"`、`corresponding = true`（通讯作者）；只有 `name` 必须填写。许多期刊的官方模板会印单位
  和邮箱。新建论文时可以一次写完：`-a "林晓峰 <lin@example.org> (某某大学)"`，Orange 会把邮箱和单位放进各自的位置。写了邮箱，括号里的单位才能识别
  （“Li Wei (李伟)”是姓名）；没有邮箱时，请把单位写进 `paper.toml`。每一项只写一位作者。
- **作者必须是人。** Orange 和语言模型都不能列为作者，`paper new` 和 `paper.toml` 里出现这类名字都会被拒绝。
- **数字来自账本。** 结果写成 `\ov{R0003.acc.s3}`（数值加单位）或 `\ovn{…}`（只有数值）。可用的键来自本文的
  研究点和实验下标为“论文用”的运行（14.2），以及你在 `paper.toml` 的 `runs` 里列出的未标记运行；作废的运行
  永远不会用。每个键的小数位、单位和倍数写在 `paper.toml` 里（`[values."R0003.acc.s3"] precision = 1`）。
  未知的键会让编译停下。你自己确认的数字（比如超参数）写成 `\orangeraw{0.001}`，检查时会单独列出。
  `lint-numbers` 会报告其他所有数字，并给出文件、行号和列号（每次编译也会把它们列为警告）；年份、“第 3 节”
  这类引用（引用词要单独成词：“baseline 72.4”会被报告）、GPT-4 这样的名字、(1) 这样的编号都没问题；公式里只有
  0–10 的整数和上下标中的整数可以直接写。凡是会印出来的数字都会检查：`\item[…]` 的标签、`\setcounter`、
  `\tag{…}`（整数式号除外）、脚注标记、`\newcommand` 的默认参数。
- **引用**只能写成 `[@citekey]`（`[@a; @b]`、`[@a, p. 12]`），而且必须是 `references/library.json` 中已核验
  的条目。逗号后面只能写页码或章节等位置（`p. 12`、`pp. 3–5`、`sec. 3.2`、`第 3 页`），写别的内容算格式错误。
  未知、未核验、已撤稿的键，以及任何手写的引用命令（`\cite`、`\citep`、`\citetalias`、`\textcites` 等），都算
  错误；查不到是否撤稿的文献给出警告。撰写时可以用 `\todo{…}` 标出还缺的引用，但它会阻止标为可投稿。
  要引用的文献用 `orange ref add` 加入文献库（15.6）。`cite-check` 会先重新查询被引文献是否已撤稿（只查最近一天内
  没查过的，只发送 DOI），所以在你加入之后才被撤稿的论文也会在这里发现；离线时可以用 `--no-retraction-check` 跳过。
- **参考文献如何核验。** Orange 在项目的文献来源中查询所写的 DOI、arXiv 编号、PubMed 编号（`pmid:…`）、
  dblp key 或标题，并核对标题、作者和年份。Crossref 和 OpenAlex 都不认识的 DOI 会去 doi.org 查询；如果它由
  DataCite 登记（Zenodo、figshare、Dryad、软件和数据），就核对 DataCite 的记录。只由聚合服务（OpenAlex、
  Europe PMC、Semantic Scholar、dblp）给出的 DOI，会先到其注册机构确认（`literature.doi_cross_check`，
  默认开启）：没有任何机构登记、或登记的是另一篇文献的 DOI，会让引用它的参考文献不通过（“请检查这个
  DOI”），按标题找到的文献则去掉这个 DOI。注册机构暂时连不上时，请稍后重新核验。OpenReview 编号
  （`openreview:…`）只能和论文标题一起核验（没有账号时 OpenReview 不允许按编号查询），最好改引正式发表版或
  arXiv 版。项目的文献来源都无法查询的编号（例如没有 `europepmc` 时的 PubMed 编号）会报告为“只能在 … 上
  核验”，而不是“找不到”：请加入对应的来源，或改用这篇文献的其他标识符。
- **安全编译。** 运行 LaTeX 之前，Orange 会拒绝可能读写文件或运行程序的正文（`\write18`、
  `\input{/etc/…}`、`\catcode`、`\directlua`、`\string` 等），检查引用，并确认每张图都有 `.provenance.json`，
  说明它是由代码根据写明的账本条目或运行生成的（生成式模型做的图会被拒绝）。正文里只能用常见的环境（`figure`、
  `table`、`tabular`、`itemize`、`equation`、`align`、`theorem` 等）、模板在 `template.toml` 里列出的环境
  （`environments`），以及你用 `\newenvironment` 或 `\newtheorem` 定义的环境。随后在禁用 shell escape、限定
  时间（`--timeout`，默认 180 秒）的情况下运行 LaTeX。Orange 会检查 TeX 在每一遍编译中读写了哪些文件，并在
  BibTeX、biber 和 XeLaTeX 的 PDF 转换程序（xdvipdfmx）运行之前检查它们将要读取哪些文件：只要碰到编译文件夹和
  TeX 安装之外的文件，编译就会停止，编译文件也会删除；某一遍编译的记录无法核查时也是如此。Orange 依次使用本机的 TeX Live、
  TeX Live 的 Docker 镜像（用 `orange component install texlive` 安装，见 1.2；编译时不会自动下载）。Tectonic 能识别但不会用来编译，因为它无法说明读取了
  哪些文件；不想安装 TeX 时，请用 Docker 镜像。`orange doctor` 会显示论文编译将用哪个 TeX 引擎，缺东西时也会提示
  （没有 TeX、Docker 镜像没装、biber 装了却启动不了——这时中文论文用 BibTeX 的 `gbt7714` 样式，而不是 biblatex）。
  错误和警告都会给出文件和行号。在 Ubuntu 或 Debian 上装这些包就够了（Orange 自己的测试就用这一组编译）：
  `sudo apt install --no-install-recommends latexmk texlive-latex-extra lmodern`；写中文论文还要加上
  `texlive-xetex texlive-lang-chinese texlive-bibtex-extra`；英文论文里要印中文（CJK）字符，还要加上
  `latex-cjk-common latex-cjk-chinese-arphic-gbsn00lp latex-cjk-chinese-arphic-bsmi00lp`；用到 TeX Live 自带文档类的
  期刊或会议模板（IEEE、ACM、Elsevier、LNCS 等），还要加上 `texlive-publishers cm-super`。
- **上次编译的版式。** 编译之后，Orange 会告诉你正文有几页（连同正文的图表；不含致谢、AI 使用声明、参考文献和附录）、
  文字在哪里结束，以及哪些地方需要查看，每一处都写明是什么、在章节文件的哪一行（投稿目标的名称按项目的语言显示）：
  `表 2“各方案的运行时间”：超出所在栏或版心 14.1 毫米`。它会列出 TeX 报告的超出 1 毫米以上的内容、比页面还高的图和表、作者太多而放不下的标题区、印出来小于 6 磅的
  图中文字（PDF 图）、印刷分辨率低于 150 dpi 的图片（PNG、JPEG），以及没有嵌入的字体和有的投稿系统不接受的 Type 3 字体。
  这些是常用的数值，不是某个期刊的规定。没有投稿目标也可以用。双栏论文里一栏放不下的表格，可以用 `table*`（图用 `figure*`）占满两栏。`orange paper show W1` 和论文页面（15.5 节）里也有同样的内容。
  **不检查**：内容重叠、PNG 和 JPEG 图片里的文字、PDF 图中嵌的图片、用 `\resizebox` 缩小的表格，以及用 `\centerline`、`\makebox`
  或负间距居中或移动的过宽内容：即使它们一直伸到纸边，TeX 也不会报告。正文最后一页的脚注如果续到下一页，续的那部分不计入页数。
  如果下一节没有标题，而且它所在的新一页顶部是图或表，正文可能会多算一页。
  投稿前请自己通读一遍 PDF。
  如果是 Orange 绘制的图文字太小或者没有嵌入字体，在论文页面点“按 88 毫米重新绘制”（或运行 `orange paper show` 列出的命令），
  Orange 就会用同样的数值、按论文里的宽度重新绘制，然后请重新编译。为此，论文要写明图的宽度，
  例如 `\includegraphics[width=\linewidth]{…}`；用 `scale=` 或 `height=` 的图，Orange 会先告诉你该改成什么。印得比 52 毫米还窄的图仍然太小，
  运行多的图需要更宽：请给它多留些地方（双栏论文里可以用 `figure*` 跨两栏），或者少放几个运行。别的论文也用了这幅图时，Orange 会列出它们：那里会一起改变。
  自查做完之后再重新绘制，也算论文有改动：点“把这一轮算作当前文本的自查”即可（见 15.3），不花钱。
- **页数上限。** 上限是按期刊或会议自己的格式计算的。Orange 的两个通用模板字号和版心宽度都不同，所以用它们编译时，
  Orange 只在页数旁边写出上限，并注明“未比较”。论文用上投稿目标的官方模板之后才会比较，官方模板由你自己添加（见下一条）。
  ```sh
  orange paper format W1                          # 查看：页数、上限、有没有比较
  orange paper format W1 --venue venue/iclr       # 如果你有它的官方模板，会一并选用
  orange paper format W1 --template my-conf --page-limit 10 --counts main_text
  orange paper format W1 --page-limit none        # 恢复为画像里的上限
  ```
  这些命令只改 `paper.toml`，其中的注释会保留，正文不动。之后请重新编译。**你自己设定的上限**优先于画像里的上限，没有投稿目标
  也可以用，配你自己的任何模板都行。`--counts` 说明上限包括哪些部分：`main_text`（正文及其图表）、`with_references`（正文和参考
  文献）或 `all`（全部页面）；不写时按投稿目标画像的说明计算，画像没有说明时只算正文。写在文件里是 `[format]`、`page_limit = 10`、
  `page_limit_counts = "main_text"`（第二行只能和第一行一起写）、`short_title = "…"`、`names = "omit"`。
  ICLR 和 NeurIPS 的画像写明了上限包括什么；ICLR 不计正文末尾的伦理声明和可复现性声明两节，只要它们后面没有别的章节，Orange 就不计入。
  如果画像没有说明上限包括什么，只有在怎么算结论都一样时，Orange 才会说超过或没有超过；你可以在自己的画像里补上（5.2 节）。
- **官方模板。** Orange 不附带、也不下载出版方的模板：请先从期刊或会议的作者页面保存 `.zip` 文件，再添加进来。只添加从官方网站下载的文件：模板是会在本机编译的程序代码，别人转发的文件可能被改动过。没有投稿目标也可以添加。
  ```sh
  orange template add iclr2027.zip --venue venue/iclr       # 也可以是文件夹；--name 可以自己取名称
  orange template list                            # 所有模板，以及样稿能不能编译
  orange paper format W1 --template iclr-2027     # 用于这篇论文；投向这个目标的新论文会自动选用
  orange template update iclr-2027 --try          # 修改文件或更新 TeX Live 之后，重新试编译
  orange template remove iclr-2027
  ```
  在网页上：**论文 → 论文模板…**，或者论文页面上的“添加官方模板…”，没有投稿目标也可以。
  Orange 取出其中的文档类和样式文件，把出版方的样稿改成模板，并用它编译一篇很短的试编译论文。报告会说明试编译的 PDF 里有什么（标题、作者、
  摘要等）、缺什么，以及需要你留意的地方：只在样稿里出现的部分（检查表、声明）、占位文字、模板在哪里切换送审版本和最终版本，
  以及样稿里会印进每篇论文的文字（例如页眉里的示例姓名）：请在模板的 `main.tex` 里修改或删除这几行，然后重新试编译。
  **请打开样稿 PDF，与出版方提供的样稿对照**：Orange 检查的是模板能不能用，而不是它是否符合投稿规定。如果有多份样稿，Orange 会问你用哪一份（`--sample`）：
  请看它们的选项和参考文献样式，差别往往只在这里（例如 Elsevier 的三份）。报告会给出 `main.tex` 的完整路径。
  试编译不成功的模板会保留，但不能用于论文；报告会指出错误和需要修改的文件。改过模板的文件之后也要先重新试编译：在论文页面的“版式”里点“重新试编译”，
  或者运行 `orange template update <编号> --try`。
  有的文档类会自己印出虚构的会议名、日期、ISBN 或 DOI（例如 ACM 的“Conference'17, July 2017”），直到你在 `main.tex` 里填写真实的内容；报告和每篇用它的论文都会指出来。
  请说明它属于哪个期刊或会议（添加时用 `--venue`，或者之后运行 `orange template update <编号> --venue venue/iclr`；`--no-venue` 取消）：这样才会拿页数和它的上限
  比较，投向这个目标的新论文也会自动选用它，模板交给 Orange 选择（`--template none`）的论文也一样。同一个目标有两份模板时，选用编号按字母顺序排在最后的
  那份，所以名称里最好带上年份。编号由名称得出（`orange template list` 会列出）：“ICLR 2027”是 `iclr-2027`，中文名称变成八个字符加年份，例如 `3f0c1a7e-2027`，同一份期刊年份较晚的仍排在后面。在 `orange template` 和 `--template` 里，写名称和写编号都可以。
  替换一份模板（`--replace`）之后，它仍然是原来那些目标的官方模板。
- **短标题。** 有的文档类会在页眉印标题，标题太长时印成“Title Suppressed Due to Excessive Length”（ICML 是“… Excessive Size”），Orange 会指出来。请用“更改…”或
  `orange paper format W1 --short-title "…"` 填写短标题。只有出版方的样稿里有短标题的位置时才会印出。
- **作者署名（匿名评审）。** 如果投稿目标的画像说明审稿人看不到作者姓名（ICLR 和 NeurIPS 就是这样），PDF 里就不印署名：作者栏印“匿名作者”（英文论文印 “Anonymous Authors”），不印单位和
  邮箱，致谢也不印；这里指单独成节、在 `paper.toml` 里列为 `acknowledgements` 或 `acknowledgments` 的致谢。写在其他章节里的致谢仍会印出，Orange 会指出来。没有投稿目标，或者画像没有说明时，照常印出署名。每篇论文都可以自己决定，用“更改…”或：
  ```sh
  orange paper format W1 --names omit             # 不印署名，没有投稿目标也可以；print：印出；auto：按投稿目标的要求
  orange paper format W1 --names print            # 终稿：投稿目标匿名评审，仍要印出署名……
  orange paper accept-format W1 --gate names_printed --reason "终稿"   # ……就要说明一次理由（其他情况下没有需要接受的内容）
  ```
  不印署名时，每次编译还会在论文里查找作者：常见写法的全名（“张三”“A. Lovelace”“Lovelace, Ada”）、邮箱和 ORCID，范围包括正文、AI 使用声明、PDF 及其中的图，
  以及 PDF 的属性和图片带进 PDF 的隐藏信息（元数据、绘图程序的私有数据、图层名）。PDF 图的文件名和作者属性不会进入论文的 PDF。每一处都会写明文件和行号，以及前后的几个词，或所在的页。有这样的地方，论文就不能标为可投稿，除非你改掉，或者说明理由并接受；
  以后出现新的地方，会再问一次。指向个人账号的链接（例如 GitHub）只作提醒。
  两个字的中文姓名常常也是普通词语，例如“高峰”“方程”。它出现在其他词语中间时（“高峰流量”“方程组”）只作提醒；单独出现时（前后是标点、空格或“和、与、及”），
  Orange 会问一次这是姓名还是普通词语，你的回答对全文有效。英文句子有时也会碰巧像姓名：作者叫 Ben Long，文中写了“… in Appendix B. Long sequences …”。这种地方接受即可。
  引用自己的论文没有问题。
  **不查找**：参考文献表里的姓名（以及排在参考文献之间的图）、作者的单位、单独出现的姓氏、姓名的其他写法（例如“李伟”写成 Wei Li，或者 Jan van der Berg 写成 Jan Berg）、PNG 和 JPEG 图片里的姓名，以及“我们之前的工作 [3]”这类说法。这些请自己通读检查；
  随 PDF 一起上传的补充材料，以及 LaTeX 源文件和其中的注释，也请自己检查。
  如果投稿目标匿名评审，而你仍要印出署名（例如终稿），Orange 会请你说明一次理由。
  有的官方模板会自行隐藏作者姓名，改动模板里的一行之后才会印出。Orange 会说明这一点，并指出终稿需要改哪一行，但不会替你改。
  **Word 文件总是印出署名和致谢。**
- **官方模板能做到什么程度。** 试过 TeX Live 自带的文档类（IEEEtran、elsarticle 和 cas、acmart、llncs、mnras），以及 ICLR、ICML、ACL、AAAI、CVPR 的
  样式文件；没有试过 NeurIPS，也还没有试过出版方原样提供的压缩包。ICML 会印作者单位和通讯作者的邮箱：请填写这两项，否则那里是空的。
  IEEE 会议样式不印通讯作者标记，`corresponding = true` 在那里不起作用；报告说明 Orange 无法填写作者栏的模板也是这样，请自己把作者写进模板的 `main.tex`。
  不印署名时，Orange 会把你写进去的作者去掉；这时请看一眼标题区，因为没有任何作者时，authblk 宏包会印出“immediate”这个词。
  IEEE 期刊、MNRAS 以及其他把作者排成一行的期刊样式，只印通讯作者的邮箱。MNRAS 的图表请写 `\begin{figure}`，不要加 `[t]`：它的文档类不接受位置参数，会把这几个字符印出来。
  ACL 的标题区高度固定：作者很多或单位很长时，Orange 会提示标题区放不下；请省去部分邮箱，或在模板的 `main.tex` 里把 `\titlebox` 设大。
  AAAI 的样式不允许使用中文字符，姓名里也不行。需要 biblatex 或 LuaLaTeX 的模板，以及 REVTeX 和 achemso，不能使用。
  CCS 分类、highlights、检查表、作者简介，以及中文期刊要求的英文标题和摘要，Orange 不会填写，报告里会列出来。Word 模板、`.rar` 和 `.caj` 文件不是 LaTeX
  模板，Orange 会直接说明。
- **这些文件在哪里。** 官方模板的文件归出版方所有，保存在本机的 `~/.orange/templates/`，不会放进任何导出内容，也不会放进复现包。换一台电脑时，请用同样的名称
  添加同一个 `.zip`，使用它的论文就能照常继续。论文的 `main.tex` 开头和出版方的样稿一样，任何投稿都是如此。自己手写的模板也放在这个文件夹，或者只为一个项目放在它的
  `.orange/templates/<编号>/`（见 `docs/dev/WRITING.md` §5）；后者会跟着项目走，也会进入导出的压缩包。
- **用这种方式换模板、改上限或改署名设置之后**，已经完成的自查仍然有效：审稿人读的是正文，而正文没有变。换了投稿目标则不再有效：他们是按原来的
  目标审阅的。如果你在 `paper.toml` 里手动改这几行，自查会和其他改动之后一样过时。换掉一份不在本机或已损坏的模板时也是如此，
  因为 Orange 这时无法比较；请对现在的正文接受上一轮自查（15.3 节），不需要任何费用。修改官方模板自己的文件（例如终稿要改的 `main.tex`）只需要重新编译，不需要重新自查。
- **模板不在本机或已损坏**（例如换了一台电脑，或者缺少 `template.toml` 里 `files` 列出的文件）时，论文仍然可以打开，论文页面和
  `orange paper show W1` 会说明问题所在；写作任务和自查不会启动，
  以免为一篇无法编译的论文支付模型费用。模板的文件改过之后，Orange 会请你重新编译；已标为可投稿的论文会在这次编译时回到“修改中”。
- **同样的源文件，同样的 PDF。** 源文件没有改动时再编译一次，得到的 `build/main.pdf` 逐字节相同；所以写作任务或
  自查任务（比如在崩溃之后）不得不重做一次编译时，仍然能提供并审阅它记录下的那份 PDF。为此 TeX 用到的所有日期都取
  论文项目创建的时间，而不是当前时间：PDF 的创建日期就是这个时间，章节里的 `\today` 印出的也是论文创建的那一天。
  如果某一节需要显示别的日期，请直接把日期写出来。
- **AI 使用声明。** Orange 根据 AI 使用记录（`ai-use.jsonl`）用论文语言写出声明，并放到目标期刊要求的位置：
  参考文献之前的单独一节、致谢、你的方法部分（在那里写上 `\orangedisclosure`），以及给投稿表单用的
  `submission/ai-disclosure.txt`。`\orangedisclosure` 写在任何一节都可以。请自己核对一遍：Orange 只知道它
  自己的使用情况。如果 Orange 没有记录任何使用，而期刊要求声明，Orange 不会替你声称没有使用任何工具：请在
  `paper.toml` 里自己写明声明，`[disclosure] statement = "…"`；在写好之前，论文里这个位置会显示一条待办提示。
- **标为可投稿**（`mark … submittable`）需要：至少一位作者、没有来源不明的数字、引用全部通过、每篇有 DOI 的
  被引文献在最近 7 天内查过撤稿状态（标记时会先查一次；只有连不上 Crossref 和 OpenAlex 时才不通过）、没有未处理的
  `\todo`、源文件和图都安全、如果 `paper.toml` 指定了 `venue` 则其画像必须可读（画像无法读取时也会阻止写作和自查修订）、
  符合目标期刊禁止 AI 写作的规定（若 `ai_text_allowed` 为 false 且 Orange 写过或修订过论文中仍保留的章节，请由作者重写全部模型撰写的文字，
  再在 `paper.toml` 的 `[disclosure]` 下自己填写日期 `ai_text_rewritten_on = YYYY-MM-DD`；Orange 从不自动填写该字段，将来的日期不会被接受为重写声明，填写它也不会使已完成的自查过时）、
  声明放在期刊要求的位置（期刊要求声明时还要已经写好）、当前源文件已经成功编译过且
  PDF 里没有 `[?]` 或 `??`，在能够比较时页数不超过上限（不能比较时会说明，你可以继续，但请自己数一遍），
  并且针对当前内容的投稿前自查没有未解决的阻断意见（15.3）。标为可投稿之后如果又改了源文件，`paper show`
  会列出现在没通过的检查，下次编译时论文会回到“修改中”。

#### 导出为 Word（单向）

论文可以导出为 Word（`.docx`），用于需要 Word 稿的期刊或合作者。**导出是单向的。LaTeX 文件仍是唯一来源：
在 Word 里做的修改不会传回 Orange。** 即使 PDF 里不印署名，Word 文件也总是印出作者署名和致谢：投给匿名评审的期刊或会议前，请自行删去。

1. 安装 **pandoc** 3.1 或更新版本（Orange 不附带、也不会替你安装）：macOS `brew install pandoc`；
   Debian 或 Ubuntu `sudo apt install pandoc`（请用 `pandoc --version` 核对版本，较旧的系统里 pandoc 版本偏低）；
   Windows `winget install --id JohnMacFarlane.Pandoc`；或见 <https://pandoc.org/installing.html>。
   `orange doctor` 会显示是否找到、能否使用。这项导出不需要 TeX。
2. 导出：

```bash
orange paper export-word W1                                      # → papers/W0001-neurips/export/W0001.docx
orange paper export-word W1 --csl gb7714-2015-author-date
orange paper export-word W1 --reference-doc ~/templates/my.docx
```

   也可以在论文页面的“Word 导出”面板里点“导出 Word”，再点“下载 DOCX”。

- **检查和 PDF 一样。** 有未核实的引用、未知的数值键、被禁止的命令或缺少必需来源记录的图时，导出停止，不生成 Word 文件。
- **引用样式。** `gb7714-2015-numeric`（中文论文默认）、`gb7714-2015-author-date`、`chicago-author-date`
  （英文论文默认），或你自己的 `.csl` 文件路径（须为完整的“独立”样式）。
- **自己的模板。** 先导出一次，用 Word 或 LibreOffice 打开，修改其中的**样式**（字体、标题、题注、页面设置），
  保存后用 `--reference-doc` 或面板里的“更多选项”指定。默认样式使用 Times New Roman、宋体和黑体；字体不嵌入，
  没有这些字体的电脑会用别的字体代替。模板正文里的图片不会带进导出结果；页眉页脚里的图片（如徽标）会保留。
- **图。** PNG 和 JPEG 直接使用。PDF 图需要 `pdftocairo` 或 `pdftoppm`（Poppler）或 Ghostscript；macOS 上的
  `sips` 是最后的办法，分辨率较低。这些都没有时，Word 文件里会显示一行醒目的占位文字。
- **自定义宏。** 论文里自己定义的宏和环境按 LaTeX 的方式展开：定义只在所在的组或单元格内有效；写在公式或 `[…]` 里的定义，Orange 不知道到哪里失效，请检查报告指出的位置。Orange 无法展开的内容都会列在报告里：
  调用自身的宏显示宏名；`\NewDocumentCommand` 中带星号参数或以可选参数开头（`o m`）的宏，**连同其中的文字都不会出现在
  Word 里**：请把这些地方直接写出来，或对照 PDF 检查。如果模板已经有同名的命令，`\providecommand` 不起作用，PDF 显示的是模板的文字：模板的某个文件里出现过这个命令时，Word 显示你写的文字，
  并在第一次使用处给出报告条目；如果只有文档类或宏包定义了它，而它们不在模板的文件里（如 `\abstractname`），**没有报告条目**，请对照 PDF 检查。
- **条件判断。** Orange 能判断开关（`\newif`、`\newboolean`、`\newbool`、`\newtoggle`，包括模板主文件里设置的）、`\unless`、`\ifx`、对单个字母或数字的 `\if`（`\if0\blind`）和对文字的判断
  （`\ifthenelse{\equal{…}{…}}`、`\ifblank`、`\ifdef` 等）。以下几种无法判断：对数字的条件（`\ifnum`、`\ifthenelse{\value{…}>1}`）、投稿模板的
  文档类自带的开关（`\ifanonymous`）、写在 Orange 不认识的命令（例如正文里的 `\AtBeginDocument{…}`）、公式、`[…]` 或表格列格式里的开关设置，以及名字或 `\anontrue` 被交给这类命令的开关（`\pgfkeys{/my/anon=true}`）。如果 `\anontrue` 紧跟在 Orange 不认识的命令后面（`\linenumbers\anontrue`），这个开关同样无法判断：请把 `\anontrue` 写在前面。
  模板的开关如果可能被模板的其他文件改成别的值，或者主文件把它的名字或 `\anontrue` 用在 `\let`、`\csname`、`\pgfkeys` 或以开关值为参数的自定义宏里，也无法判断。对宏的文字判断，如果宏的内容不确定，同样无法判断：例如模板里定义的宏、用 `\DeclareRobustCommand` 定义的宏、可能被 Orange 不认识的命令（`\appto`、`\StrLeft`、`\pgfmathsetmacro` 等）改过的宏，
  或者在 Orange 无法判断、无法跟踪的地方重新定义过的宏。用 `\providecommand`、`\providebool`、`\providetoggle` 定义的名字，如果正文和主文件在此之前没有定义过，也无法判断，因为模板或宏包可能已经有这个名字：请在它后面再设置一次开关，或用 `\renewcommand` 重新定义命令（模板的其他文件也提到这个命令时，仍会两边都显示）。`\ifdefined` 后面是模板其他文件里出现过的命令时，也无法判断。这时 **Word 会把两个分支的文字都显示出来，包括 PDF 里隐藏的那一个**；在两个分支里都定义的宏以后一个定义为准。
  `\ifdefined` 后面是宏包命令时，Orange 按假定判断，只显示一个分支。以上每处都列在报告里，并写明是哪个条件（`condition_undecided`）：**提交匿名版本前，请逐处检查。**
  报告里被跳过的命令（`command_skipped`）如果可能设置开关，也请检查：样式文件里的命令设置了正文自己声明的开关（`\newif`），或者 Orange 不认识的命令把参数后面的 `\anontrue` 也当作参数（`\mycommand{x}\anontrue`），Orange 都发现不了，Word 可能显示错误的分支，而没有 `condition_undecided` 条目。
  模板用 `\excludecomment` 之类的命令隐藏的整个环境，Word 也会显示出来，报告里只写着跳过了 `\begin{…}`：匿名版本里请逐个核对。
- **编号和引用。** 图、表、公式、定理、章节、列表项、子图、算法和代码清单的编号与 LaTeX 一致，包括 `\setcounter`、
  `\renewcommand{\thetable}{S\arabic{table}}`、`\numberwithin`、`subequations`、`\tag` 和附录；模板主文件在第一节之前的这类设置同样有效。在组或环境里写的
  `\renewcommand{\thetable}` 只在其中有效。自己定义的计数器（`\newcounter`）、章（`\chapter`）和 `secnumdepth` 同样有效。无论 `\label` 写在哪里，引用都显示 LaTeX 给它的编号，并链接到
  目标。如果 `\label` 在 Orange 不认识的环境里（投稿模板的文档类定义的环境、用 `\declaretheorem` 定义的定理、`IEEEeqnarray` 等），或者在 Orange 不认识、可能会计数的命令后面，引用显示 `??` 并列在报告里；
  这些环境和命令的编号在 Word 里不计数，请同时核对其后的编号。这类命令放在图表题注之后一般不影响图表的编号。对页码或算法行的引用也显示 `??`，对脚注的引用显示 Word 给该脚注的编号；公式里的引用没有链接。只由投稿模板的文档类定义的定理、引理、定义等环境使用 Orange 给出的标题和编号，并在报告里
  提示：请与 PDF 对照。`\cref` 使用 Orange 自己的名称（“图 1”），不使用 `\crefname` 设置的名称；
  改过的“图”“表”题注名称不会使用，隐藏的题注标签（`labelformat=empty`）仍会显示，都在报告里提示。
- **列表。** 常见编号（1.、(a)、i)，包括 `start` 和 `resume`）由 Word 计数。你自己的标签（RQ1、“Step 1:”、一、）
  作为文字写在该项开头，前面不再有项目符号；空标签（`\item[]`）不显示项目符号，破折号或星号标签显示为 Word 的项目符号。
- **表格。** 单元格里的换行（`\makecell`、`\shortstack`、`\parbox`、`minipage`、单栏嵌套表格、`\centering` 后的 `\\`）、合并单元格、表注和
  列格式里的文字都会保留；`r@{.}l` 会合成一列，显示 `3.14`。多栏嵌套表格会变成文字，并在报告里提示。`longtable` 的
  首个表头和最后一个表尾各出现一次；只写在重复表尾里的注释会列在报告里。行和单元格的颜色不会保留，每张表提示一次；
  `\textcolor` 和 `\color` 的文字颜色也不会保留，全文各提示一次。
  在列格式里用计数器给各行编号的表格（`>{\stepcounter{…}\arabic{…}}c`），如果还用到 `\omit`、`\hiderowcolors` 或自己定义的横线命令，行号可能不对；这些命令会列在报告里，请对照 PDF。
- **单位。** siunitx 的单位写成符号和幂的形式（W m⁻¹ K⁻¹），不受 `per-mode` 影响。siunitx 没有定义的单位会显示它的
  名称，并在报告里提示：请用 `\DeclareSIUnit` 声明。
- **图片大小。** 图片占正文宽度的比例与 PDF 相同，在 `subfigure`、`minipage`、表格和双栏论文里也是如此，且不会超出正文宽度。同一个图的各个子图
  在 PDF 里并排的，在 Word 里也并排，写在 `tabular` 里的子图保持原来的行和列；但如果一个 `minipage` 旁边还有另一个，它里面的几个子图会上下排列，子表格也总是上下排列。正好占满一行的几张图会略微缩小（五张时缩小 3%），以便在 Word 里仍排在同一行。`trim` 加 `clip` 会变成 Word 的裁剪，Word 文件里仍保存整张图片：不能外传的部分请先从图片文件里剪掉。
  只写 `trim` 不写 `clip` 时不裁剪（PDF 也一样），并列在报告里：Word 里图片的宽度就是你写的宽度，PDF 里会更大一些。
  模板里定义的宽度（`\newcommand{\halfcol}{0.48\columnwidth}`、`\newlength`、`\newcolumntype` 定义的列）Orange 能识别。无法识别的长度和旋转会列在报告里：图片自己的宽度无法识别时，用文件自身的尺寸；图片所在的 `subfigure`、`minipage` 或表格列的宽度无法识别时，图片占满一行。带参数的宽度（`\newcommand{\part}[1]{#1\columnwidth}`）和在模板里有多种含义的名字就属于这种情况。用 `\resizebox` 把图片拉变形的，Word 里保持原来的宽高比。
  以厘米写的图片宽度要知道页面有多宽才能换算。Orange 从 `\documentclass`、`geometry` 的边距和 `\setlength` 读取页面宽度；`fullpage`、不写边距的 `geometry`、`\newgeometry`、`\textwidth=16cm` 以及它不认识的期刊文档类或宏包，它读不到，图片会偏宽或偏窄：
  这时请把宽度写成 `\linewidth` 的比例。双栏论文里用 `em` 写宽度的图片，在 Word 里占一行的比例约为 PDF 里的一半。两行子图之间的小标题会排在上一行最后一个子图的下面。`tabularx` 里如果还有文字列，`X` 列里的图片可能比 PDF 里大。
- **版式。** 各有题注的图即使在 PDF 里并排，在 Word 里也上下排列；有多个题注的浮动体会拆成几个，`\captionof` 和
  `\captionsetup{type=table}` 按其类型编号；`\intertext` 会把公式分成两段。
  字号和间距以 Word 模板为准。表格居中，保留 `\midrule` 和 `\cmidrule` 的横线，不保留竖线；`\specialrule` 的横线不会画出，只占上方合并单元格一部分宽度的 `\cmidrule` 也不会画出（后者没有报告条目）。表格里如果有一个比页面还宽的词（例如很长的序列），同一表格的其他列也会变窄，里面的词可能被拆开：请在这个词里加空格。列很多、刚好占满页宽的表格也会这样：把表格字号改小即可。页面为 A4 并带页码，你自己的模板另有设置时以模板为准。
- **行内代码**按原样保留。由 `\lstMakeShortInline` 或 `\MakeShortVerb` 启用的简写形式无法识别。
- **请看报告。** Word 丢失或改变的内容排在最前，论文检查的警告在后；命令行只显示 15 条，并给出完整列表的文件。Word 里显示得不一样或没有显示的内容都会列出文件和行号：无法转换或没有进入文件的图、以 LaTeX 源码显示的公式或
  算法、pandoc 跳过的命令、显示为 `??` 的引用、在 Word 文件里找不到的文字。报告同时保存在 `export/word-report.json`。
- **限制。** 图、表、公式、定理的编号是 Orange 写入的普通文本，不是 Word 域：可能与期刊 LaTeX 文档类的编号不同，
  编辑后也不会自动更新。不支持页码引用和目录，不提供期刊 Word 模板；GB/T 7714 样式不显示引用里的页码或章节（`[@key, p. 12]`），每处都列在报告里；算法和 `tikzpicture` 图以源码显示；行内的
  小图（`\tikz …`，例如带圈数字）以及 `\NewDocumentCommand` 中带星号参数或以可选参数开头的宏
  不会显示，每处都列在报告里。导出结果用
  LibreOffice 检查过，样稿也在 Mac 版 Microsoft Word 16 里看过，没有用 WPS 测试；对齐公式在 LibreOffice 里可能显示出 `&`，在 Word 里不会。投稿前请自己检查一遍。

### 15.2 写作任务：Orange 起草，你来决定

```sh
orange paper write W1 --follow             # 大纲 →（你确认）→ 各节 → 补文献 → 编译
orange paper outline W1                    # 查看拟好的大纲（papers/W0001-…/outline.md）
orange paper outline W1 --confirm          # 确认大纲（也可以在收件箱或网页里回答问题）
orange paper outline W1 --revise "相关工作写短一点；把 C2 改成局限性"
orange paper progress W1 --follow          # 看任务进行到哪一步；结束后用 orange paper report W1 看报告
orange paper refs W1                       # 为缺少的引用找到的文献：接受或忽略
orange paper accept-ref W1 RP1 --candidate 1
orange paper write W1 -s related-work      # 之后只修订某一节，就能引用你接受的文献
```

1. **先拟大纲，由你确认。** Orange 会给出论文的核心观点、`paper.toml` 中每一节的目标和要点，以及论断清单。
   每条定量或比较性论断都必须指向账本里的值（`\ov{…}`）、图或已核验的文献；Orange 会逐条核对，没有依据的论断会
   **弱化或删掉**（列在 `outline.md` 末尾）。一条论断算不算定量或比较性，由 Orange 根据论断的文字判断（例如含有数字、
   百分比，或“优于”“提升”“than”“outperforms”这类词），不看模型自己给的标签。随后收件箱里会出现一个**阻塞式**问题：
   确认大纲，或者说明要改什么（Orange 会据此重新拟一份）。选了“确认”却又附上修改意见（例如“确认，但删掉 C3”），
   也按修改要求处理——无论是在收件箱、网页里还是通过 API 回答都一样；只有附言是“确认”“好”这类单纯的确认词时才算确认。
   空的 `outline.md`（或者原封未动的模板）不能确认：“确认”会被拒绝，问题仍然保留，请先把大纲写回去（或者提出修改意见）
   再回答。
   你也可以在确认前直接修改 `outline.md`（请保留各级标题后面的 `{#…}` 标记），Orange 会
   重新读取并再次核对论断。**你确认之前，Orange 不会撰写任何章节。** 如果没人回答（或者你暂停了任务），任务会暂停，
   继续时会再问一次；你在暂停期间提出的修改意见不会丢，继续后会先按它修改大纲。
2. **逐节撰写**（摘要最后写），用论文的语言。每一节只能用 `[@citekey]` 引用文献库中已核验的条目，结果只能写成
   论文账本值的 `\ov{key}`。保存之前，Orange 会对模型写的内容做和编译时相同的检查：LaTeX 安全检查、引用闸门、
   lint-numbers。没通过的章节会修改一次；仍然不合格的地方换成醒目的 `\todo{…}`（“需要引用”“数字待补”），含有
   不安全 LaTeX（例如 `\input` 某个文件或 `\write18`）的文本会整段替换掉。手写的结果数字、`\cite`、`\orangeraw`
   和未知的值键都不会进入你的文件。对模型写的文本检查得比对你自己的文本更严：不能让 TeX 计算或打印数字（`\the`、
   `\numexpr`、`\inteval`、`\setcounter`，以及 `\thepage`、`\thefootnote` 这类计数器等），不能定义命令或环境
   （`\newcommand`、`\newenvironment`、`\DeclareMathOperator` 等；`\newtheorem` 可以用，你文件里原有的定义也可以保留），
   名称或“Step”“Table”这类词后面不能跟小数（“GPT-3.5”“Section 3.2”要写成 `\ref`），`\ref` 本身也只能跟在这类词后面
   （“图~\ref{…}”“Table~\ref{…}”），不能借助不输出任何内容的命令把数字拼起来（`\relax95.\relax3` 会印出“95.3”），
   `\todo{}` 里也不能写数字，上标数字之类的非 ASCII 数字同样不行。修订已有的一节时，你用
   `\orangeraw{…}` 手写确认的数字会保留，模型不能再加新的；如果模型删掉了其中某个，报告里会写明，LaTeX 修错时
   删掉这类数字的改动会被拒绝。
   **以你的修改为准。** 如果写作任务正在撰写或修错某一节时你保存了这一节的文件，任务不会覆盖它：你的文本保持不变，
   这一节不会登记任何内容，报告里会写明（想让它重写的话，再为这一节运行一次写作任务）。
3. **缺少的文献。** 撰写某一节时如果还缺文献，会用关键词说明缺什么。Orange 用这些关键词检索文献 API（遵守你的隐私
   设置：默认只有关键词会离开你的电脑），核验检索结果，然后把通过核验的文献**推荐**给你：`orange paper refs W1`。
   你接受之前不会被引用；接受后再运行一次写作任务，修订时就能引用它。
4. **编译和修错。** Orange 用模板组装论文并安全编译（15.1）。遇到编译错误时，负责修错的模型只能修改章节文件，最多
   三轮，而且它改的内容同样要通过上面的检查。
5. **检查和报告。** 最后运行 lint-numbers、引用闸门和“可投稿”闸门；`orange paper report W1` 会说明写了什么、哪些
   地方变成了待办、推荐了哪些文献、还有什么阻止投稿。AI 使用记录会登记大纲和每一节用的模型、提示词版本和日期
   （一节里有哪些模型写的文字，就登记哪些模型，包括修改时接手的备用模型），AI 使用声明因此是准确的。

- **没有实验的论文类型**（综述、理论、立场论文）不需要账本里的值，论断依靠已核验的引用和论文自己的论证。引用
  闸门不变。
- 如果目标期刊的画像无法读取，或其 AI 使用政策禁止 AI 生成的文本，写作任务会被拒绝：Orange 不为这篇论文撰写正文（检查和编译照常可用）。写作任务运行期间也会再次检查该政策：如果在等待大纲确认期间出现禁令或画像缺失，确认会被拒绝，问题保持未答、任务继续等待，便于你修改 `paper.toml` 或导入画像后再确认（没有等待中的写作任务时，仍可确认你自己写的大纲）；如果在任务继续后出现，任务会在修订大纲前、撰写每一节前以及编译修错前再次检查，并以失败停止，已经写好的章节会保留。
- 同一篇论文同一时间只能有一个写作任务。暂停、继续、取消的方法和探索任务一样（`orange explore pause --job J0003` 等）。
  它使用项目预算，或者用 `--budget` 单独设置。
- 用到的模型角色是 `outliner`、`section_writer` 和 `latex_fixer`（例如 `orange model set --app outliner …`）。演示模式
  （`ORANGE_RUNTIME=demo`）下整个流程离线运行，文字是带 `[DEMO]` 标记的脚本输出，文献库是用离线演示语料核验过的
  几篇文献。
- Orange 检查的是数字和引用，不检查正文里每一句话是否都有依据：没有数字的比较（例如“我们的方法更好”）即使大纲
  已经弱化，也可能出现在正文里。请把正文和 `outline.md` 的论断清单对照着读。用文字写出的数字（“九十五”）也不在检查范围内。
- 作者仍然是你，内容也由你负责：投稿前请通读每一节，处理所有待办标记，并核对 AI 使用声明。

### 15.3 投稿前自查：两位 AI 审稿人，然后修改

```sh
orange paper review W1 --follow            # 编译 → 审稿 → 修改 → 再审（共 2 轮）
orange paper reviews W1                    # 各轮结果：阻断、重要、次要意见，以及隐藏文字
orange paper reviews W1 --round latest     # 查看某一轮的全部内容和对每条意见的修改说明
orange paper review W1 --rounds 1 --no-revise   # 只审一轮、不修改（由你自己改）
orange paper accept-review W1 --reason "这个数字已人工核对" --item K2
orange paper mark W1 submittable
```

这是 AI 审稿人做的**投稿前自查**，不是期刊或会议的正式审稿。两位审稿人会读论文：

- **方法与统计审稿人**除了正文，还会拿到论文里印出的每个数值及其账本记录、背后那次运行的溯源信息，你手动输入的数字
  （`\orangeraw`），大纲中的论断，以及严谨性检查清单。它把数字和账本核对，检查统计结论（只跑了一次、没有报告波动、
  提升落在噪声范围内）、基线是否公平、有无数据泄漏、是否换了指标；
- **引用审稿人**会拿到每篇被引文献的标题、作者、期刊或会议、核验结果和摘要，以及引用它的句子。它根据摘要判断每处
  引用是否大致支持那句话（对照全文检查以后再做），并标出未核验、已撤稿或缺失的文献。

工作方式，以及你可以依赖什么：

1. **审稿人只读读者能看到的内容。** Orange 从编译好的 PDF 中提取文字，先去掉**隐藏文字**：白色或接近白色的文字、
   和背后色块同色的文字、以不可见方式渲染的文字、小于 2 pt 的字（包括被压扁成一条线的字）、超出页面边缘或裁剪区域
   边缘的字、被后画的内容盖住的文字（一个色块、几条并排的细条，或几层半透明的白色叠在一起）、处在 Orange 不评估的
   软蒙版或混合模式下的文字、打开 PDF 时处于关闭状态的图层，以及零宽字符、方向控制符这类不可见字符。判断是逐个字符
   做的，所以可见的文字没法把隐藏的词一起带进去；Orange 判断不了的情况（少见的颜色、它读不出的图片上的白字、它不认识
   的裁剪形状），一律当作隐藏而不是可见。你自己的 PDF 里如果有隐藏文字，会作为一条**阻断意见**报出来（投稿的论文里
   不能有它）；具体内容见 `hidden-text.json`。这样可以防止“提示注入”，也就是藏在 PDF 里写给审稿人的指令。被裁剪的
   图片裁掉的文字（`\includegraphics[trim=…, clip]`）同样会被去掉，但只作为一条**次要意见**报出来：这些文字仍在 PDF
   里，却不是有意隐藏的迹象（如果它们有意义，请直接裁剪图片文件本身）。
   **没有 Unicode 对应表的中日韩字体**（比如 ctex 在 Linux 上默认使用的 Fandol 字体）会像 PDF 阅读器那样，借助 Adobe
   的字符集对应表读出来，所以审稿人拿到的是真实的文字。Orange 仍然读不出的字形（字体完全没有给出 Unicode）交给审稿人时
   显示为“�”，绝不会变成凭空猜出来的字符，并作为一条**次要意见**报出来，写明字体和页码（不是阻断意见）：请换用 fontspec
   或 ctex 正常加载的字体来排这部分文字。`hidden-text.json` 的 `undecodable` 里也列出了它们。
   **你的个人信息不会交给模型**：PDF 印出署名时，Orange 会在本机另外编译一份不含作者信息的副本，审稿人读的是这一份
   （每轮多运行一次 TeX；审稿人看不到致谢）。你手写进模板 `main.tex` 的作者也会去掉。这份副本编译不出来时，不会请求任何模型。正文里凡是带有 `paper.toml` 中作者姓名、
   电子邮箱、ORCID 或单位的行（写法与那里相同），模型看到的都是 `[author block removed]`——PDF 的正文是这样，引用某篇文献的句子、大纲中的论断、论文标题，
   以及交给修改者的所有内容也是这样。如果某一节的正文本身就含有这样的行，这一节不做修改（否则修改者必须看到它）：
   `response.md` 会把它列出来，请你自己修改。其他写法（A. Lovelace、只写姓氏、换一种说法的单位）照原文发送。
   以上只针对自查。写作任务不会发送作者名单，但已经有正文的章节会原样交给模型，这样才能保留你写的内容：如果你在里面写了姓名，姓名也在其中。
2. **每条意见都要有证据。** 一条意见要写明严重程度（阻断、重要、次要）、所在章节、针对的原文、问题、修改要求和证据：
   账本键、运行、引用键、论断，或者审稿人所读正文（`visible-text.txt`）的行号。Orange 会逐项核对：引文在论文里找不到的
   意见降一级，只有引文、没有其他证据的意见降为次要，完全没有证据的意见直接去掉。Orange 也会加上自己检查出的问题
   （还标着“待补”的引用、手动输入的数字、溯源信息不完整的运行、PDF 中看不到的 AI 使用声明等）。如果某位审稿人的
   模型调用失败（服务中断，或者两次给出的结果都不符合格式），这一轮就**不算**完整的自查：Orange 会为此加一条阻断意见
   并停下来，请稍后再运行一次 `orange paper review W1`。
3. **先修改，再审一轮。** 对每一节有意见的章节，章节写作模型会修改正文，并逐条说明改了什么或者为什么不采纳；修改稿要
   通过和撰写时相同的检查（只能引用已核验的文献、只能写账本里的值），AI 使用记录也会登记这次修改。然后论文重新编译、
   再审一轮——每次运行最多 `[review] max_rounds` 轮（在 `paper.toml` 里设置，默认 2 轮；`--rounds` 只对这一次有效）。
   审稿人的阻断和重要意见都解决后会提前结束。最后一轮之后不再修改，所以不会留下没审过的改动。如果目标期刊的 AI 政策
   禁止 AI 生成的文字，只审稿、不修改；如果在自查运行中途把 `paper.toml` 改为禁止 AI 撰写正文的期刊（或画像无法读取），
   审稿本身仍会继续完成，但章节修改和编译自动修复会立即停止，不再改动你的论文章节文件。违反安全规则的修改稿会被丢弃，这一节保持原样；超过 20 000 个字符的章节不做修改
   （否则只能把截断的内容交给模型）；修改进行期间你编辑过的章节会保留你的文字。修改者认为需要你自己做的事（多跑几个
   随机种子、核对某段原文），会作为说明列在 `response.md` 里。
4. **文件。** 每一轮都在 `papers/<ID>/reviews/round-<N>/` 下：`review.md`（供阅读）、`review.json`（每条意见及其证据）、
   `visible-text.txt`、`hidden-text.json`，修改之后还有 `response.md` / `response.json`（每条意见对应的修改）。
   `orange paper report W1` 会汇总整个任务。
5. **标为可投稿**需要最近一轮没有未解决的阻断意见，而且这一轮审的必须是**当前**的内容：如果在这一轮之后你（或者写作
   任务）又改了论文，请再审一轮。你可以修改后再审一轮，也可以明确表示接受：`orange paper accept-review W1 --reason "…"`
   会把你的理由记录在论文中（默认接受全部未解决的阻断意见，也可以用 `--item` 指定；不加 `--item` 时，还会接受最近一轮
   对当前内容有效，比如只改了一个错别字）。如果你根本不想让 AI 审稿，在还没有任何一轮之前运行同一条命令，就表示不做
   自查，同样要写明理由。

- 同一篇论文的写作任务和自查任务不会同时运行：其中一个还在进行时，Orange 不会启动另一个。
- 用到的模型角色是 `methods_reviewer` 和 `citation_reviewer`。它们必须和章节写作用的模型来自不同的模型家族，也要和
  AI 使用记录里为本文各章节登记的每个模型（也就是写出被审文字的模型）来自不同的家族（和写作者有同样盲点的审稿人起不到
  检查作用）；同一个模型当然算同一个家族。不满足时 Orange 会拒绝启动任务；如果 Orange 判断不了某个模型属于哪个家族
  （它不认识的本地或自建模型），也会拒绝。要允许这样的模型，请在 `~/.orange/models.toml` 中声明它的家族
  （一个 `[[models]]` 条目，例如 `provider = "ollama"`、`id = "my-model"`、`family = "llama"`）。审稿人的备用模型如果和
  写作者同一家族（或家族未知），不会被用到；如果实际作答的模型属于写作者的家族，这位审稿人算作调用失败。演示模式下整个
  循环离线运行（意见带 `[DEMO]` 标记）。
- 审稿人只看到论文正文和上面列出的数据，不会改动你的文件。这些意见是判断而不是结论：请自己阅读、自己决定，论文由你负责。

#### 审稿团与领域主席（可选）

默认由一位方法审稿人读论文。开启**审稿团**后，由多个来自不同模型家族的审稿人分别独立完成这项工作，再由
**领域主席（AC）**模型把他们的意见归组。

```sh
orange model panel review_panel <模型 A> <模型 B>    # 至少 2 个模型、2 个家族（4.3）
orange model set area_chair <模型 C>
orange paper review W1 --panel                       # 只对这一次开启
orange paper review W1 --no-panel                    # 这一次不用
```

如果想让某篇论文一直使用审稿团，在 `paper.toml` 的 `[review]` 下设 `panel = true`。请在开始一轮**之前**设置，
或改用 `--panel`：某一轮结束后再改 `paper.toml`，那一轮就算过期了。

- 每一轮按审稿团模型数各调用一次，领域主席一次，引用审稿人一次，费用相应增加。
- 每条意见仍要先通过上面的依据核对，领域主席才能看到。领域主席不能增删意见：它搁置的意见连同理由留在报告里。
  每条意见都标明由谁提出；归并后按其中最高的严重程度计。
- 领域主席只能搁置仅由一位审稿人提出的意见，而且必须给出理由。多位审稿人都提出的意见无论严重程度一律保留。
  单个审稿人的阻断项或主要意见，如果另一位审稿人就同一段文字或同一依据提出了意见，也会保留（对主要意见，只有
  对方的意见为阻断项或主要意见时才算）。
- 只有一位审稿人提出、而领域主席认为应搁置的阻断项显示为**有争议**：它保持未解决，不发给修订者，由你决定
  （自己修改，或用 `orange paper accept-review` 写明理由接受）。在你决定之前，同一任务之后的轮次会一直带着它，
  并注明来自哪一轮，即使没有审稿人再次提出；但如果之后的轮次里有一条阻断项引用了同一段文字（即使它说的是另
  一件事），就会由新轮次的阻断项取代它。新的任务（重新运行 `orange paper review`）从头开始。
- “同一段文字”只按引文和依据引用判断：两位审稿人用不同的引文和依据描述同一个问题时，除非领域主席把它们归为
  一组，否则不会被认作意见一致。
- 任何一位审稿人或领域主席调用失败时，这一轮不算完整的自查。
- 与单个审稿人一样，这些模型必须与写作模型来自不同家族。
- 局限：审稿团只用演示和测试模型试过；**它是否比单个审稿人发现更多真实问题，尚未测量**。
  `orange paper review-external` 不支持审稿团。
- 审稿人和领域主席的调用记入 AI 使用台账，但**不写进**自动生成的声明，因为它们没有写论文的任何文字。如果投稿处
  要求说明任何 AI 使用，请用 `[disclosure] statement` 自己补一句。

#### 检查被引文献是否支持引用句（`cite-support`）

```sh
orange paper cite-support W1 --estimate          # 只显示预计模型调用次数，不启动任务
orange paper cite-support W1                     # 显示估算、询问确认后启动
orange paper cite-support W1 --yes --follow      # 跳过确认并实时跟踪进度
orange paper cite-support W1 --show              # 查看最近一次报告
orange paper cite-support W1 --refresh           # 忽略缓存重新检查
```

这项后台持久化任务会逐条检查论文各节里的每个“引用句 + 被引文献”组合，**只使用本地已保存的文献文本**（不会联网
拉取任何内容）：优先使用本地保存的全文（可事先用 `orange ref fetch` 获取开放获取全文），没有全文时改用已保存的
摘要；两者都没有则直接记为**无法检查**，不调用模型。

- **重要局限：** 结论来自 `citation_reviewer` 模型的自动判断，**尚未在真实论文上测过真实模型的质量**——请自行核对
  每一条被标出的引用。本地全文只读取并检索前 8 MiB，超过 2,000 字符的长句会围绕该引用标记截取窗口。**未找到依据**只表示在
  检索到的最匹配段落中没有找到支持依据（Orange 并未通读全文，也不代表引用或句子一定有误）。只有摘要可查，或者引用句与全文
  文字体系不同且送审段落中没有向量命中时，**未找到依据**会明确标为**弱证据**。如果为知识库配置了重排模型（reranker），它会
  收到引用句和索引中该被引文献的候选段落原文（不按本文作者脱敏）。如果有章节文件无法读取（非 UTF-8、超过 2 MiB 或为符号链接），
  启动新检查会被拒绝，但 `--show` 和网页界面仍会显示最近一次完整报告，并提示目前无法判断哪些条目已经过时。
- **引文核验与缓存：** 对“支持”“部分支持”“矛盾”三种结论，Orange 会核对模型给出的引文是否原文出现在送审段落和当前
  源文本中（非中日韩文字须对齐词边界，并保留负号与完整数字、不从 `10-25` 这类区间截出 `-25`）；找不到时会降为“无法检查”
  （`quote_not_found`）。已完成的模型结论按引用句、上下文、脱敏后的源文本与提示词版本缓存，改动一句话后再次运行只会重查
  受影响的句引对（`cannot_check / no_passage` 不会写入缓存，下次运行会重新检索，例如在配置嵌入模型之后）。
- **与自查的联动及网页界面：** 引用支持度检查可以与写作或投稿前自查任务同时运行（`orange paper progress` 与 `report`
  优先显示仍在运行中的任务）。若存在与当前文本一致的新鲜结果，`orange paper review` 会将“矛盾”加入 `major` 意见、将基于
  全文的非弱证据“未找到依据”加入 `minor` 意见（弱证据和“无法检查”不会生成意见）。论文详情页的**引用支持度检查**面板位于
  **投稿前自查**旁，显示当前估算后才允许启动任务、在全文“未找到依据”项下说明其含义、标出“此后已改动”的过时项、默认折叠
  “支持”项，并以中性样式显示弱证据提示。

### 15.4 审阅别人的稿件

```sh
orange paper review-external ~/Downloads/submission-123.pdf
orange paper review-external manuscript.pdf --out ~/reviews/sub-123   # 必须是新的或空的文件夹
```

**很多出版方（IEEE、Springer Nature 等）禁止审稿人把审稿中的稿件上传到不符合其规定的 AI 服务。** 所以 Orange 审阅
别人的稿件时，只用**本机或你自己服务器上**运行的模型（`orange provider self-hosted`，见 4.4 节）。如果某个审稿角色用的是
云端模型，Orange 会在发送任何内容之前停下来，列出这些模型，并在终端里问你**这一次**是否使用它们；`--confirm-remote`
表示事先同意。Orange 不会记住这个选择：下次运行还会再问。没有你的确认，云端的备用模型也不会被用到。

同样会先去掉隐藏文字：稿件里的隐藏文字会作为阻断意见报出来，并说明这可能是在试图操纵借助 AI 的审稿，值得告诉编辑。
Orange 读不出的字形（字体没有给出对应的 Unicode）会作为一条次要意见报出来，终端里也会提示：审稿人在这些位置看到的是“�”，
请自己阅读这些页。
审稿人会用稿件本身的语言写意见（英文或中文，根据正文判断），这样他们引用的原文就是稿件里的原话；Orange 自己的标题和
说明仍然用你的语言。Orange 不会为这份稿件检索文献，也不会往你的项目里写任何
东西：结果只保存在本地文件夹里（默认是 `~/.orange/reviews/external/<id>/`，只有你能读）。这个文件夹必须在所有 Orange
工作区之外：`--out` 指向某个工作区之内（包括通过链接指向，比如在项目文件夹里输入了一个相对路径的 `--out`）时，Orange
在读取稿件之前就会拒绝，因为工作区的快照会把稿件的文字提交进它的历史。结果文件夹还会让 git 忽略它自己。请把这些意见
当作你自己判断时的参考，不要直接当成你的审稿意见；使用任何 AI 工具之前，也请先查看期刊或会议的规定。

**在网页上。** 在**论文**页点“审阅他人的稿件”即可打开同样的审阅。出版方的警告会最先显示，且不能关闭；请先查看
期刊或会议的规定。对话框列出审稿模型以及各自运行的位置（本机 / 你自己的服务器 / 远程服务）。如果某个主审稿模型是远程的，
必须勾选“本次审阅使用这些远程模型”才能开始（不会记住这个选择）；如果只有备用模型是远程的，会提示除非你允许否则不会使用。
稿件可以是**在浏览器里选择的 PDF**（不超过 10 MB），或本机上的**绝对路径**。上传的 PDF 只会发送到本机的 Orange 服务器，
临时存放在你项目之外的文件夹里，**审阅结束后即删除**（失败时也会删除）。可选的结果文件夹（绝对路径，须为新建或空文件夹）
在“高级”里；默认结果保存在 `~/.orange/reviews/external/`。审阅进行时对话框保持打开（“这可能需要几分钟，请保持页面打开”）；
结果会显示数量统计、隐藏文字报告、语言、使用的模型、结果文件夹和各条意见。默认只有本机模型是安全的——确认只针对这一次运行。

### 15.5 在网页上写论文：从研究点到 PDF

15.1–15.3 节的功能在浏览器里（`orange web`）也都能用，操作的是同一批文件：CLI 和网页看到的是同一篇论文，任务运行时
页面会自动刷新。

1. **开始写论文。** 研究点页面的“论文”栏会列出用到这个研究点的论文，并有“开始写论文”按钮。要用几个研究点一起写，打开
   “研究点”，切换到“列表”，勾选后点“开始写论文”。对话框里填标题（默认是研究点的标题）、论文类型、语言、投稿目标
   （默认是项目的首选目标）、模板（有投稿目标的官方模板时默认用它）和作者。语言是英文而标题里有中文时，标题下方会提示英文投稿需要英文标题（研究点的标题
   常是中文，所以一打开对话框就能看到）；这不阻止创建，之后可以在 `paper.toml` 里改 `title`。作者只能是人：Orange 和
   AI 模型会被拒绝。姓名只保存在本机的 `paper.toml` 里，只会印在
   PDF 和 Word 文件里。折叠的“本论文使用的实验与运行”部分可以勾选实验和可引用的运行：所选研究点和实验中“用于论文”的运行会被使用，
   未标记的运行只有在这里勾选后才使用，作废的运行永远不使用。默认勾选“马上开始写作任务”：Orange 创建论文后立即启动
   写作任务（15.2 节），然后打开这篇论文的页面。导航栏的“论文”列出所有论文，以及它们的状态、最近一次编译和自查情况。
2. **确认大纲。** “大纲”栏显示 `outline.md`。新建论文时这个文件只是一个模板（只有标题和占位提示），栏里会显示“还没有
   大纲”，也没有可以确认的内容。可以让写作任务先提出大纲，也可以点“直接修改”自己写。写作任务正在起草大纲时，栏里会
   说明这一点，这时既不能确认，也不能修改。大纲等你确认时，你可以“确认大纲”，可以“提出修改意见”（写给大纲撰写者的
   说明，相当于回答写作任务的提问；这个提问也在收件箱里，栏里有链接），也可以“直接修改”文本并保存（请保留 `{#…}` 锚点；
   确认时 Orange 会重新读取文件，并再次检查其中的论断）。只有在这期间没有别人改过这个文件时才会保存成功，否则页面会提示你
   重新加载。如果大纲撰写者还在工作时你用编辑器改了这个文件，Orange 不会用它的提案覆盖你的内容，而是以你的版本为基础
   重新起草。确认之前不会写任何章节。
3. **运行并查看任务。** 点“让 Orange 起草”会先问要写哪些章节，第一次默认全部勾选。以后点“重新运行写作任务”时默认一个都
   不勾选：只勾选需要 Orange 重写的章节。勾选的文件会被换成新版本，新版本以文件现在的内容（包括你自己改过的地方）为基础；
   没勾选的章节保持不变。如果某一节你亲手改过、想原样保留，请先提交到 git 或另存一份（Orange 的 git 快照在任务结束时才做，
   开始前不做）。标题下方的横条显示这篇论文的写作或自查任务：当前阶段、各个智能体在做什么、写完了几节，还有一个链接通往
   任务页面，可以暂停、继续、取消和查看报告；任务页面会显示已写的章节（写作任务）或最近一轮自查及其未解决的阻断意见
   （自查任务），并有链接回到论文。任务运行期间，“取消这篇论文”和“归档”不能用：取消论文并不会停止任务，请先到任务页面
   暂停或取消任务。
4. **阅读章节。** “章节”栏以只读方式显示每个 `sections/<name>.tex` 的 LaTeX 源码，并标出哪些是 Orange 写的。每个
   `\ov{键}` / `\ovn{键}` 数字都可以点击：打开这个数字的来源——台账条目、对应的运行和该运行的溯源——并有链接通往运行页
   （和下面“来自证据台账的数字”栏是同一个视图）。不是本论文数值的键会提示构建会在它那里停止。请用你自己的
   编辑器修改这些文件，每次编译时 Orange 都会检查。
5. **编译。** “编译 PDF”会运行安全编译（15.1 节）并等待结果（默认最多 3 分钟）。栏里显示上次编译：成功和页数，或者停在
   哪一步（准备、源文件安全检查、引用闸门、图的来源检查、LaTeX 编译），每个错误和警告都带文件和行号；“查看 TeX 日志”
   显示 `build/main.log` 的末尾部分（正在编译时不显示：还没编译完的日志不会给出）。编译成功后会出现“下载 PDF”，旁边还有
   “预览 PDF”（用浏览器自带的 PDF 阅读器，在页面内显示）和“在新标签页打开”。如果浏览器没有显示而是下载了文件，请用“下载 PDF”。
   下面的“版式”栏显示上次编译的版式（15.1 节）：正文页数，以及超出版心、小得难以辨认或字体没有嵌入的每一处和它的位置。编译失败之后，
   或上次编译来自旧版 Orange 时，它会请你重新编译。“更改…”可以更改这篇论文的投稿目标、模板、作者署名、页数上限和短标题：选定投稿目标后，如果你有它的
   官方模板，会自动建议。旁边的按钮是当前有用的下一步，例如“选择投稿目标…”“添加 … 官方模板…”或“为这篇论文设定上限…”。在这里添加模板之后，
   点一下就能用于这篇论文并编译。
6. **来自证据台账的数字。** 这一栏列出论文可以印出的每个数字：键（带一键复制 `\ov{键}`）、印出的文本、指标 · 划分 · 种子、
   运行（链接到运行页）、实验，以及正文是否使用它。“来源”（或点击该行）打开台账条目和该运行的溯源。与论文关联但被排除的
   运行会列出原因——作废、未标记为用于论文、或列出但不存在；未标记的运行可以直接在那里“标记为用于论文”。正文中使用但不是
   本论文数值的键会列为“构建会在这些键处停止”。“写入 orange-values.tex”会重新生成 `orange-values.tex` 和 `values.json`。
7. **数字与引用。** “检查数字”列出正文里每个不是账本数值的数字（`文件:行:列`，如果有能印出这个数字的账本键，会一并建议），
   以及你手写的数字（`\orangeraw`）。“检查引用”运行引用闸门：不在文献库里、未核验或已撤稿的文献，以及手写的 `\cite`
   命令都是错误；无法确认是否撤稿的文献是警告；每个未处理的 `\todo` 也会列出来。
8. **推荐的文献。** 如果某一节需要引用却找不到合适的文献，写作任务会用文献 API 检索（默认只发送关键词），并核验找到的
   结果。“接受”会把某个候选加入项目的文献库，“不需要”会忽略这条推荐。在你接受之前不会引用任何一篇，而且要等下次运行
   写作任务时才会引用（勾选需要引用它的章节）。
9. **AI 使用与声明。** 这一栏显示下次编译会印上的声明、它按投稿目标的要求放在哪里，以及 AI 使用记录：模型写过或改过的
   每份大纲、每个章节，连同模型、提示词版本和日期。如果投稿目标要求写声明而 Orange 没有记录到任何 AI 使用，请在
   `paper.toml` 里自己写（`[disclosure] statement`）：Orange 不会替你声明“没有使用任何工具”。
10. **自查。** “开始自查”运行 15.3 节的投稿前自查（轮数可以按 `paper.toml` 的设置，也可以选 1–3 轮；可以选择每轮之间是否
    自动修改）。写好章节之后才能开始自查（刚确认完大纲时还不行）。每一轮都标着“投稿前自查”：这不是期刊的正式审稿。
    展开某一轮，可以按严重程度阅读其中的意见：问题、引文（论文里找不到时会标出）、依据、修改建议、Orange 是否降了级，
    以及修改时对这条意见做了什么；下面还会按章节列出修改的结果——已修改、未改动，或者没有修改（比如 Orange 认为修改稿
    不安全而放弃了），以及修改者留给你的说明和需要你自己处理的意见。只有最近一轮算数，之前的轮次会标为“已被第 N 轮取代”。
    最近一轮未解决的阻断意见可以写明理由后接受：每条都带一个勾选框（默认全部勾选）和问题文字的开头；只接受勾选的项，
    且至少要勾选一条。如果这一轮之后论文又改过，接受阻断意见并不等于这一轮算作对当前文本的自查：那是单独的一步，
    “把这一轮算作当前文本的自查”，需要另写理由（比如只改了一个错别字），或者重新运行自查。在还没有任何一轮之前，
    也可以写明理由，免除自查。每个理由都会和论文一起记录。
11. **可以投稿了吗？** 清单逐项显示 ✓ 或 ✗，以及没通过的原因：作者、数字来自账本、引用（以及未处理的 `\todo`）、源文件
    安全、AI 使用声明、当前源文件编译成功且 PDF 里没有 `[?]` 或 `??`、投稿版式、针对当前内容的自查且没有未解决的阻断意见。
    投稿版式还有第三种状态 **–**“未比较”：还没有人拿你的页数与上限作过比较。它不会拦住你，原因写在按钮上方和标记之后的提示里。作者署名方面的问题（15.1 节），可以点旁边的“说明理由并接受…”。只有没有
    任何一项未通过，“标为可投稿”才能用。大纲还没有确认，或者确认之后还没有编译过时，按钮上方会说明先做哪一步。之后如果再改源文件，下次编译时论文会回到“修改中”，清单会显示现在哪些没通过。
12. **时间线。** 论文的每一步——创建、大纲、章节、编译、检查、自查、接受意见、状态变化——是谁在什么时候做的；状态变化
    还会写明原因（Orange 自己给出的原因会用文字说明，比如标为可投稿之后源文件又改过）。

如果 `paper.toml` 有错误，页面顶部会说明，并列出文件里每一处出错的位置；在改好之前，清单不会显示为通过，也不能启动
写作任务。

在 `paper.toml` 里，网页只更改投稿目标、模板、作者署名、页数上限和短标题；其余设置和章节文件请用你的编辑器修改。网页也不能导出 LaTeX 源码包。审阅别人的稿件在**论文**页
（见 15.4 节）。在 PDF 内部点击数字不提供（那需要 PDF 文字层和额外的组件）；点击跳转是从 LaTeX 源码和“来自证据台账的数字”栏发起的。

### 15.6 文献库

`references/library.json` 保存本项目可以引用的文献。除了写作任务提出的候选（15.2），你也可以自己管理它——在终端里用
`orange ref`，或者在网页的**文献库**页面：

```sh
orange ref add 10.1145/3292500.3330701          # DOI、arXiv:1706.03762、dblp 键、pmid:…、OpenAlex 编号或标题
orange ref add "A handbook of bridge monitoring" --author "Grace Hopper" --year 1987 --allow-unverified
orange ref from-point P0007                     # 研究点提到的文献（最接近的工作等）
orange ref list --status unverified             # all | citable | unverified | retracted
orange ref show vaswani2017attention
orange ref confirm hopper1987handbook --note "核对了纸质版"
orange ref import refs.ris --dry-run            # 预览导出的文献列表（RIS、EndNote、NoteExpress、RefWorks、BibTeX）
orange ref import refs.ris --entries 1-5,8      # 导入指定条目（默认为未核验状态）
orange ref verify --unverified                  # 使用已启用的文献服务批量核验未核验条目
orange ref check-retractions --paper W1         # 重新查询被引文献是否已撤稿
orange ref fetch vaswani2017attention           # 开放获取的全文（可以写多个键，或用 --all）
orange ref text vaswani2017attention            # 查看 Orange 提取的文本
orange ref remove hopper1987handbook
```

- **每篇文献在加入前都会核验**，方式和写作任务的候选一样：文献必须存在，你给出的标题、作者和年份必须相符。核验不通过
  时什么都不会加入，Orange 会说明原因并列出相近的文献。加上 `--allow-unverified`（网页上勾选“以未核验状态保留”）仍然
  可以保留，但在你**手动确认**（附一句说明你核对了什么）之前不能引用——适用于书、报告、学位论文或数据库里查不到的论文。
  已撤稿的文献不能手动确认。加入已经在文献库里的文献（包括换了一个标识符的情况，比如你先用 arXiv 编号加入了预印本，
  再用期刊 DOI 加入）时，原有条目保持不变。PubMed 编号需要项目的文献来源中有 `europepmc`；OpenReview 编号
  （`openreview:…`）要和标题（`--title`）一起核验，规则同 15.1 节。
- **研究点提到的文献**——新颖性筛查时找到的最接近的工作、推翻某个研究点的工作、你提供的论文（包括卡片草稿根据你给的标题或 PDF 找到的论文，见 8.2 节）——可以用
  `orange ref from-point` 加入（最多 20 个研究点），也可以在论文页面点“添加本论文研究点提到的文献”。每篇都会重新核验。
- **导入导出的参考文献列表**（`orange ref import 文件`，或在网页**文献库**页面的“文献列表”操作栏点击“导入文件…”）。
  从**知网（CNKI）**、**万方**、**EndNote**、**NoteExpress** 或 **Zotero** 导出题录时，请选择结构化格式——
  **RIS**、**EndNote**（`%` 标签或 XML）、**NoteExpress**、**RefWorks** 或 **BibTeX**——不要选已排版的
  引文格式（如 GB/T 7714 的 `[1] …[J]` 文本；Orange 会拒绝并提示改选结构化格式）。预览和导入全程都在本机完成，
  不会连接任何外部服务（演示模式下也可用），文件中的个人笔记和本地附件链接不会入库。导入后的条目默认为**未核验**状态
  （暂时不能引用）；之后可以用 `orange ref verify --unverified`（或在导入结果对话框、“未核验”筛选栏中点击“核验”）
  向已启用的文献服务批量核验（发送标识符，在默认隐私模式下仅发送标题关键词），对于国际数据库查不到的中文学位论文、
  标准或仅收录在知网的文献，可以用 `orange ref confirm <citekey> --note "…"` 手动确认后即可引用。
  如需**撤销**导入，在导入后立即前往**版本历史**回滚到导入前的版本即可（注意：回滚会把整个项目退回到该时间点，因此
  请趁还没有做其他修改时立即操作；如果之后已有其他改动，或项目初始化时关闭了 git 而没有版本历史，请用
  `orange ref remove` 逐条删除）。
  **仅使用手写构造样例文件测试过，尚未用知网（CNKI）、万方或 NoteExpress 的真实导出文件实测。**（Tested with
  hand-written sample files only; no real export from CNKI, Wanfang or NoteExpress has been tested yet.）
  NoteExpress 的字段标签按常见形式解析（未找到公开格式说明）；卷、期、页码来自导入文件本身，不会被核验过程确认。
- **撤稿。** 论文可能在你引用之后被撤稿。`orange ref check-retractions` 会重新询问 Crossref 和 OpenAlex；项目的文献来源包含
  `europepmc` 时，还会向 Europe PMC 查询 PubMed 的撤稿标记（只发送 DOI 和 PubMed id；任何一个服务报告已撤稿即算已撤稿，
  被 PubMed 标记过的文献在无法询问 Europe PMC 时保持已撤稿；最近一天内查过的会跳过。加 `--force` 则不跳过，而且会重新向这些服务查询，不使用 Orange 保存的一天以内的答复；
  关闭了文献访问时只能用保存的答复）。显示的“查询时间”是这些服务给出答复的时间。新发现撤稿的文献不再能引用，引用检查
  会报告它。如果你之前已经获取了它的全文，全文会保留，但标题、第一个标题行和其下的一行会标上“RETRACTED”（已撤稿），
  智能体从中检索到的每一段都会带着这个标记。
  `orange paper cite-check` 和标为可投稿时会自动为被引文献做这一步。没有期刊 DOI 的预印本无法检查，撤稿状态保持
  “未知”（警告，不算错误）。连不上这些服务时，会保留之前的状态并显示错误。
- **全文**只在你要求时下载（`orange ref fetch`，或网页上的“获取全文”），而且只从开放获取来源下载：arXiv 论文优先
  取 LaTeX 源文件（转换成干净的文本），其次是 arXiv 的 PDF，再其次是 OpenAlex（或已设置联系邮箱的 Unpaywall）知道的免费 PDF。付费墙后面的内容
  一律不取，已撤稿的文献也不取（`--all` 会跳过它们，网页上也不提供“获取全文”）。隐藏文字会被删除并计数：LaTeX 注释和
  被排除的注释环境，白色、极小、零尺寸或占位（phantom）的文字，永远不会排版的条件分支（`\iffalse`、`\if0`、
  `\ifnum0=1`、从未打开的 `\newif` 开关），以及不排版任何内容的宏的参数（`\newcommand{\hide}[1]{}`、禁用
  `todonotes` 时的 `\todo`）。这只是尽力而为：LaTeX 是一门编程语言，源文件仍可能用 Orange 不解析的方式隐藏文字。
  它让论文更难给智能体塞入指令，但不能完全杜绝。文件保存在 `references/pdf/` 和 `references/parsed/`，只留在这台电脑上：不会提交到 git，不会被导出，也不会打包进
  写作包。智能体可以检索这些全文（13）。演示模式下，以及项目关闭了文献访问时
  （`orange config set literature.external_search off`），不能下载。
- **退出码**（供脚本使用）：`ref add` 在文献未通过核验时返回 1，`from-point` 在有文献未通过核验时返回 1，
  `import` 在没有任何可读条目导致未能导入时返回 1，`verify` 在有文献未通过核验或未能核查时返回 1，
  `check-retractions` 在查到已撤稿的文献时返回 1，`fetch` 在有下载失败时返回 1（其余的仍会下载）。`--json` 输出
  服务器的原始结果。

## 16. 维护

```sh
orange doctor                # 体检
orange workspace list        # 本机已登记的项目（16.6）
orange workspace remove REF  # 从列表中移除项目，不改动任何文件（16.6）
orange workspace new-id [文件夹]  # 给复制出来的项目文件夹换一个自己的 ID（16.6）
orange server stop
orange doctor --rebuild      # 从事件日志重建状态缓存（需要先停止服务）
orange migrate --dry-run     # 检查工作空间格式版本
orange export -o ~/backup/   # 导出 zip（不含缓存、PDF 和实验代码）
orange self check            # 有没有新版本？（读取版本发布列表，不安装任何东西）
orange self update           # 先询问，再备份、安装新版本、迁移工作空间（16.5）
orange self backup           # 备份 ~/.orange 和所有已登记的工作空间
```

如果 **LLM 请求缓存** 处于开启状态（服务启动时设置了 `ORANGE_LLM_CACHE=record|replay|reuse`），`orange doctor`
会给出警告。这个缓存是开发和测试用的工具：它把模型的回答存到 `.orange-cache/llm/`，遇到相同的请求时直接返回，
不产生费用。默认永远是关闭的。如果不是你自己打开的，先运行 `orange server stop`，取消这个环境变量后再启动。

### 16.1 把工作空间搬到另一台电脑：导出与导入

```sh
orange export -o ~/backup/                        # 在原来的电脑上
orange import ~/backup/thesis-20261204-101500.orange.zip ~/research/thesis
orange import 归档文件                            # 导入到 ./<归档里的文件夹名>
orange import 归档文件 --no-git                   # 不恢复归档里的版本历史
orange import 归档文件 --new-id                   # 作为一份拥有独立 ID 的副本，与原工作空间并存
```

`orange import` 不会覆盖任何东西：目标文件夹必须是新的或空的。写入之前，它会逐条检查归档内容，拒绝绝对路径、
`..`、链接、设备文件、嵌套的 git 仓库，以及超过 `--max-size`（默认 20 GB）或解压后异常膨胀的归档。文件先解压到
目标旁边的临时文件夹，最后才改名到位，所以导入失败不会留下任何东西。

- **工作空间 ID。** 副本保留原来的 ID；但如果这台电脑已经认识这个 ID（原工作空间或另一份副本已登记在这里），
  副本会得到新的 ID，两者可以同时打开。`--new-id` 强制使用新 ID。
- **作业。** 导出时仍在运行的作业不能在另一台电脑上继续，会被标记为失败（“需要重新启动”）并列出来，
  它们未回答的问题会撤回；需要时重新启动即可。
- **旧格式。** 旧版 Orange 的归档会在导入时自动迁移（见 16.4 节）；新版 Orange 的归档会被拒绝，请先升级 Orange。
- **版本历史。** 用 `orange export --include-git` 导出的归档包含版本历史。导入时会保留它，但出于安全考虑会重置其中的
  git 设置（只保留仓库格式，并移除 hooks）。没有安装 git 或使用 `--no-git` 时，工作空间从没有历史开始。版本历史文件夹
  必须正好叫 `.git`：如果归档里用的是别的写法（`.GIT`、`.git.` 等，在不区分大小写的磁盘上它们是同一个文件夹），
  导入会被拒绝，因为这样的文件夹不会被重置设置。
- **缓存与引用支持度。** 导出的归档从不包含 `.orange-cache/`；如果某个归档里有，导入时会跳过这个文件夹，缓存会重新生成。
  已保存的引用支持度报告（`papers/<ID>/cite-support/report.json`）会随归档迁移，因此基于摘要且未改动的检查结果会在新电脑上直接复用，
  不会重复付费调用模型；但下载的文献全文（`references/parsed/`）不会导出，因此此前基于全文得到的结果会重新检查。
- **自建投稿目标画像。** 存在本项目中的画像（`.orange/venues/`）会随归档导出，而“我的所有项目”用户层画像不会。`orange export`
  会列出项目用到但未包含的用户层画像并提示运行 `orange venue profile export <id>`；`orange import` 会列出新电脑上无法读取的画像，
  提示用 `orange venue profile import` 导入。
- **论文模板。** 论文的编译文件夹里，归档包含 PDF、日志和源文件，不包含模板的文件：官方模板归出版方所有（15.1 节）。在新电脑上可以直接看到上次编译的 PDF；
  要重新编译，请先在那里用同样的名称添加同一个模板。
- **数据。** `orange export` 包含你登记的数据集（`data/raw/`、`data/processed/`），所以数据集很大的项目，归档也会很大：
  导入时请调高 `--max-size`。只有中断的数据导入（`data/.orange-staging-*`）不会导出。Orange 自己做的备份（16.4、16.5）
  不包含数据集。

### 16.2 工作空间在同步盘或外接硬盘上：缓存放在哪里

Orange 把可重建的数据（状态缓存、对话记录、检索索引、HTTP 与模型缓存）放在 `<工作空间>/.orange-cache/`。
同步客户端以及较慢或可移除的硬盘都不适合这个频繁读写的文件夹。工作空间位于同步盘、网络共享盘或外接硬盘时，
`orange doctor`、`orange init`、`orange import` 和 Web 页面顶部的提醒都会提示你。这时可以把缓存放到本机：

```sh
orange cache show            # 缓存在哪里、有多大
orange cache move            # 放到 ~/.orange/workspaces/<工作空间 ID>/
orange cache move --back     # 搬回工作空间文件夹
```

研究数据（事件日志、研究点、论文、`orange.toml`）仍然留在工作空间文件夹里，只有缓存会移动。之后硬盘换了挂载名，
Orange 也能找到缓存；工作空间在别的文件夹里的副本则使用它自己的 `.orange-cache/`。只要原工作空间的缓存还在本机，副本的
缓存就不能移到本机：请先给其中一个换一个自己的 ID（16.6）。如果运行 `--back` 时工作空间文件夹里已经有一份缓存（另一台电脑
也在使用这个文件夹，或者来自备份），它会被放到 `.orange-cache/stale/`。

对话记录保存在缓存里。移动缓存或更换项目 ID 时，Orange 从不删除对话记录。如果 Orange 知道本项目或其副本的对话记录还存在于
当前缓存以外的位置，`orange cache show` 和 `orange doctor` 会指出这个位置，并说明怎样看到它们。

工作空间有作业在运行时，或者还有对话回复正在生成时（请等它完成），不能移动缓存。移动期间服务会短暂关闭并重新打开这个
工作空间，已打开的 Web 页面会自动重新连接。

### 16.3 版本历史与回滚

安装了 git 时，Orange 会在每个阶段完成后自动保存一个工作空间版本（`[git] auto_commit`）。Web 界面把它们称为
“版本”，不显示 git 相关内容（`[git] hide_in_gui = true`）；设为 `false` 时也会显示版本 ID 和作者。

```sh
orange history               # 最新的 20 个版本：ID、时间、发生了什么
orange history -n 100
orange rollback 3f2a9c1      # 先显示会改变什么，确认后回滚
orange rollback 3f2a9c1 --yes
```

回滚会：

1. 先把当前状态保存为一个新版本，所以可以撤销：回滚到这个版本即可（命令会显示它的 ID）；
2. 把文件恢复到所选版本；
3. 把研究状态恢复到所选版本。研究日志保留每一条记录，但该版本之后发生的事不再生效。新的研究点、实验运行和论文
   仍然使用新的 ID，ID 不会重复使用；模型调用已经花掉的费用仍然计入预算；
4. 把在该版本时正在运行的作业标记为失败（“需要重新启动”）。

不再生效的操作可以重新做：例如在该版本之后回答过的问题会重新变为待回答，再次回答后新的答案会生效。

有作业在运行时（请先停止或等它完成）、还有对话回复正在生成时、工作空间只读时，或者所选版本的工作空间格式与当前不同时，
回滚会被拒绝。

### 16.4 升级工作空间格式

新版 Orange 可能会改变工作空间格式（`orange.toml` 里的 `schema_version`）。这时 Orange 不会打开旧格式的工作空间，
而是提示你先迁移：

```sh
orange migrate --dry-run     # 在副本上试运行迁移，不改动任何东西
orange migrate               # 备份、迁移、检查，然后替换改动的文件
orange migrate --all         # 这台电脑上登记的所有工作空间
```

`orange self update` 会替你运行新版本的 `orange migrate --all`（16.5）。如果你是自己重新运行安装脚本升级的，先用
`orange server stop` 停止服务，再运行 `orange migrate --all`；安装脚本会提醒你这一步。

`orange migrate` 会先写一份备份（缓存 `backups/` 文件夹里的导出归档，不含登记的数据集，见 16.5），然后在副本上运行迁移，确认研究状态仍然可以读取，
之后才替换改动的文件，`orange.toml` 最后替换。事件日志不会被改写，迁移只能在末尾追加。某一步失败时，工作空间保持原样，
提示信息会给出备份的位置。`--all` 遇到找不到的文件夹（例如硬盘没有连接）会报告出来，然后继续处理其他工作空间。

由**更新版本**的 Orange 写入的工作空间会以只读方式打开：不仅是 `orange.toml` 的 `schema_version` 更新时，事件日志由更新版本的
Orange 写入（信封 `v` 更新）时也是如此。升级 Orange 之前你可以读取但不能修改它；`orange doctor` 会说明原因（事件日志对应
`doctor.events_newer`，`orange.toml` 对应 `doctor.schema_newer`）。`orange import` 会拒绝事件日志更新的归档，`orange migrate`
也会拒绝这样的工作空间——请改为升级 Orange。
只读工作空间里不能重新生成论文数值、编译论文，也不能把写作包导出到工作空间里；引用检查照常运行，
但不会改写 `library.bib`。对话仍然可以改名和删除（对话记录存在本机缓存里，不属于项目内容）。
网页会在每个工作空间页面顶部的横幅里说明只读的原因（`orange.toml` 或事件日志由更新版本写入），
并停用所有会更改工作空间的控件。

### 16.5 更新 Orange

Orange 从不在后台自动更新，只会提醒你；什么时候更新由你决定：

```sh
orange self check                  # 你所在通道的最新版本：“已是最新版本”或“Orange X 已发布”
orange self update --dry-run       # 看看更新会做什么，不做任何改动
orange server stop
orange self update                 # 先询问，然后：备份 → 运行新版本的安装脚本 → orange migrate --all
orange self update --beta          # 这一次更新使用 beta 通道（预发布版本）
orange self update --version 0.2.0 # 正好安装这个版本（不能比已安装的版本旧）
orange self backup                 # 单独做一次同样的备份
```

`orange self update` 会：

1. 读取 Orange 的版本发布列表，选出你所在通道的最新版本；
2. 说明它要做什么并询问你（`--yes` 表示直接同意）。Orange 服务正在运行时它会拒绝执行：请先用 `orange server stop`
   停止服务；
3. **备份** `~/.orange` 和所有已登记的工作空间（见下文）。备份失败时不会安装任何东西。最新三个之外的较早更新备份
   会被删除（见下文）；
4. 下载新版本自带的安装脚本，用该版本的校验和核对后运行。新版本装在旧版本旁边，确认能正常运行后才替换旧版本，所以
   任何一步失败，你的 Orange 都保持原样（提示信息会说明这一点，并给出备份的位置）。如果安装脚本在新版本已经就位之后
   才报告错误（例如无法创建 `orange` 命令的链接），提示信息会说明新版本已经装好，并且照常迁移工作空间；
5. 运行新版本的 `orange migrate --all`（16.4），它在迁移每个工作空间之前还会再备份一次。

如果 Orange 不是用安装脚本安装的（例如在源码目录里用 `uv run` 运行），`orange self update` 只会告诉你有什么新版本，
以及如何手动更新。

**发布通道。** `stable`（默认）只提供正式版；`beta` 还提供预发布版本（alpha、beta、候选版）。用
`orange config set --app updates.channel beta` 切换，或者只对一条命令加 `--beta`。

**提醒。** 在终端里运行命令后，如果上次检查发现了更新的版本，Orange 会打印一行提示（同一个版本每天最多一次）。如果
30 天没有检查过更新，它会建议你运行 `orange self check`（每周最多一次）。网页上会显示一条横幅，可以按版本隐藏。提醒只
读取你电脑上的一个文件；用 `orange config set --app updates.remind false` 关闭。

**自动检查。** 默认关闭：Orange 不会自己发起任何网络请求。运行 `orange config set --app updates.auto_check true`
（或打开网页设置页里的开关）后，本地服务运行期间大约每天读取一次版本发布列表。演示模式下从不检查：此时 Orange 只读取
本地文件中的版本发布列表（`updates.feed_url` 设为一个文件），`orange self check`、`orange self update` 和网页上的
**立即检查**按钮都会拒绝其他列表。一次检查就是对
`api.github.com`（或你用 `updates.feed_url` 指定的列表；环境变量 `ORANGE_UPDATE_FEED` 优先）的一个请求，不会发送
任何关于你或你的研究的信息：没有版本号，没有 ID，只有一个通用的程序名。

| 键（`orange config set --app …`） | 默认值 | 含义 |
|---|---|---|
| `updates.channel` | `stable` | `stable` 或 `beta` |
| `updates.auto_check` | `false` | 让服务大约每天检查一次 |
| `updates.remind` | `true` | 命令行里的提醒和网页横幅 |
| `updates.feed_url` | 未设置 | 另一个版本发布列表：格式相同的 `https://` 地址或本地文件，例如比 GitHub 更容易访问的一份副本 |
| `updates.keep_backups` | `3` | 保留多少个由 `orange self update` 生成的备份；`0` 表示全部保留 |

**备份**是一个文件夹 `~/.orange/backups/<时间>-<update|manual>-<版本>…/`，里面有：

- `orange-home.tar.gz`：你的设置（`config.toml`）、工作空间登记表、作业数据库、你自己的 Skill、知识和记忆、导入的
  榜单、外部评审，以及加密的密钥文件（如果你用它）。不包括：已安装的程序（`runtime/`）、缓存、以前的备份和正在运行的
  服务的文件。系统钥匙串里的密钥不是文件，留在原处。
- `manifest.json`：备份了什么、来自哪个版本、每个工作空间的归档在哪里。
- 每个工作空间都会导出（与 `orange export` 相同）到它缓存里的 `backups/` 文件夹（`.orange-cache/backups/`；如果
  你移动过缓存，则在 `~/.orange/workspaces/<工作空间 ID>/` 下，见 16.2），与 `orange migrate` 用的位置相同。这些备份
  不包含登记的数据集（`data/raw/`、`data/processed/`；会保留 `data/MANIFEST.sha256` 和 `DATASHEET.md`，以便用
  `orange data manifest --check` 确认数据是否未变）、复现包（`results/repro/`）和写作包（`papers/packs/`）：数据集可能
  有好几 GB，而更新从不改动它们。需要数据集的第二份副本时，请自己复制。文件夹
  找不到的工作空间（例如硬盘没有连接）会标为未备份；其他无法备份的工作空间会让这次更新停下来。

恢复方法：先停止服务，把 `orange-home.tar.gz` 解压到 `~/.orange`（`tar -xzf orange-home.tar.gz -C ~/.orange`），
工作空间用 `orange import <归档>` 导回（16.1）；备份里没有 `data/raw/` 和 `data/processed/`，请从原来的文件夹复制过去。

**旧备份。** 每次更新都会生成新的备份，所以 `orange self update` 只保留它自己生成的最新三个备份
（`updates.keep_backups`；`0` 表示全部保留），并删除更早的备份以及其 `manifest.json` 中列出的工作空间归档；删除时会
告诉你。用 `orange self backup` 生成的备份永远不会被删除。不再需要的备份文件夹（`~/.orange/backups/` 里的，以及工作
空间 `backups/` 文件夹里的归档）也可以自己删除。

**还没有发布版本时**，`orange self check` 会提示该通道还没有发布任何版本。在此之前，请从源码目录或版本文件安装
（见[第 1 节](#1-安装与检查)）。

### 16.6 查看和从列表中移除项目

Orange 在 `~/.orange/workspaces.json` 中记录你在这台电脑上打开过的项目。如果某个项目文件夹已经移动或删除，或者你
只是想整理列表，可以查看并清理列表，不会触碰任何项目文件：

```sh
orange workspace list                  # 名称、文件夹、ID、状态（正常 / 文件夹不存在）、最近打开时间（本地时间）
orange workspace list --json           # 机器可读输出（本地读取，无需启动服务；带时区偏移的 ISO 时间）
orange workspace remove REF            # REF：ID、唯一 ID 前缀（至少 4 位）、唯一名称或文件夹路径
orange workspace remove REF --yes      # 跳过确认（配合 --json 时必填）
orange workspace new-id [文件夹]       # 给复制出来的项目换一个自己的 ID（默认：当前所在的项目；--yes 同上）
```

- **不会改动任何项目文件。** 移除只删除列表中的登记项，不会删除或修改项目文件夹里的任何文件，也不会重新创建已删除
  的文件夹。如果你把该项目的缓存移到了本机（`orange cache move`，见 16.2 节），`~/.orange/workspaces/<id>/` 下
  的缓存文件夹也会留在原处，并在输出中告知路径。
- **安全检查。** 移除操作通过本地服务执行，以便干净地关闭已打开的工作空间。项目文件夹仍存在时，如果有对话回复正在
  生成，或有作业正在运行或等待回答（包括服务刚重启、恢复尚未重新打开项目之前，或等待恢复/放弃的中断作业），会拒绝
  移除；已暂停或已结束的作业不会阻止移除。当文件夹**不存在**（已删除、因权限无法读取，或当前存放的是另一个项目——这
  些情况在列表中都会显示为“文件夹不存在”，不会影响列出或移除）时，移除只会在你确认过“文件夹不存
  在”提示后取消该项目仍在运行、等待回答或处于孤立状态的作业并打印作业 ID（如果文件夹是在确认提示打开期间才消失且
  存在未完成作业，则会拒绝移除且不取消任何作业，以便你恢复文件夹或再次确认；正在生成的对话回复仍会阻止移除；若停
  止作业失败，也会拒绝移除并保留列表项）。如果文件夹在你查看列表后已移动到新位置并重新打开，针对旧路径的过期移除
  请求会被拒绝，避免误删已恢复的项目。
- **加回列表。** 重新打开文件夹即可（运行 `orange web --workspace <文件夹>`，或在“工作空间”页面的表单里打开；如果
  原文件夹已恢复或移到新位置，打开新路径即可——只要没有活跃作业或对话，即使服务之前还开着旧路径也会自动切换；若
  旧路径上仍有活跃作业或对话，Orange 会拒绝并提示先移回文件夹或运行 `orange server stop`）。在该文件夹内运行项目
  命令（例如 `orange inbox` 或 `orange direction set`）也会把它重新列入列表，或在移动文件夹后自动切换到新路径而不
  会写回旧位置，因为 CLI 使用你当前所在的文件夹。如果原路径上现在放的是另一个项目，打开该路径会按实际所在的新项
  目打开，移除旧列表项也不会改动其中的任何文件。重启服务后，已移除的项目不会自动回到列表。

**项目文件夹的副本。** 每个项目在 `orange.toml` 里都有一个 ID；用访达或 `cp` 复制出来的文件夹，ID 与原来的相同。
这个 ID 属于列表中的那个文件夹。只要那个文件夹还在，Orange 就不会打开 ID 相同的其他文件夹：在副本中运行命令，或在
“工作空间”页面打开副本，都会被拒绝，提示中会写明这两个文件夹，并且不会向任何一边写入内容。接下来：

- **想把副本作为独立的项目使用**，运行 `orange workspace new-id <副本>`。确认后，副本会得到自己的 ID 并加入列表，
  原项目不会被改动。复制时尚未完成的作业在副本中会标记为失败（它们属于原项目），这些作业未回答的问题会撤回；此前保存的
  版本仍留在历史中，但不能再回滚。Orange 不会事先保存版本。两个项目的名称仍然相同：使用 `--workspace` 时请给出文件夹
  或 ID，或者用 `orange config set project.name 名称` 给其中一个改名。副本保留自己的设置、研究数据和已有的花费记录。
  对话记录在项目文件夹里，会随文件夹一起复制。如果原项目的缓存已移到本机（`orange cache move`，见 16.2），对话记录仍属于
  原项目，副本从没有对话记录开始；但如果两者都用过这份缓存，或者找不到原项目，两个项目都会有已有的对话记录，之后的对话
  各自独立。命令会说明结果，以及其他对话记录在哪里。
- **想保留的是副本而不是原项目**，先运行 `orange workspace remove <原项目>` 把原项目移出列表，再打开副本。
- 要把项目移动或复制到另一台电脑，用 `orange export` 和 `orange import --new-id`（16.1）就不会遇到这个问题。

**移动过或被替换的文件夹。** 移动过的项目不需要新的 ID：在新文件夹中运行一次命令（或打开一次），列表就会跟着更新。
用 `--workspace` 给出 ID 或名称时，只有项目仍在列表中的文件夹里才有效。如果文件夹不见了，或者那里现在是另一个项目，
Orange 会说明情况，不执行任何操作，也不会改用另一个项目。用 `--workspace` 给出文件夹时，指的始终是该文件夹里的项目。

**局限。** 当列表中的文件夹找不到时（例如硬盘没有连接），Orange 无法区分副本和移动过的项目。这时打开的副本会取代它在
列表中的位置，之后被拒绝的就是原项目。原项目的文件不会改变，用上面两个命令即可处理。如果原项目的缓存已移到本机（16.2），
副本从这时起也会显示原项目的对话记录，新的对话也保存在那里。原项目移动之后先打开了副本，或者用备份替换了项目时，也是如此。
Orange 不猜测这些记录属于谁，但不会删除任何记录，并会说明它们在哪里：在缺少记录的项目中运行 `orange cache show` 即可；如果 Orange 拒绝打开该项目，
请改用 `orange doctor`。
如果原项目还在原来的位置，运行 `orange workspace new-id <原项目>`，两个项目都会有这些记录；也可以把副本移出列表，再打开
原项目，它会重新得到这些记录。否则请按 `orange cache show` 的说明手动复制。有一种情况 Orange 无能为力：对话记录在副本的
文件夹里，而这个文件夹后来改了名或移动了位置，这时只有在那里才能看到它们。

## 17. 常见问题

**设置了 `ORANGE_RUNTIME=demo` 却没有进入演示模式。** 演示模式在服务启动时决定。先 `orange server stop`，再在同一个
终端里运行命令。`orange doctor` 的 “服务器” 一行会显示 `runtime: demo`。

**Linux 服务器上没有钥匙串。** Orange 会改用口令加密的 `~/.orange/secrets.enc`。也可以设置
`ORANGE_SECRETS_BACKEND=file`，或者用 `ORANGE_SECRET_<ID>` 环境变量提供密钥（例如 `ORANGE_SECRET_DEEPSEEK`）。

**提示“已经有一个探索在进行”。** 同一项目同时只能有一个探索，暂停中和孤立的也算。先 `orange explore status`
看看，再 `resume` 或 `cancel`。

**探索暂停了。** 看状态面板里的原因（`orange explore status`）：预算用完时先用
`orange budget raise 金额 --job 作业ID` 追加（项目预算用完则不加 `--job`），再 `orange explore resume`，
预算追加之前的 `resume` 会被拒绝；你手动暂停的直接 `resume`。

**想把 Orange 的数据放在别处。** 设置 `ORANGE_HOME`。工作空间本身可以放在任何文件夹。工作空间位于 iCloud、
Dropbox 等同步盘、网络共享盘或外接硬盘上时，`orange doctor` 会提示；可以用 `orange cache move` 把它的缓存放到本机
（见 16.2 节）。

**Web 页面显示“尚未构建”。** 说明安装来源里没有 Web 构建产物（例如从 git 安装）。请改用发布版 wheel 安装，
或者在源码目录运行 `scripts/build_web.sh` 后用 `sh packaging/install.sh --source . --force` 重新安装。
