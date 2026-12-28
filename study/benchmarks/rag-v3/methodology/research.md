# 研究附录　怎样让检索评测值得相信

## 对“今天挑 A，明天挑 B”的回答

两个不同日期各挑一批题，再比较两个系统，分数差可能来自题目难度、领域占比、文档来源或检索器变化。可信度来自一套事先固定的规则。评测对象、语料版本、问题 ID、金标、主指标、截断位置和统计方法都先锁定，A 与 B 在同一批问题上配对运行，自建 PDF 题集按源论文拆分，避免同篇文章的近义题跨组。公开集沿用官方拆分，并另查共享论文对统计区间的影响。每个分数还要带上分母、样本规模、区间和失败切片。这样别人才能重复实验，也能判断差异对应哪类任务。

Google、OpenAI 和学术研究分别贡献了不同层次的依据。

| 来源 | 可借鉴的部分 | 适用边界 |
| --- | --- | --- |
| Google Cloud 与 ADK | grounding、事实支持、工具使用、最终回答、执行轨迹和延迟可以分维度报告 | 平台指标描述 Gemini 或 ADK 能测什么，没有 Folio 的质量门槛 |
| OpenAI Evals 指南与 Agent Evals | 样本要贴近真实任务，保存失败例，改动前后复用同一测试记录，并检查回答及关键中间动作 | 文档中的数字是示例，工作流建议也不给跨产品统一分数或显著性保证 |
| BEIR、SciFact、RAGChecker 与 ALCE 论文 | 检索排序、claim 级证据覆盖、回答事实和引用支持需要分开评价 | 各自覆盖特定数据和标注任务，不能单独认证本地 PDF 抽取、完整 RAG 或跨语言能力 |
| TREC 与统计研究 | 规定排序指标分母，并提供配对检验、重采样和多重比较方法 | 具体 qrels、独立性假设与业务重要性仍由本地研究设计决定 |

Google 的产品文档是评估维度的出处，OpenAI 文档侧重持续评测工作流，论文和评测器给出可复算的定义。三类材料都没有替本地决定风险阈值、测试题覆盖或可接受退步幅度。OpenAI 文档中的 context recall 与 context precision 数值是示例目标，不宜直接当作行业门槛。

## 唯一主对照与本地取舍

此次研究只设一组主对照，比较现行 0.3/0.7 加权 RRF 与归一化分数加权。两路分别为 BM25 与 E5，RRF 公式写作 S_RRF(d)=0.3/(60+r_BM25(d))+0.7/(60+r_E5(d))，r 从 1 开始。原始 RRF 论文使用各路倒数排名求和，常数 60 来自其 pilot 并在后续验证中固定。0.3/0.7 是本地 rank 权重，论文没有证明它适合 SciFact。

另一侧先用固定规则把两路检索分数映到可比较尺度，再按一个权重组合。归一化方式、每路候选深度、缺失文档贡献、去重、并列排序和最终截断都需要写进协议。权重只从训练 split 选择，测试 split 不参与选择。BM25 单路、E5 单路、未加权 RRF 或其他融合只作诊断，不能升格成另一条主比较。这样的限制避免看完多个配置后只挑最好的一组。

BEIR SciFact 可作为公开 IR 参照。论文统一使用 nDCG@10 来比较任务间排序，本地把 nDCG@10 预注册为唯一主指标，按 query 等权宏平均。Recall@40 只在最终候选列表确实最多 40 篇时有解释力，MRR@10、MAP@10 与 P@5/P@10 作为次指标。BEIR 论文展示的 BM25 设置与分数不能代替项目自己的 BM25 索引，分词、字段、参数、模型和检索深度一变，基线也随之改变。

SciFact 的 BEIR test 有 300 个 query、5,183 篇文档、339 条正相关 qrel，平均每题约 1.13 条已标注相关文档。它映射到 SciFact 原任务的公开 dev 分支，原作者的隐藏 test 标签并未公开。BEIR train 有 809 个带 qrel 的 query，可用于训练期选权重。对公开 test 反复试权重会把保留集逐渐变成开发集，若它此前已被多次查看，后续结果只能描述为探索性，正式确认需要新建按论文隔离的保留集。

## 分母、样本和聚类

指标名字相似，分母不同。P@10 是前十条里的正相关数除以 10，列表不足十条也按缺位为不相关补足。Recall@10 的分母是该题全部已标注正例。MAP@10 对每个命中的正例计算截至其排名的 precision，把这些值相加，再除以 qrels 中该题的全部正例数，包括没有召回的正例和排在第十名后的正例。nDCG@10 则把实际前十名的折损累计增益与理想排序相比。所有指标要先逐 query 计算，再按固定 query 集宏平均。

339 是 query-document 标注行数，不是 query 数。全部 qrel 都是正例，没出现在 qrels 的文档不代表专家确认它无关。于是 Recall 反映的是找回已标注证据，P、MAP 和 nDCG 也受 qrels 覆盖范围影响。每个系统必须覆盖相同的 300 个 qid，空结果要保留并计零，不能被评测器悄悄从分母里删去。

A 与 B 应在同一 qid 上配对。连续排序指标可对同一批 query 成对重采样，报告差值区间，二元通过/失败可用 exact McNemar 检验。统计显著性还要和实际差异一起报告。若一次试很多权重、指标或 cutoff，显著性会被挑选放大，主指标在看测试结果前确定，其余作为描述性诊断，多配置声明则预先定义比较家族并做校正。

query 之间可能共用同一篇相关论文。普通 query bootstrap 只描述这批 query 的抽样波动，不能代表换一批论文后的不确定性。数据冻结前统计共享相关文档数，查看 query 与 paper 的连接簇，按源论文或连接簇作敏感性分析。簇太少时区间也不可靠，跨语料结论需要另找独立 corpus 验证。这次 300 道确认题一共涉及 283 篇已标相关论文。把共享正例的题连起来得到 247 组。按组重采样的差值区间仍跨零。置换检验按题交换，存在题间相关性时要结合分组区间一起看。

结果还应按处理链分层。PDF 文本识别可用 CER/WER 对照标准参考文本，表格、公式和双栏阅读顺序另测结构与顺序。检索层看必需 claim 是否进入候选集，生成层检查原子事实的 precision、recall 与矛盾，引用层检查每个陈述是否由所引证据完整支持。无证据题要看误答和拒答，可答题要看误拒。终态和工具轨迹适用于带副作用的 agent。每项失败都能回到 OCR、召回、压缩、生成或引用环节，单个回答分无法区分这些来源。

确定性工程测试与真实模型评测也要分开。固定 fixture 能验证页码、chunk ID、引用坐标和去重逻辑，不能证明答案质量。真实模型实验要记录模型版本、提示词、语料和索引 hash、参数、judge 与调用成本。冻结 trace 的重算只验证评分器，不代表模型重新生成。成本与延迟放在质量达到门槛后比较，缺失的 usage metadata 记未知，不能补成零。

## 分层能回答“改善在哪里”

总体均值可能被常见题型主导。分层计划可覆盖 answerable 与不可回答、单证据与多证据、相关文档数量、短摘要与长文、数字答案、公式表格、扫描页、双栏阅读顺序、图表页以及语言。每层记录 query 数、来源论文簇数、有效 qrel 数、缺失数、均值和区间。稀有高风险层可预先多取样，但汇总时仍显示真实分母，宏平均和按业务占比加权的结果分开。

拆分单位应贴合重复来源。若同一论文改写成多个问题，按 question 随机拆分会让相近证据同时进入训练和测试。先按论文分组，再在每组内安排题型与难度，公开 split 上的指标只解释为条件于该 corpus 和 qrels 的表现。零样本检索描述也不等于训练文本完全没有重合。multilingual-e5-small 模型卡列出 S2ORC 训练数据，不能据此断言 SciFact 已污染，也不能排除具体论文文本曾进入预训练。该 benchmark 全英语，不能证明其他语言的 OCR 或检索质量。

## 本地数据审查能支持什么

Neon 数据含 48 道模型生成题，覆盖八个领域，每域 2 条 D 和 4 条 H。D 与 H 的来源论文不相交。48 条引用均逐字命中各自片段和唯一原页，题目、答案由页面内容支持，两处引用窗口因抽取噪声缩短。复核没有改题或答案。

本次复核仅由模型完成，未经过领域专家金标认证。gold 原为草稿，数据没有裁定同义答案与数值容差，因此不能声称标准答案排他。每域只有六篇论文，题型集中在短片段事实检索，它不能代表广泛专业知识、多跳推理、矛盾来源处理或模型总体排名。

六个 PDF 页因归一化文本长度未超过 80 字符而被提取规则筛除。两页只有页码或附录标题，四页主要是图表或流程图。正文检索不需要 OCR，若图内标签属于目标证据，才需额外 OCR 或图表解析。页面初次抽取所用项目 backend 环境为 PyMuPDF 2.1，按这一版本和原规则可精确复现 2,220/2,220 页文本以及 48 个证据页。PyMuPDF 1.26.7 复核时曾有 57 页文本差异，说明环境版本应与数据 hash 一起记录。全体论文 PDF 字节指纹与页数均已核对。

## 直接来源与适用边界

以下链接均直达原始文档、论文、数据注册表或评测器。每条后面的限制说明界定了它能支撑的结论。

### Google 与 OpenAI

- [Google Cloud 评测指标](https://docs.cloud.google.com/gemini/platform/models/evaluation/define-metrics) 支持 grounding、hallucination 与工具使用等分类，限制是服务定义不给 Folio 门槛。
- [Google ADK 评测准则](https://github.com/google/adk-docs/blob/main/docs/evaluate/criteria.md) 支持轨迹、工具和耗时评测，限制是 judge 与 SDK 行为依版本配置变化。
- [OpenAI Evals 最佳实践](https://developers.openai.com/api/docs/guides/evaluation-best-practices) 支持任务化样本、持续回归与 judge 校准，限制是页面中的数字仅为示例目标。
- [OpenAI Agent Evals](https://developers.openai.com/api/docs/guides/agent-evals) 支持从 trace failure 建立重复测试，限制是工作流指南没有跨产品标准分。

### RAG 与评测方法论文

- [BEIR arXiv 论文](https://arxiv.org/abs/2104.08663) 和 [BEIR OpenReview 论文页](https://openreview.net/pdf?id=wCu6T5xFjeJ) 支持异质 IR 基准与 nDCG@10 选择，限制是论文系统配置不等同于本地索引。
- [RAGChecker 论文](https://papers.neurips.cc/paper_files/paper/2024/file/27245589131d17368cccdfa990cbf16e-Paper-Datasets_and_Benchmarks_Track.pdf) 支持 claim 级诊断，限制是 claim extraction 与 entailment judge 有误差。
- [RAGChecker 作者代码](https://github.com/amazon-science/RAGChecker) 支持实现和输入流程，限制是 checker 与依赖版本仍影响分数。
- [ALCE 论文](https://aclanthology.org/2023.emnlp-main.398.pdf) 支持引用 precision/recall 研究，限制是 NLI 检查器会漏判部分支持。
- [Ragas 指标目录](https://docs.ragas.io/en/latest/concepts/metrics/available_metrics/) 支持 RAG 与 agent 的候选指标，限制是版本变化且不给上线门槛。
- [OCR-D 评测规格](https://github.com/OCR-D/spec/blob/master/ocrd_eval.md) 支持 CER/WER 口径，限制是字符准确率不覆盖版面语义和阅读顺序。
- [statsmodels McNemar 文档](https://www.statsmodels.org/stable/generated/statsmodels.stats.contingency_tables.mcnemar.html) 支持配对二元结果检验，限制是不适用于连续排序分数。
- [数据污染研究](https://aclanthology.org/2024.naacl-long.482/) 支持公开 benchmark 的污染审查动机，限制是不能证明 Folio 已污染。
- [τ-bench 论文](https://arxiv.org/abs/2406.12045) 支持检查工具任务最终状态，限制是零售和航空模拟任务与论文助手不同。
- [Koehn 配对 bootstrap 论文](https://aclanthology.org/W04-3250.pdf) 支持同一测试样本上比较系统差值，限制是研究对象为 MT 与 BLEU。

### BEIR、SciFact 与 TREC 原始出处

- [BEIR 官方 README](https://github.com/beir-cellar/beir/blob/main/README.md) 支持数据加载和检索评测示例，限制是 main 分支会变化，复现时需固定版本。
- [BEIR EvaluateRetrieval 源码](https://github.com/beir-cellar/beir/blob/main/beir/retrieval/evaluation.py) 与 [原始 evaluator 文件](https://raw.githubusercontent.com/beir-cellar/beir/main/beir/retrieval/evaluation.py) 支持指标调用，限制是版本和 qid 覆盖会影响宏平均。
- [BEIR 自定义指标源码](https://raw.githubusercontent.com/beir-cellar/beir/main/beir/retrieval/custom_metrics.py) 支持 MRR 与 Recall capped 定义，限制是其 MRR cutoff 语义不代表所有工具。
- [BEIR 数据加载器](https://raw.githubusercontent.com/beir-cellar/beir/main/beir/datasets/data_loader.py) 支持 corpus、query 与 qrels 结构，限制是 loader 不验证语料 provenance。
- [SciFact BEIR 数据卡](https://huggingface.co/datasets/BeIR/scifact/blob/main/README.md) 支持公开数据统计与 hash，限制是四舍五入统计不证明 qrels 完整。
- [UKP BEIR 官方归档目录](https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/) 支持 zip 文件清单，限制是目录大小不构成下载文件 hash 复验。
- [ir_datasets BEIR 注册表](https://ir-datasets.com/beir.html) 支持 split 对应关系，限制是注册表不能代表原 SciFact 隐藏 test 标签。
- [SciFact 作者仓库](https://github.com/allenai/scifact) 支持原始数据拆分说明，限制是 SciFact 与 BEIR 的 split 命名不同。
- [SciFact 原论文](https://arxiv.org/abs/2004.14974) 支持科学 claim 验证任务背景，限制是完整任务含 stance 与 rationale，BEIR 只测检索。
- [NIST trec_eval README](https://github.com/usnistgov/trec_eval/blob/main/README) 与 [原始 README](https://raw.githubusercontent.com/usnistgov/trec_eval/main/README) 支持 qrels/run 复算，限制是缺失 query 处理取决于参数。
- [MAP cutoff 源码](https://raw.githubusercontent.com/usnistgov/trec_eval/main/m_map_cut.c) 定义 MAP@k 分母，限制是 qrels 与 run 必须对应同一 query 和文档集。
- [nDCG cutoff 源码](https://raw.githubusercontent.com/usnistgov/trec_eval/main/m_ndcg_cut.c) 定义增益与截断，限制是 relevance mapping 会改变结果。
- [reciprocal rank 源码](https://raw.githubusercontent.com/usnistgov/trec_eval/main/m_recip_rank.c) 定义首个相关项倒数，限制是未截断 RR 不等于 BEIR MRR@k。
- [Recall 源码](https://raw.githubusercontent.com/usnistgov/trec_eval/main/m_recall.c) 支持 qrels 正例分母，限制是 qrels 不完整会限制解释。
- [P@k 源码](https://raw.githubusercontent.com/usnistgov/trec_eval/main/m_P.c) 支持固定 k 分母，限制是未标注文档不能证明真实不相关。
- [TREC 排序与 tie 源码](https://raw.githubusercontent.com/usnistgov/trec_eval/main/form_res_rels.c) 支持同分排序细节，限制是其他 evaluator 可能有不同 tie rule。
- [ir_measures 指标表](https://ir-measur.es/en/latest/measures.html) 支持参数化 measure 名称，限制是 backend 决定实际行为。
- [ir_measures 入门](https://github.com/terrierteam/ir_measures/blob/main/docs/getting-started.rst) 支持 qrels/run 接口，限制是后端和版本仍需固定。
- [NIST TREC 2021 总览](https://trec.nist.gov/pubs/trec30/papers/Overview-2021.pdf) 支持 topic 宏平均背景，限制是 TREC 约定不等于 BEIR wrapper 的全部语义。
- [IR 显著性检验比较](https://maroo.cs.umass.edu/pdf/IR-591.pdf) 支持配对检验与 bootstrap 研究，限制是历史 TREC 结果不证明 SciFact 假设。
- [IR 重复抽样研究](https://pmc.ncbi.nlm.nih.gov/articles/PMC5997300/) 支持分开讨论 topic 与 document 分区，限制是不能直接当 SciFact 的现成 cluster bootstrap。
- [多系统 IR 检验研究](https://arxiv.org/abs/2501.03930) 支持多重比较风险，限制是校正方案仍需按本次比较家族预登记。
- [multilingual-e5-small 模型卡](https://huggingface.co/intfloat/multilingual-e5-small) 支持前缀、512 token 示例和 S2ORC 训练来源，限制是无法证明本地 ONNX 版本或具体污染。
- [RRF 原论文](https://cormack.uwaterloo.ca/cormack/cormacksigir09-rrf.pdf) 支持倒数排名公式与 k=60 的历史选择，限制是不证明 0.3/0.7 对本地最优。

## 结论边界

可信评测依靠稳定问题集、同题配对、透明分母和能复查的来源，不靠每天换题后比较两个孤立数字。BEIR 可以支持冻结检索器在公开 SciFact qrels 上的排序结论，本地 0.3/0.7 RRF 与训练期选权的归一化分数融合，属于单一预登记对照。Neon 的 48 条样本支持数据审查和原文定位检查，尚不足以充当专家金标基准。跨论文泛化、完整回答忠实度和行业上线门槛，都需要另行构建有代表性、按来源隔离并经过裁定的样本。
