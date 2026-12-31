"""Hand-written ideas (title, hypothesis) and the same ideas in other words, for the wording check of ideas the
user archived (EXPLORE-PIPELINE §2.4). They are not real cards: what they show is how far apart the two kinds of pairs are."""

Idea = tuple[str, str]

#: direction → ideas, each as (original, lightly reworded, in completely different words)
CHINESE: dict[str, list[tuple[Idea, Idea, Idea]]] = {
    "active learning": [
        (
            ("长尾实体查询下的池式主动学习", "当超过30%的查询涉及尾部实体时，不确定性采样相对随机采样的优势会消失。"),
            ("面向长尾实体查询的池式主动学习失效分析", "若尾部实体查询占比高于30%，不确定性采样不再优于随机采样。"),
            ("主动学习在尾部实体上为何失灵", "查询里尾部实体一多（三成以上），挑最不确定的样本就不比随机挑更好。"),
        ),
        (
            ("主动学习中标注者分歧作为停止信号", "当连续两轮标注者间一致性不再上升时停止标注，F1损失不超过1个百分点。"),
            ("以标注者分歧为主动学习停止准则", "若标注者一致性连续两轮不再提高即停止标注，F1下降不超过1个百分点。"),
            ("用标注者意见不一致来决定何时停止主动学习", "一致性两轮没有上升就停，最终F1最多低1个点。"),
        ),
        (
            ("批量主动学习的多样性约束与命名实体识别", "加入聚类多样性约束后，批大小为100时标注量可减少20%。"),
            ("命名实体识别批量主动学习中的多样性约束", "批大小为100时，聚类多样性约束可使所需标注量降低20%。"),
            ("让一批样本彼此不同能省多少标注", "先聚类再挑样本，每批100条时达到同样F1少标五分之一。"),
        ),
        (
            ("大模型预标注对主动学习采样偏差的影响", "使用大模型预标注后，主动学习选出的样本中错误标签比例高于随机采样。"),
            ("大语言模型预标注如何影响主动学习的采样偏差", "在大模型预标注条件下，主动学习所选样本的错误标签比例高于随机采样所选样本。"),
            ("预标注错误会集中在主动学习挑出的样本里", "大模型先标一遍时，被主动学习选中的样本比随机样本错得更多。"),
        ),
        (
            ("跨领域迁移下主动学习的冷启动策略", "用源领域模型的不确定性做冷启动，前200条标注的收益高于随机冷启动。"),
            ("跨领域主动学习冷启动：利用源领域模型不确定性", "以源领域模型不确定性冷启动时，前200条标注带来的收益高于随机冷启动。"),
            ("换领域时第一批样本该怎么选", "先用旧领域模型挑最没把握的样本，前200条比随机起步更有用。"),
        ),
    ],
    "physics-informed networks": [
        (
            ("用物理信息神经网络加速裂纹扩展的相场模拟", "在相同误差下，自适应采样的PINN求解相场断裂方程的时间不超过有限元的一半。"),
            ("自适应采样PINN加速相场断裂模拟", "自适应采样的PINN在误差相同时，求解相场断裂方程的耗时可降到有限元的一半以下。"),
            ("裂纹扩展模拟能否用神经网络提速一倍", "采样点随裂尖移动的PINN，在精度不变时比有限元快两倍以上。"),
        ),
        (
            ("PINN损失权重的自动平衡与刚性方程", "基于梯度范数的权重平衡能使刚性常微分方程的求解误差降低一个数量级。"),
            ("面向刚性方程的PINN损失权重自动平衡", "采用梯度范数平衡损失权重后，刚性常微分方程的求解误差可下降一个数量级。"),
            ("刚性问题里PINN各项损失该怎么加权", "按梯度大小自动调权重，刚性ODE的误差能小十倍。"),
        ),
        (
            ("算子学习替代有限元的边界条件泛化", "训练时只见过狄利克雷边界的DeepONet在诺伊曼边界上误差会增大五倍以上。"),
            ("DeepONet替代有限元时对边界条件的泛化能力", "只在狄利克雷边界上训练的DeepONet，用于诺伊曼边界时误差增大超过五倍。"),
            ("换一种边界条件，算子网络还准吗", "没见过诺伊曼边界的DeepONet，误差是原来的五倍还多。"),
        ),
        (
            ("区域分解PINN的界面条件误差传播", "界面通量不连续是多区域PINN误差的主要来源，约束通量后总误差可减半。"),
            ("多区域PINN中界面条件误差的传播", "多区域PINN的误差主要来自界面通量不连续，加入通量约束可使总误差减半。"),
            ("分区求解时误差从哪里来", "把区域拆开训练，问题主要出在交界处的通量，约束住它误差就少一半。"),
        ),
        (
            ("含噪观测下PINN反问题的参数可辨识性", "观测噪声超过5%时，PINN反演的扩散系数置信区间不再包含真值。"),
            ("噪声观测条件下PINN反演参数的可辨识性研究", "当观测噪声高于5%，PINN反演得到的扩散系数置信区间不再覆盖真值。"),
            ("数据有噪声时还能反推出扩散系数吗", "噪声大于百分之五以后，PINN给出的区间就罩不住真实参数。"),
        ),
    ],
    "retrieval-augmented generation": [
        (
            ("检索增强生成中段落顺序对答案的影响", "把最相关段落放在末尾时，长上下文模型的准确率高于放在开头。"),
            ("段落顺序如何影响检索增强生成的答案", "长上下文模型在最相关段落位于末尾时，准确率高于其位于开头时。"),
            ("最有用的那段放前面还是放后面", "对长上下文模型，放最后比放最前答得更准。"),
        ),
        (
            ("检索增强生成的拒答校准", "用检索得分方差作为拒答信号，可在覆盖率80%时把错误回答减少三分之一。"),
            ("基于检索得分方差的检索增强生成拒答校准", "以检索得分方差触发拒答，覆盖率为80%时错误回答可减少三分之一。"),
            ("什么时候该让模型说不知道", "各段得分差别很大时就拒答，保留八成问题，错答少三分之一。"),
        ),
        (
            ("多跳问答中检索查询的分解粒度", "每个子问题只含一个关系时，多跳检索的召回率最高。"),
            ("多跳问答检索查询分解粒度的影响", "当子问题仅包含一个关系时，多跳检索召回率达到最高。"),
            ("复杂问题要拆到多细再去检索", "一次只问一个关系，找全所需段落的比例最大。"),
        ),
        (
            ("检索库中的过时文档与答案时效性", "检索库含20%过时文档时，模型引用旧事实的比例超过40%。"),
            ("过时文档对检索增强生成时效性的影响", "当检索库中有20%的文档过时，模型引用旧事实的比例高于40%。"),
            ("旧文档会把答案带偏多少", "库里五分之一是旧资料，就有四成以上的回答在说旧事。"),
        ),
        (
            ("中文检索增强生成的分块长度", "按语义边界分块时，256字分块的答案准确率高于512字固定分块。"),
            ("中文RAG中分块长度的选择", "采用语义边界分块，256字分块的答案准确率高于固定512字分块。"),
            ("中文资料切多长最合适", "按意思切成256字左右，比固定512字答得更准。"),
        ),
    ],
}

#: ideas of one direction, each as (original, lightly reworded)
ENGLISH: list[tuple[Idea, Idea]] = [
    (
        (
            "Pool-based active learning under long-tail entity queries",
            "Uncertainty sampling loses its advantage over random sampling when more than 30% of the queries concern tail entities.",
        ),
        (
            "Active learning with pools for long-tail entity queries",
            "When over 30% of queries concern tail entities, uncertainty sampling no longer beats random sampling.",
        ),
    ),
    (
        (
            "Annotator disagreement as a stopping signal in active learning",
            "Stopping when annotator agreement has not risen for two rounds loses at most one point of F1.",
        ),
        (
            "Stopping active learning by annotator disagreement",
            "If annotator agreement does not rise for two rounds, stopping costs no more than one F1 point.",
        ),
    ),
    (
        (
            "Diversity constraints in batch active learning for named entity recognition",
            "A clustering constraint cuts the labels needed by 20% at a batch size of 100.",
        ),
        (
            "Batch active learning with diversity constraints for named entity recognition",
            "At batch size 100, clustering-based diversity reduces the required labels by 20%.",
        ),
    ),
    (
        (
            "How LLM pre-annotation biases active learning",
            "With LLM pre-annotation, samples chosen by active learning carry more wrong labels than random samples.",
        ),
        (
            "Sampling bias of active learning under LLM pre-annotation",
            "Active learning picks samples with more wrong labels than random sampling once an LLM pre-annotates the pool.",
        ),
    ),
    (
        (
            "Cold start of active learning under domain transfer",
            "Starting from the source model's uncertainty gains more in the first 200 labels than a random start.",
        ),
        (
            "Source-model uncertainty as a cold start for cross-domain active learning",
            "The first 200 labels bring more when chosen by the source model's uncertainty than at random.",
        ),
    ),
]
