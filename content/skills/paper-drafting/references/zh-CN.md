# 论文撰写（中文说明）

本 Skill 移植自 EvoSkills 的 `paper-writing`（Apache-2.0，上游 commit `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28`），已按 Orange 的规则改写，改动见 `third_party/EvoSkills/CHANGES.md`。

**里程碑**：Orange 的写作流水线（大纲 → 逐节 → LaTeX 编译修错，引用闸门，`orange lint-numbers`）在 M1b 交付（规划 5.11）。在 M1b 之前，本 Skill 不进入模型的 Skill 目录（`disable-model-invocation: true`），只能由人手动打开；缺少的部分按下面最后一条规则处理。

## Orange 规则（优先于正文其他内容）

- **引用闸门**：只能写 `[@citekey]`，且 citekey 必须已在 `library.json` 中并标为“已核验”。绝不凭记忆写参考文献；缺的文献先用文献工具检索并走核验流程，之前先留可见的 `\todo{}`。
- **数字来自账本**：正文里的结果数字一律写成 `\ov{...}`（由 `results/ledger.jsonl` 生成的 `orange-values.tex`），不手写、不手动取整、不估算；`orange lint-numbers` 通过后论文才能进入“可投稿”。
- **论断要有依据**：维护一份论断清单，每个定量或比较性论断都对应账本条目、表或图（按本目录的 `references/claims_grounding.schema.json` 输出 JSON；该契约原样取自 AI-Scientist-v3，Copyright 2026 Sakana AI，Apache-2.0，许可见 `references/AI-Scientist-v3-LICENSE.txt`）。没有依据的论断删掉或弱化，不去辩护。
- **图由代码根据账本生成**并保留溯源，不手改图中的数值。
- **不清楚就提问**：大纲、主论断、目标期刊，以及任何改变论文主张的事项都要你确认（规划 5.11：先确认大纲再逐节写）。需要账本里没有的实验才能支撑的论断，不要写，改为提议实验或向你提问。
- **AI 使用披露**：按目标期刊的 AI 政策（期刊画像的 `ai_policy`）放置披露声明；绝不暗示录用概率。
- **缺少基础设施就如实报告，不要模仿**：证据账本 `results/ledger.jsonl`、`orange-values.tex` 及其 `\ov{}` 宏、`orange lint-numbers` 和编译修错循环在 M1b 交付。工作区里缺其中任何一个，就告诉你缺的是哪一个，并且不写任何结果数字，在原处留可见的 `\todo{number pending: no ledger}`；不自定义替代的 `\ov` 宏或数值文件，也不凭记忆或聊天内容填数字。

## 11 个步骤

1 画方法流程图草图 → 2 设计故事线和“论断—证据”计划（确认大纲）→ 3 写方法 → 4 修改引言和方法 → 5 写实验（只用 `\ov{}`）→ 6 打磨图 → 7 写相关工作（只用已核验文献）→ 8 用 adversarial-self-review 自审 → 9 写摘要和含局限性的结论 → 10 定标题 → 11 反复迭代（每轮都重跑 lint-numbers 和引用闸门）。

## 反直觉写作规则

文字上少说、证据上多给；尽早写出一个有分量的局限；先讲机制再讲指标；一张决定性的图胜过多张普通的图；删掉没有直接证据的漂亮论断；明确声明适用范围；展示一个带诊断的失败案例。

## 局限性与缺陷的区别

局限是任务或设置的边界（类似未来工作），不是技术缺陷。数据泄漏、不公平比较、没有依据的论断，无论指标多高都是缺陷，要修正，不能写成局限。
