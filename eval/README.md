# 评测、统一回归入口与基线指引

本仓库使用根入口 `./scripts/qa` 统一调度 **快速逻辑回归**、**白名单离线质量评测**、**付费项目预算预览与门禁** 以及 **历史基线同口径对比**；所有原有单脚本命令保持兼容。

## 在线评测节奏

- 一次只开一个在线模型任务，包括出题、作答、评审与委派。前一个结束后至少休息一分钟，再发下一次。离线回放优先。
- 收到限流、熔断或连接失败就停止当前批次。记录返回状态、时间与建议等待期，不保存密钥或账号信息。按服务提示冷却，恢复后只先做一个小样本。禁止轮换模型或账号连续重试。
- Gemini 明确提示额度耗尽时等待四小时。未完成的轮次标为缺失，不得作为错误回答或零成本样本计分。

## 快速上手（实际可运行示例）

```bash
# 0. 无参数查看帮助与完整清单（无副作用）
./scripts/qa
./scripts/qa list --json

# 1. 仅预览计划、确切命令、缺项与预算（不写文件、不启子进程）
./scripts/qa plan retrieval citation
./scripts/qa plan --eval memory-check --eval compression --json

# 2. 按模块运行快速逻辑回归（单次 pytest + 单次 node --test，临时库隔离且禁读 .env）
./scripts/qa run compression
./scripts/qa run retrieval citation

# 3. 运行白名单离线质量评测（0 新增模型 token，产物写入独立目录，不覆盖历史报告）
./scripts/qa run --eval memory-check --eval numeric-check --eval team-contrast --eval annotation
./scripts/qa run --eval compression --eval rank-replay   # 若缺少本机 context 快照会诚实标明跳过

# 4. 预算预览与启动前拒绝（付费/在线脚本无硬限，仅预览、禁止直接执行）
./scripts/qa plan --paid live:agent-holdout --json
./scripts/qa run --paid live:agent-holdout --max-tokens 100000 --allow-paid   # 启动前拒绝，返回非零

# 5. 查看历史脱敏基线与同口径对比最新报告
./scripts/qa history
./scripts/qa history memory-arena-blind
./scripts/qa compare                    # 默认读取 eval/report/qa/ 下最新一次 summary.json
./scripts/qa compare --json

# 6. 静态门禁、前端构建与全量逻辑回归
./scripts/qa run --check                # 独立运行 scripts/check.sh
./scripts/qa run --build                # 独立运行 pnpm --dir frontend build
./scripts/qa run --full                 # 全量逻辑回归（自动发现新增 test_*.py 与 *.test.mjs）
./scripts/qa run retrieval --pg-url postgresql+asyncpg://quill:quill@127.0.0.1:5432/quill_test_tmp
```

## 隔离、预算与归档约束

- **隔离**：`./scripts/qa` 每次运行都会创建临时 `QUILL_DATA_DIR`、临时 SQLite 库，并通过 `QUILL_QA_NO_DOTENV=1` 禁用 `dotenv.load_dotenv`（不读仓库 `.env`），同时清除常见外部 API 密钥变量；不传 `--pg-url` 或一次性 PG 服务不可达时，PostgreSQL 集成用例诚实标明跳过。
- **预算优先**：所有默认、全量与离线评测的新增模型 token 恒为 `0`。报告严格区分 **历史参考用量**、**离线回放估算** 与 **本次新增模型 token**，且明确提示本地 token 统计不等于厂商账单费用。现有未实现硬熔断的 live 脚本（`live:*`）仅提供预算预览与未知项说明，在启动子进程前直接拒绝。
- **持久化报告**：每次执行在 `eval/report/qa/<UTC时间>-<git短哈希>-<id>/`（已由 `.gitignore` 忽略）输出 `summary.json`、`summary.md`、`logs/` 与独立 `artifacts/`，即使失败也会保留报告并以非零码退出。
- **历史基线归档**：脱敏小型基线位于 `eval/baselines/history.v1.json`（纳入 Git），记录典型前后数值、退步/权衡、单位、样本分母、范围/数据版本、方向与来源。`compare` 仅在 `comparability_key`、单位与分母完全一致时计算差值，禁止跨口径算涨幅。

---

## 评测数据集（v1 / v2）

- `eval/datasets/chunking-pilot.v1.json`：8 篇论文、10 题，作为 Stage 1/2/3 基线回归集保留不变。
- `eval/datasets/research-benchmark.v2.json`：9 篇融合论文（新增 `attention-is-all-you-need`）、24 题，沿用 4 层解耦 schema（`corpus` / `projects` / `evidence` / `questions`）：
  - `split: "dev"`（10 题）：继承 v1 全部 10 题；
  - `split: "holdout"`（14 题）：4 题 `cross_paper` + 4 题 `numeric_calc` + 3 题 `long_doc` / `formula_detail` + 3 题 `abstain`。
- `eval/datasets/memory-*.v1.json` 与 `eval/datasets/memory-scores/`：记忆选择开发集（104 题）与盲测集（40 题）及随库冻结分数。
- `eval/datasets/numeric-{check,challenge,followup}.v1.json`：数值证据核验合成基线（66 题）与换算挑战集（36 题）。
- `eval/datasets/team-contrast.v1.json`：检索宽度、拆题与协作离线对照（15 题 62 段）。
- `eval/datasets/revision.v1.json` 与 `eval/datasets/revision-scores.v1.json`：编辑期换说法语义检索题与冻结分数。
- `eval/datasets/scaled-dot-product.v1.md`：论文指标复算验收材料。

## 跨行业论文摘要实验 v1

```bash
# 只重新计分，不下载论文，不调用模型，不接触项目数据库
python3 eval/industry_score.py
```

这份受限阅读实验现已接入 `./scripts/qa run --eval industry`。版本 ed1973b 使用 8 个领域各 12 篇英文摘要。问题包含 66 道数值、30 道事实、16 道跨篇和 16 道资料不足题。32 条中文改写在首轮检索后追加，属于配对诊断。

- [标准集索引](datasets/industry.v1.json) 保存 DOI、中文题目、参考答案、摘要指纹、原句的 Unicode 字符半开区间和指纹。外部来源可能变更，核对位置前请先核对整段摘要的 UTF-8 SHA-256。仅传入问题，勿把题号、金标或分类交给模型。
- [冻结判分](baselines/industry.v1.json) 保存前三篇的去重名次、最终引用论文集合、回答指纹和逐题判定。可用 `--snapshot` 指定同格式文件。题库校验值、题号、模式或必需判分缺失时拒绝统计。复算沿用冻结的评审结论，不代表新跑了一次推理。
- **过程**　聊天服务出现 502 和 503，改由批处理的 Gemini Neon 读取项目实际检索片段。首步固定搜索，允许再搜索一次，每次最多 4 条。实际运行研究图、只读工具和引用核验。Helium 出题，另开 Helium 会话复核可答题。作答时每组最多 24 道，评审同模型家族，存在共同偏差和组内信息干扰。没有独立人审，也无法从批处理日志推断线上费用、延迟和自主决策成功率。
- **结果**　三条含向量路线在 112 道可答题的前三篇里均找全目标，关键词为 106 道。按篇去重后再截取前三名。可答题同时要求结论完整、实际引用支持主张、编号有效和引用论文集合一致，108/112 通过。资料不足要求明确拒答且没有引用，16/16 通过。Q022 和 X013b 共用一处有歧义的时间表达，仍保留原判。去掉这两题为 108/110。测的是摘要问答，不能代替长文自由工具选择或整体产品正确率。

本地完整报告位于 `study/benchmarks/industry-v1/index.html`。原始材料、全文和网页不纳入版本控制。

## 历史解析评测脚本（Stage 0，保持原命令兼容）

```bash
# 两路解析跑批（MinerU 需先通过 scripts/mineru.sh 启动 8010 服务）
backend/.venv/bin/python eval/run.py --engine pymupdf --all
backend/.venv/bin/python eval/run.py --engine mineru --tier basic --all
backend/.venv/bin/python eval/run.py --engine mineru --alias 09-short
```

解析两路打分口径要点：

- PyMuPDF 含行框，MinerU 仅给块框；图块语义不同，不按块数直接对比；表格与公式对 PyMuPDF 记 `n/a`。
- TR 用字符 3-gram Dice；CA 取 60 句窗口逐字比；RO 按文本流字符位置；HL 区分未命中、覆盖率与面积比；LC 走本地 `katex_check.cjs`；匹配先去空白。

## Agent 分层验收

按需要选择下面一行。所有命令都可以加 `--max-tokens 0`，不会调用推理服务。

```bash
./scripts/qa run --eval agent-state
./scripts/qa run --eval industry
./scripts/qa run --eval memory-paired
./scripts/qa run --eval compression-paired
./scripts/qa run eval-tests
./scripts/qa history memory-paired
```

- **动作与结果**　临时环境里用脚本代替外部模型，执行当前研究图和工具。11 条试验同时看动作顺序、调用次数和真实落盘结果。4 条故意构造的错误另算，任何一项漏检都不能判为通过。
- **检索与回答**　复算原来的 128 道题，拒答单列。还有 32 道用中文换了说法的配对题。按论文去重后截取前三名，二元相关，逐题等权。Precision@3 固定除以 3，Recall@3 除以该题要求的论文数。MRR@3 只看第一篇相关论文。nDCG@3 还会惩罚第二篇相关论文排得太靠后。只标了目标论文，其他论文可能有用，不能把 1/3 的精度理解成读错两篇。
- **记忆**　需要完整 Git 历史。导出 `c4ae3db` 与 `208dbaa` 并隔离执行两版本地策略。104 道开发题和 40 道盲题各算各的。盲题的整组全对从 20 增至 27，误带从 9 降到 0。但找回目标从 29/33 降到 17/33，微平均 F1 从 0.6824 降到 0.6296。激活规则更保守，回指不明显时容易漏掉旧问题。
- **压缩**　统一入口校验冻结的逐题数字。拥有本地 `eval/report/context/tools.json` 和 Git 历史时，可用 `backend/.venv/bin/python eval/compression_paired.py` 重跑两版。在 14 道题的 111 次调用中，原始输出可见 28/30 条关键证据，旧版 19 条，新版默认 26 条。新旧工具正文估算从 217130 到 234506，包含拒答题。单独的提示文字、模型输出与实际账单另计。两次重排缺缓存，保留融合顺序。
- **比较口径**　`history` 查看首次对照的旧值和新值。`compare` 将最近的结果与已登记的新值比较，重复复算同一份快照应当持平。开发分支有代码变化时，冻结指标不会自动测到新模型。

评测设计参考 [Anthropic 的任务与多次试验划分](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)、[τ-bench 的最终状态验收](https://arxiv.org/abs/2406.12045)、[LangSmith 的调用轨迹比较](https://docs.langchain.com/langsmith/trajectory-evals) 和 [DeepResearch Bench 的报告与引用分评](https://arxiv.org/abs/2506.11763)。这里用本地任务实现相应检查，分数仅适用于所列题库。

### 同一题重复跑，怎样算稳定

`./scripts/qa run --eval agent-reliability --max-tokens 0` 离线复算两版本各 8 题 × 3 轮的证据任务。[脱敏记录](baselines/agent-reliability.v1.json) 只保存结果指纹、命中的目标证据编号、工具与引用计数等。题库来自 [research-benchmark.v2.json](datasets/research-benchmark.v2.json)，没有新增 48 道题。

- 每轮同一随机种子打乱题序。每个会话合并处理 8 道题，题目之间可能相互影响。真实研究图和只读工具用临时 SQLite、D 切块和文字检索，向量和重排关闭。Neon 通过文件获得题目和新增观察，自行选择列目录、搜索、精读。每批最多 3 次工具，每题最多 3 批。没有复现线上提示与上下文传输，也没有单题延迟与账单。
- 6 道可答题要求引全任一完整证据组合且无编造编号。2 道拒答题要求标准拒答且无引用。语义质量不在这条验收线内。工具返回错误后仍可能成功。缺轮和重复轮次会拒绝统计，未知单题延迟、每成功任务用量保留为空。
- 首轮通过率、三轮至少通过一次、三轮全部通过分别计数。置信区间按题整组重抽 2000 次，保留题内相关性。小样本、批内共享上下文及首轮调度差异限制了推断能力。精确 McNemar 只看两方案首轮结果有分歧的任务。分析方法参考 [多轮可靠性设计](https://arxiv.org/abs/2406.12045)。

本次旧版通过 22/24，新版 21/24，三轮全过都为 6/8。旧版 175 次工具调用，新版 169 次，均无工具返回错误。所有 5 次失败均发生在登记表与目标定位匹配时。q11 缺 ResNet 不使用 dropout 的位置，q20 缺 VAE 公式 10。尚不能区分是检索遗漏、解析位置还是评分匹配问题。无需重跑模型即可用 `backend/.venv/bin/python eval/agent_reliability.py` 查看逐题记录与统计区间。

### 校准评分器

```bash
backend/.venv/bin/python eval/judge_check.py eval/baselines/judge-forward.v1.json eval/baselines/judge-reverse.v1.json
```

[12 道合成小题](datasets/judge-check.v1.json) 先写标签和理由，再由 `packet()` 剔除这两列。每题同时检查依据是否充分与核心回答是否完整，前者看紧邻的引用，后者看题目要求的每一项。示例 F 的每批样本数是 32，引用却指向训练轮数 32。这样的回答只在完整度上通过。

只看引用编号是否有效或是否拒答的朴素规则，在依据维度判对 7/12，误放 5 题。这条规则是专门设置的对照，不代表旧产品。GLM-5.3-Flash 按正序、逆序各读一批，两项各 12/12，Cohen κ 均为 1，24 个判断未翻转。两次均关闭 SDK 自动重试，实际耗时 28.409 和 32.725 秒，分别返回 2180 和 2524 tokens。总量 4704 仅属于 GLM 校准。样本简单，标签由出题方预设，不能外推为专家一致率。顺序检查参考 [MT-Bench 的裁判偏差分析](https://arxiv.org/abs/2306.05685)。

本机阅读版位于 `study/benchmarks/agent-v2/index.html`，从 `study/guide/index.html` 首章或第 24 章也能打开。网页和原始过程材料留在本机。版本库只存脚本、题集、计数与脱敏记录。

## 检索融合与 PDF 证据定位

先读[中文图解与 16 个模块的评测目录](../study/benchmarks/rag-v3/index.html)。下载 HTML 在本机打开即可使用交互图表。附录包含[主流评测依据与适用范围](../study/benchmarks/rag-v3/methodology/research.md)、[全文逐题得失](../study/benchmarks/rag-v3/transfer/failures.md)和[历史跨篇题双评](../study/benchmarks/rag-v3/claims/report.md)。用 `python3 -B study/benchmarks/rag-v3/source/build.py` 从本版归档生成讲义。它展示本轮实验，后续 QA 分数仍以各次运行目录为准。

只想复算两组实验时，运行 `./scripts/qa run --eval rag-scifact --eval rag-transfer --max-tokens 0`。若还改动了评分代码，可将评测测试一起运行。

```sh
./scripts/qa run eval-tests --eval rag-scifact --eval rag-transfer --max-tokens 0
./scripts/qa history rag-scifact
./scripts/qa history rag-transfer
./scripts/qa compare
# 仅输出 JSON，复算只需 Python 标准库
backend/.venv/bin/python -S eval/rag_score.py
backend/.venv/bin/python -S eval/rag_transfer.py
```

上述两个离线项目校验已归档的协议、选型锁和位置快照，复算指标，不联网、不运行编码器。QA 通过表示复算正常。指纹不符或缺少有效指标会失败，所需文件缺失时先检查 QA 的跳过说明。`compare` 对照同口径的历史复算值。实验是否达标看 `paired.better`，本次为 false。

### SciFact 主比较

按[预登记协议](datasets/rag-protocol.v1.json)读取 BEIR SciFact 的 5183 篇英文标题和摘要。先在 809 道训练题上比较九个词法权重，写入[选型锁](baselines/rag-choice.json)，再用公开 test（原 SciFact dev）300 题确认。[确认快照](baselines/rag-scifact.json)按题保存正例 ID 和各系统对应名次，0 表示前 40 未命中。原始重建逐题对照 pytrec_eval 六项指标，复算只重算冻结名次并读取当时的最大误差。

两路各取 40，以同一并集分别融合再选前 40。当前加权 RRF 与等权分数融合的 nDCG@10 分别为 0.698050、0.714147，平均差 0.016097。配对 95% 区间和共享正例聚类区间均跨零，双侧置换 p 为 0.084809。Recall@40 增加 0.041667，仍未达到预登记优胜标准。应用保留融合并集，默认前 20 交给可用重排器，之后还有学术加权和预算控制，实验不能直接说明最终生成质量。

### 全文定位与等长切片

[全文诊断](datasets/rag-transfer.v1.json)使用 85 篇 PDF 的 2220 个规范化页面，原始 PDF 不随库发布。48 道中文合成题按不同来源分为 D16 和 H32。每题核验一处支持位置，未穷尽正确出处。每个[冻结窗口](baselines/rag-transfer.json)最多 900 字符、页内重叠 220 字符。前五窗中至少一窗完整包含标注页上的引文区间才计命中。H32 中加权 RRF 和分数融合原窗分别命中 6 和 9 题，截取 450 字符前缀或选择问题字面词命中最多的等长片段均仅命中 1 题。

[追加探索](datasets/rag-crop.v1.json)在看过以上结果后沿用同一批题。QA 从[三点打分与位置](baselines/rag-crop.json)复核首、中、尾选片，结果在 `crop_followup` 下单列。H32 中两种融合固定居中分别命中 4 和 6 题，语义截取分别命中 6 和 7 题。没有新增独立样本。若需核对逐题得失、字符和估算 token 总量，可运行 `backend/.venv/bin/python -S study/benchmarks/rag-v3/source/crop.py`。

### 从原始材料重建

仅在已有本地材料时手动执行。模型与数据 SHA-256 见两份协议。将 `ASSETS` 指向含 `scifact.zip` 和 `e5/{model_quantized.onnx,tokenizer.json}` 的目录，`RAG_PACKAGES` 指向独立的重建环境模块目录。原始环境为 Python 3.13.15、NumPy 2.5.4、ONNX Runtime 1.32.0、tokenizers 0.21.4、pytrec-eval-terrier 0.5.11。按长度稳定分批，每批 8 个输入。平台、分批和量化会影响排序。使用新目录，不会覆盖冻结文件。

```sh
out=$(mktemp -d)
PYTHONPATH="$RAG_PACKAGES:backend/src:eval" backend/.venv/bin/python eval/rag_rebuild.py "$ASSETS" "$out"
PYTHONPATH=eval backend/.venv/bin/python -S -c 'import json,sys,rag_score; from pathlib import Path; print(json.dumps(rag_score.replay(Path(sys.argv[1]))))' "$out"
```

全文需要本机 PDF 和 PyMuPDF 2.1。按[材料清单与重建步骤](../study/benchmarks/rag-v3/source/reproduction.md)运行页面抽取与 `eval/rag_transfer_rebuild.py`。对新输出调用 `rag_transfer.replay(path)` 只统计该次检索的原窗、前缀与字面切片。追加实验限定使用原先冻结的前五窗，独立重建步骤见[三点截取报告](../study/benchmarks/rag-v3/crop/report.md)。

## QASPER 段落证据检索

[预登记协议](datasets/qasper-evidence.v1.protocol.json)固定了 QASPER 0.3.0 官方 dev split、来源哈希、逐题对齐、指标、分母和单因素预算。数据卡将数据集标为 CC BY 4.0；来源与版本锁见 [allenai/qasper](https://huggingface.co/datasets/allenai/qasper)，论文为 [Dasigi et al., NAACL 2021](https://aclanthology.org/2021.naacl-main.365/)。数据集许可不推导每篇原始论文 PDF 的再分发许可。本轮未下载 PDF，原始 QASPER archive 仅保存在 `/Users/melonte/.local/share/folio/evals/qasper/`，仓库快照没有问题、答案或段落原文。

正式的单次本地执行命令：

```sh
backend/.venv/bin/python -S eval/qasper_evidence.py --run-local
```

命令先验证官方 archive 与 dev JSON SHA-256，之后对完整 dev 的 281 篇、1005 题跑两路生产 BM25。每题只查对应论文的非空全文段落，`top_k=5`，一边只索引段文，另一边只给同一段加所属章节名。标题不输入，查询不含答案/金标/元数据。两边候选数、查询、调用数、BM25 参数和 top-k 相同；章节名新增的索引词数单列，不宣称文本量完全相同。没有向量、重排、生成或在线模型调用。

覆盖分区为：888 题至少有一组唯一对齐文本证据，4 题仅有未映射文本证据，35 题仅有表/图证据，78 题无可评分文本证据；全部 1005 题都保留在覆盖分母。12 条重复段落标注有歧义，但对应问题也有可唯一对齐的文本注释，因此没有被额外排除。指标按评测协议对多名标注者逐组计分，报告 best-reference 与保守 union 两种口径。best-reference 对检索器更宽松，分数只代表段落证据排序，不代表回答正确。

完整脱敏逐题检索序号、覆盖原因、分数、哈希和两份 `local_execution` case ledger 位于压缩快照 `eval/baselines/qasper-evidence.v1.json.gz`。目前正文 BM25 的 best-reference Recall@5 为 0.500571；加章节名为 0.513970，配对差 +0.013399（约 +1.34pp）。按预登记的 +2pp 优胜阈值及按论文聚类 bootstrap 区间 `[0.001106, 0.025980]`，本次分类为 `inconclusive`，不能宣称章节上下文达成预登记优胜标准。

常规 CI 无需原始 archive；`./scripts/qa run --eval qasper-evidence --max-tokens 0` 会校验并复算仓库内脱敏快照，证据来源标记为 `frozen_replay`。这不替代或冒充本地算法执行。正式 run 的第一次尝试在 ledger 校验时因 `skipped` 行带 latency 而终止，未写出或输出指标；第二次只移除 skipped 行 latency，未改变数据、选样、打分或阈值。两次执行状态在快照 `execution_attempts` 中都保留。
