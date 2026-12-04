---
name: academic-glossary-zh-en
description: >-
  Compact English–Chinese glossary of CS/AI and computational-engineering terms with one fixed
  Chinese rendering per term, plus rules for first mentions and abbreviations. Use when writing or
  translating research text, cards or reports in Chinese, or when mixing both languages.
  计算机 / 人工智能与计算类工程学科的中英术语对照表，每个术语只用一种固定译法，并附首次出现和缩写的写法规则。用于用中文撰写或翻译研究文本、卡片和报告，或中英混排时。
metadata:
  orange:
    stage: writing
    languages: ["zh"]
    min-version: "0.1.0"
    version: "1"
---

# Academic glossary (English → Chinese)

Consistency matters more than elegance: once a term has a Chinese rendering in a document, keep it.
Use the renderings below unless the target venue's style guide or the user prefers another one; if
so, record the choice and apply it everywhere.

## Usage rules

1. **First mention**: Chinese term followed by the English term (and abbreviation) in full-width
   parentheses, e.g. 检索增强生成（retrieval-augmented generation, RAG）. Afterwards use the Chinese
   term or the abbreviation, consistently.
2. **Keep in English**: model and method names (Transformer, BERT, Adam), dataset and benchmark names,
   code identifiers, units, and terms the field normally leaves untranslated (marked "keep" below).
3. **One meaning, one word**: do not alternate synonyms (for example 鲁棒性 / 稳健性) within one
   document.
4. **Watch the ambiguous pairs**: *inference* (running a trained model) is 推理, but *statistical
   inference* is 统计推断; *reasoning* is also 推理 — disambiguate with 推理能力 or the English term
   when both occur. *Verification* is 验证 and *validation* is 确认 in V&V contexts.
5. Use full-width punctuation in Chinese sentences and half-width punctuation inside formulas, code
   and English quotations.

## AI and machine learning

| English | 中文 |
|---|---|
| ablation study | 消融实验 |
| alignment (of models) | 对齐 |
| attention mechanism | 注意力机制 |
| backpropagation | 反向传播 |
| baseline | 基线 |
| batch normalization | 批归一化 |
| benchmark | 基准 |
| chain-of-thought | 思维链 |
| contrastive learning | 对比学习 |
| convolutional neural network (CNN) | 卷积神经网络 |
| cross-validation | 交叉验证 |
| data augmentation | 数据增强 |
| data leakage | 数据泄漏 |
| diffusion model | 扩散模型 |
| distribution shift | 分布偏移 |
| embedding | 嵌入 |
| few-shot learning | 少样本学习 |
| fine-tuning | 微调 |
| generalization | 泛化 |
| gradient descent | 梯度下降 |
| graph neural network (GNN) | 图神经网络 |
| hallucination | 幻觉 |
| hyperparameter | 超参数 |
| inference (model serving) | 推理 |
| interpretability | 可解释性 |
| knowledge distillation | 知识蒸馏 |
| large language model (LLM) | 大语言模型 |
| loss function | 损失函数 |
| mixture of experts (MoE) | 混合专家模型 |
| out-of-distribution (OOD) | 分布外 |
| overfitting | 过拟合 |
| pre-training | 预训练 |
| prompt | 提示词 |
| quantization | 量化 |
| regularization | 正则化 |
| reinforcement learning | 强化学习 |
| retrieval-augmented generation (RAG) | 检索增强生成 |
| reward model | 奖励模型 |
| robustness | 鲁棒性 |
| self-supervised learning | 自监督学习 |
| token | 词元（token） |
| tokenizer | 分词器 |
| transfer learning | 迁移学习 |
| Transformer | Transformer（keep） |

## Evaluation and statistics

| English | 中文 |
|---|---|
| accuracy | 准确率 |
| precision / recall | 精确率 / 召回率 |
| F1 score | F1 分数 |
| ground truth | 真值 |
| random seed | 随机种子 |
| statistical significance | 统计显著性 |
| p-value | p 值 |
| confidence interval | 置信区间 |
| effect size | 效应量 |
| statistical inference | 统计推断 |
| reproducibility | 可复现性 |
| state of the art (SOTA) | 当前最优（SOTA） |
| negative result | 负结果 |

## Computational engineering

| English | 中文 |
|---|---|
| finite element method (FEM) | 有限元法 |
| finite difference method (FDM) | 有限差分法 |
| finite volume method (FVM) | 有限体积法 |
| partial differential equation (PDE) | 偏微分方程 |
| ordinary differential equation (ODE) | 常微分方程 |
| boundary condition / initial condition | 边界条件 / 初始条件 |
| mesh | 网格 |
| adaptive mesh refinement (AMR) | 自适应网格加密 |
| discretization | 离散化 |
| time step | 时间步长 |
| CFL condition | CFL 条件 |
| convergence | 收敛性 |
| stability | 稳定性 |
| residual | 残差 |
| Jacobian matrix | 雅可比矩阵 |
| stiffness matrix | 刚度矩阵 |
| eigenvalue problem | 特征值问题 |
| solver | 求解器 |
| iterative method | 迭代法 |
| preconditioner | 预条件子 |
| conjugate gradient method | 共轭梯度法 |
| multigrid method | 多重网格法 |
| domain decomposition | 区域分解 |
| computational fluid dynamics (CFD) | 计算流体力学 |
| Navier–Stokes equations | 纳维–斯托克斯方程 |
| turbulence model | 湍流模型 |
| direct numerical simulation (DNS) | 直接数值模拟 |
| large eddy simulation (LES) | 大涡模拟 |
| Reynolds-averaged Navier–Stokes (RANS) | 雷诺平均纳维–斯托克斯方程 |
| constitutive model | 本构模型 |
| fluid–structure interaction (FSI) | 流固耦合 |
| multiphysics coupling | 多物理场耦合 |
| topology optimization | 拓扑优化 |
| inverse problem | 反问题 |
| uncertainty quantification (UQ) | 不确定性量化 |
| surrogate model | 代理模型 |
| reduced-order model (ROM) | 降阶模型 |
| physics-informed neural network (PINN) | 物理信息神经网络 |
| neural operator | 神经算子 |
| verification and validation (V&V) | 验证与确认 |
| high-performance computing (HPC) | 高性能计算 |
| strong / weak scaling | 强扩展性 / 弱扩展性 |

## Research process and publishing

| English | 中文 |
|---|---|
| research question | 研究问题 |
| hypothesis | 假设 |
| falsifiable | 可证伪的 |
| minimum viable experiment (MVE) | 最小可行实验 |
| related work | 相关工作 |
| contribution | 贡献 |
| novelty / significance / feasibility | 新颖性 / 重要性 / 可行性 |
| limitation | 局限性 |
| threat to validity | 效度威胁 |
| preprint | 预印本 |
| peer review | 同行评审 |
| desk rejection | 初审拒稿 |
| rebuttal | 作者回复（rebuttal） |
| camera-ready version | 终稿 |
| venue | 发表渠道 |
| scope (of a venue) | 收稿范围 |
| impact factor | 影响因子 |
