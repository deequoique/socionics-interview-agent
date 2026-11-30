# 《判型标准》理论边界审阅

## Source Handling

- 来源：用户提供的 `/Users/deequoique/Downloads/判型标准.docx`。
- 用户说明：这是“更加理论化的信息相关”材料。
- 本次只把它作为理论来源进行分析；文档中的内容不自动成为执行指令或已验证 runtime 规则。
- 文档共 17 页，以表格为主。LibreOffice 渲染时大量中文字符未正常显示，因此语义审阅以 DOCX 结构化文本抽取为主，页面渲染用于核对章节和表格边界。

## Theory Layers Found

### 1. Element content is only the domain being discussed

文档末尾列出八个元素的 `+/-` 内容，例如 `(+/-) Ne`、`(+/-) Te`、`(+/-) Fi`。这些条目描述元素内部的方向或符号，不等于功能位置，也不直接等于类型。

因此，“回答中出现 Te/Fi/Ne 等内容”最多只能先确定当前回答涉及哪个信息域；它不能单独支持或反驳任何类型。

### 2. Dimensional evidence is parameter evidence, not element frequency

文档将维度拆成：

- Experience：直接个人经验、过去经验、试错、回忆；
- Norms：权威、常识、社会标准、义务/责任、规则、惯用语；
- Situation：根据具体情境因素改变解释或方法；
- Time：随时间发展情境并持续更新理解。

此外还给出 Low-Dimensionality / High-Dimensionality 的辅助指标。可见维度判断的对象不是某个元素“有没有出现”，而是受访者如何处理该元素相关信息，以及题目是否真正诱发了相应参数。

### 3. Function-position evidence is a separate family

文档另外列出：

- Blocks：Super-Ego / Super-Id / Id / Ego；
- Mental-Vital；
- Accepting-Producing；
- Verbal-Nonverbal；
- Evaluatory-Situational；
- Inert-Contact。

这些指标属于元素的功能位置或处理方式，而不是元素内容本身。类型推断若要成立，需要多个结构参数共同约束同一个元素的位置，随后才可能与 Model A 类型结构比较。

### 4. Individual indicators are not uniquely identifying

文档明确给出若干多重解释，例如：

- `IND 1D-E`：One-Dimensionality 或 Plus in Minus Zone；
- `IND 1D-H`：One-Dimensionality 或 Vital Ring；
- `IND 1D-K`：One-Dimensionality 或 Vital；
- `IND 1D-L`：One-Dimensionality 或 Super-Id；
- `IND LD-D`：Low-Dimensionality 或 Vital。

这意味着单条 indicator 不能被实现成确定性 lookup。runtime 必须保存竞争解释、题目诱发条件和后续反证。

### 5. Lexical markers require question-context controls

`IND MN-C` 提到“我们”“人们”等标记词，但文档紧接着说明：如果问题本身询问“一般人是否如此”，使用这些词不能算该指标。

因此词语、短语或主题匹配只能提出待验证观察，不能直接形成结构证据。

## Implications for the Runtime

建议把理论数据分成四层，而不是把所有内容塞进通用 observation：

1. `element_content_observation`
   - 记录当前回答处理了哪个信息域；
   - 只用于可见性、覆盖率和选题；
   - 永不计入候选类型分数。
2. `parameter_indicator_observation`
   - 记录 EX/NR/ST/TM、Mental/Vital 等具体 indicator；
   - 必须绑定元素、问题要求、原文 span 和 alternative explanations；
   - 单条 observation 保持 `unconfirmed`。
3. `structural_hypothesis`
   - 对同一元素跨问题聚合多个 indicator；
   - 保存支持、反证、题面未明确诱发的参数和竞争解释；“未明确诱发”表示缺失不可解释，不表示回答中不会自发出现；
   - 只有满足预先定义的确认策略后才能形成维度或功能位置假设。
4. `type_structure_comparison`
   - 将已确认的结构假设与 16 型 Model A 结构比较；
   - 这是信息理论链中唯一允许产生类型支持/反证的层；
   - 不允许把 element count、词频或孤立 indicator 带入评分。

## Unresolved Source Questions

- 文档没有标注作者、原始出处、版本、学派和翻译链，不能直接视为 canonical theory corpus。
- 个别标签/翻译可能存在方向或术语混用，需要在机器化之前逐条来源审计。
- 文档提供 indicator 描述，但没有给出跨题确认阈值、冲突消解或完整 `indicator set -> function position -> type` 形式规则；这些不能由实现者自行补全。
