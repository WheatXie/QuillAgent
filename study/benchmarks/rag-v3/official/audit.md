# SciFact 检索评测只读 QA 审计

## 范围与结论

按要求只读检查桌面项目的预登记协议、`eval/rag_encode.py`、`rag_rank.py`、`rag_rebuild.py`、`rag_score.py`、baseline 副本、已生成 TREC runs 与 `report.md`。独立 Python 复算只读了归档 SHA、归档中的 train/test qrels 行、保存的名次和 TREC run；没有读 SciFact 文本字段、没有运行模型、没有重建、没有运行 pytest、没有访问外部 85 篇 PDF/合成 query 的其他实验，也没有改仓库。

**总体判定：当前数字和未判优的结论可复核，预登记的训练选权与测试隔离有代码路径支持。** 需要把结论限定为“共享输入候选并集上，在固定最终 top-40 下比较融合后的排序/入选”，因为 treatment 与 baseline 的最终 top-40 集合并不相同。该结果不能被解释成只重排了同一组最终 40 篇。评测也不是生产 RAG 的端到端结果。

| 检查项 | 判定 | 影响 |
| --- | --- | --- |
| 预登记协议和数据资产 hash | 通过 | 数据/模型/tokenizer 与协议记录一致。 |
| train 选权、choice 锁和 test 分母 | 通过 | 0.5 由 train 的 809 query 选出；test 300 query、339 个正例 qrel 全部覆盖。 |
| TREC 与 qrels/保存名次的一致性 | 通过 | 14 个 run 的 hash、qid 数、40 条/题、正例名次均一致。 |
| 主结果统计与判优 | 通过 | 独立复算均值、CI、permutation p、胜平负与报告一致；预登记的胜出门槛未满足。 |
| “同一候选”表达 | 需精确措辞 | pre-fusion union 相同；最终 top-40 文档集合在 300/300 题均不同。Recall@40 增益包含候选选择/列表组成变化。 |
| 对生产路径的外推 | 不支持 | 此 benchmark 在 fusion 后截断 40，生产保留最多 80 的 union，随后 rerank 前 20、soft boost、预算截断。 |
| 可复现冻结 | 当前工作区未完全冻结 | eval 脚本和结果文件目前为 untracked；replay 函数也没有重新校验落盘 TREC 文件。 |

## 预登记、资产与训练选择

- 当前 HEAD 是 `7e78c48e10a70e1cb7c74753406526c6b15b45f0`；该 commit 中的 `eval/datasets/rag-protocol.v1.json` SHA-256 为 `891490f5b56441e7e3d6b3c6fd7f4d5176c385843ef03fffbc5a28609560d3ca`，与训练 choice 和结果记录的 protocol digest 一致。
- 预登记 SciFact archive SHA-256 `536e14446a0ba56ed1398ab1055f39fe852686ecad24a6306c80c490fa8e0165` 与 `/tmp/q34/scifact.zip` 相同；量化 ONNX hash `f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193` 与 tokenizer hash `0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39` 也吻合。这里只核对字节 hash，没有运行或检查模型/文本内容。
- `/tmp/q34/official/corpus.json` 的缓存 manifest 与最终结果中的 manifest 相同，且 `corpus.npy` 的文件 hash 等于 manifest 记录。未对向量做重新编码，所以这证明缓存文件与 manifest 自洽，不是一次独立的模型推理复现。
- 从冻结归档 qrels 只读核出 train 为 **809 qid / 919 个正标注**，test 为 **300 qid / 339 个正标注 / 283 个不同正例文档**。train/test qid 不相交。每条 test qid 都有正 qrel；因此这里没有零正例 query，指标分母可按该 qid 全部正标注计。
- 独立按每个 query 的 binary nDCG@10 重新平均九个训练权重，得到：`0.1…0.9` 分别为 `0.695607, 0.708238, 0.719710, 0.726961, 0.728348, 0.719950, 0.708179, 0.695763, 0.678673`。唯一最高项是 BM25 权重 **0.5**，与 choice 一致。choice 文件 SHA-256 `bae8846855242e8701be0d37a8729e97c931e786fc916690c7fadd7142abb101` 同时匹配 `choice.sha256` 和 test result 的 `choice` 字段。
- 记录的 choice lock 时间为 `2026-12-28T18:23:06.324372Z`，test start 为 `18:23:06.329392Z`；`rag_rebuild.py` 也是先写 choice 与独立 digest、再读 test qrels。代码路径没有用 test qrels 选权；加载公共 query 文本本身不等于读取 test 标注。
- 但是，`eval/rag_encode.py`、`rag_rank.py`、`rag_rebuild.py`、`rag_score.py`、`eval/baselines/rag-choice.json` 和 `rag-scifact.json` 当前均显示为 Git untracked。虽然预登记文件在 HEAD 中，运行实现和正式结果尚未由仓库 commit 固定；`code_start` 字符串、run hashes 和现有本地 hash 有助追溯，但无法替代提交后的源码版本/工作树身份。审核结论应称为“7e78c48 上登记、当前工作区产生的结果”，直到这些 artifact 进入受控快照。

## TREC、qrels 与 rank 复核

- test 的 `bm25.trec`、`dense.trec`、`equal_rrf.trec`、`rrf.trec`、`convex.trec` 五个文件，各为 12,000 行，即 **300 qid × 40 hits**。每个 qid 的 rank 连续 1–40；score 是唯一单调值 `41-rank`，tag 与文件名相符。每份 TREC 文件 SHA-256 与 `rag-scifact.json` 中的 runs 记录一致。
- 对每个 test qid、每个系统，把正 qrel 文档映射回 TREC rank（未找到记 0），300×339 个正标注位置逐项都与 frozen result rows 完全相同。九个训练 TREC 文件各为 **809×40**，文件 hash 与 train choice 记录相符；每题 qrel 正例的实际 rank multiset 与相应权重的训练 grid 一致。
- 根据 `bm25.trec` 与 `dense.trec` 的冻结 rank 独立重建 weighted RRF：`0.3/(60+r_bm25)+0.7/(60+r_dense)`，缺席路没有贡献，同分按 doc ID 升序；其 top-40 完整名次逐题 **300/300** 与 `rrf.trec` 一致。以 0.5/0.5 重建 equal RRF，也逐题 **300/300** 一致。报告里的 TREC 对账最大误差处于浮点舍入量级（训练约 `2.22e-16`，test 约 `1.11e-16`）。
- `report.md` 声明的最终 result hash `a9dca0ebd4f8e55d49b3cf32a8389acd76dfcb37251edaee30a1bfc0ce96bb65` 与文件实际 hash 一致；`eval/baselines/` 下的两份 baseline JSON 与 `/tmp/q34/official/` 副本逐字节相同。
- **限度：** TREC 文件按已确定的最终 rank 编码成 `41-rank`，足够让 TREC/pytrec_eval 稳定地复算 IR 指标；它们不是原始 BM25/E5/fusion 分数。训练 RRF 可以只依 branch ranks 重建；convex treatment 的分数融合依赖各路原始分数与 min-max 归一化，而原始 per-document 分数/查询向量没有保存在所审计结果里。因此本审计能核实 treatment TREC 的 qrels 名次、指标与统计，不能只靠 frozen TREC 独立重做 convex 的分数到排序过程。

## 截断和生产语义：最重要的解释边界

预登记与 `rag_rank.py` 将每个 branch 限为 40，然后对 union 取最终 40；baseline 运行项目 weighted RRF，treatment 在相同的 **fusion 输入 union** 上做逐 query per-branch min-max 后 convex combination。两个融合器收到相同 branch 前 40 的候选并集（最多 80 篇），但不是得到相同的最终 top-40 文档集合。对实际 TREC 逐题比较，RRF 与 convex 的最终 top-40 集合在 **0/300** 题完全相同。换句话说，实验公平地固定了融合前候选输入和输出预算，测到的是“rank aggregation + top-40 入选”效果，不是“固定同一 40 篇只比较内部排列”。

当前 RRF 的权重还造成可证明的候选限制：dense branch rank≤40 的最小单路分是 `0.7/(60+40)=0.007`；BM25-only 候选在 rank≥1 时的最大单路分是 `0.3/(60+1)≈0.004918`。所以 40 篇 dense 候选都严格压过任何 BM25-only 候选，RRF 的 top-40 文档 **集合必然等于 dense top-40 集合**（本次 TREC 逐题验证为 300/300）。词法路仍能抬高同时命中两路的文档名次，但不能把词法独有文档放进最终 40。故 observed Recall@40 从 dense/current RRF 的 `0.883667` 升到 convex 的 `0.925333`，增量 `+0.041667`，包括候选集合换入词法独有证据的效果；不宜写成“同一 40 篇仅重新排序后提高 recall”。

生产路径不在这个相同的最终截断语义下：`SearchRequest` 默认 `expanded_top_k=40`、`rerank_top_n=20`；`hybrid.search()` 融合后保留两路 union（最多 80），可用 reranker 只处理前 20，随后执行 academic soft boost、活跃文档过滤、父块 materialization 和 token budget 截断。benchmark 刻意不跑 cross-encoder，也把融合结果截成 40。当前 top-40 结果说明生产 reranker 的头 20 在该配置下不含 BM25-only 文档；但生产尾部仍保留 union 文档，并可能影响最终预算上下文。该报告和预登记都明确不能单凭此实验改应用默认值；这项边界表述正确。

## 指标与主比较统计

独立复算直接从 300 行 test qrels 对应的存储正例 rank 计算 binary nDCG@10、P@5/10、MRR@10、MAP_cut@10、Recall@10/40 与 Hit/complete。MAP_cut@10 每题除以该题**所有**正 qrel 数（rank>10 或未出现的正例仍在分母）；Recall 同样除以全 qrel 正例数；P@k 除以固定 k。qrel count 为 339 而不是 300，计算按 query 宏平均，未把 query-document 行当独立样本。

| system | nDCG@10 | MAP_cut@10 | MRR@10 | Recall@10 | Recall@40 |
| --- | ---: | ---: | ---: | ---: | ---: |
| BM25 | 0.665331 | 0.622753 | 0.636313 | 0.778833 | 0.865389 |
| E5 | 0.674672 | 0.626132 | 0.642271 | 0.807222 | 0.883667 |
| 等权 RRF | 0.698751 | 0.651346 | 0.664915 | 0.829278 | 0.925333 |
| 当前 RRF | 0.698050 | 0.654645 | 0.667876 | 0.814389 | 0.883667 |
| convex（train 选权 0.5） | 0.714147 | 0.666985 | 0.678897 | 0.843389 | 0.925333 |

唯一预登记主比较为 convex−current weighted RRF 的 query-level nDCG@10 配对差：

- 平均差 `+0.0160973`；45 query 候选胜、221 平、34 负。P@5、P@10、MAP、MRR、Recall 是次要描述指标，未另作显著性声明。
- seed 3401、10,000 次 paired query bootstrap percentile 95% CI：`[-0.002171, 0.034721]`；共享正 qrel 文档形成 247 个连通分量（205 个 singleton、32 个 size-2、9 个 size-3、1 个 size-4），按组件重采样的敏感性区间 `[-0.003554, 0.036937]`。
- 100,000 次双侧 query-wise sign permutation（跳过零差、+1 校正）p=`0.084809`。
- 这个置换检验的交换单位是 query，未按共享正例文档形成的组件置换；因此 p 值是 query-level 检验，组件相关性只由上面的 cluster bootstrap CI 做敏感性检验。两种 CI 都跨 0，query-level p 也大于 0.05，故该限定不改变当前“不能宣布胜出”的判定。
- Recall@40 差 `+0.041667`，符合“不可下降”的附加判据；但主均值 CI 两种都跨 0 且 p>0.05。故预登记的判优条件未满足。报告以“未达到预登记优胜标准、保留默认值”结论收束是恰当的。最好将 `+0.0161` 明确称为**观察到的点估计差**，不要在摘要里单独概括成已证实提升。

统计解释仅条件于这个公开 BEIR SciFact split/corpus/qrels。cluster CI 是合适的 query bootstrap 敏感性补充；它不消除 qrels 覆盖不足，也不外推到新 corpus。由于官方 BEIR `test` 实为 SciFact public dev，避免反复根据该 split 改方法的原则是必要的；此次代码顺序显示选权仅用 train，test 一次确认。

## 需要收尾的审计事项

1. **提交/固定工作区 artifact。** 预登记 protocol 已 commit，但 `rag_*.py` 和两份 baseline JSON untracked，当前无法从 Git commit 直接定位用于生成结果的精确源码。若需要长期可复现，应把本次被审查的源码/结果/报告纳入受控 commit，并记录 source tree 或脚本 hash；本只读任务没有代为修改。
2. **区分 candidate union 与最终候选列表。** 对外摘要用“同一 fusion 输入 union、同样 top-40 预算”表述；不要写“同一最终 40 篇的纯排序实验”。报告中保留“RRF top-40 集合等于 dense”这条解释，并说明 Recall@40 的增加来自最终选择集合改变。
3. **让离线 replay 覆盖 TREC 文件。** 现有 `rag_score.replay()` 读取 choice/test JSON 的 rows、重算 selection 和指标，但不重新打开 `.trec` 文件来校验其 run hash/positive ranks；也没有独立固定 convex 原始分数。当前 14 个 run 已由本 QA 单独校验通过，故不是本次结果矛盾；这是后续让复算更强的缺口。
4. **不要把当前 top-40 benchmark 当 production RAG release gate。** 这里没有测 production full union tail、reranker、soft boost、parent expansion、token-budget 结果或 answer faithfulness。预登记明确不据此改 defaults，这个限定应随结果保留。

**结论：** 数值、qrels 分母、训练权重锁、TREC/run hashes 和主统计判据一致；结果支持“convex 的点估计更高、但不足以按预登记标准宣布胜出”。可以把这份报告作为只读审阅依据，但需在表述中强调 final top-40 set 不同、production pipeline 未被评测，以及 eval/result artifact 尚未纳入 Git 快照。
