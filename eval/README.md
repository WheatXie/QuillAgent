# 评测、统一回归入口与基线指引

本仓库使用根入口 `./scripts/qa` 统一调度 **快速逻辑回归**、**白名单离线质量评测**、**付费项目预算预览与门禁** 以及 **历史基线同口径对比**；所有原有单脚本命令保持兼容。

## 在线评测节奏

- 一次只开一个在线模型任务，包括出题、作答、评审与委派。前一个结束后至少休息一分钟，再发下一次。离线回放优先。
- 收到限流、熔断或连接失败就停止当前批次。记录返回状态、时间与建议等待期，不保存密钥或账号信息。按服务提示冷却，恢复后只先做一个小样本。禁止轮换模型或账号连续重试。
- Gemini 明确提示额度耗尽时等待四小时。未完成的轮次标为缺失，不得作为错误回答或零成本样本计分。

## Markdown 的字面检索与引用版本

这组测试只在仓库根目录用临时样本和离线工具运行，不调用模型服务。外部文本搜索工具 `rg` 可选，找不到二进制时依赖它的用例会自动跳过。

```bash
PYTHONPATH=.:backend/src:backend/tests backend/.venv/bin/python -m pytest -q eval/test_markdown_grep.py backend/tests/test_markdown_source.py
```

字面扫描对照重点核对有序的评测文件清单、单行区分大小写的完整字面串、命中行号，以及重解析前后的引用版号。磁盘命中不能当成已生效的新引用，这组测试也不能推断回答质量。

另有两项离线测试，随上面的命令一同运行。用例以临时合成文本复现早截断、分行与相邻行差异，直接调用 `rg_search`，不用私有语料或模型。

若维护者手头保留本机材料，可从 `study/INDEX.md` 定位实验，在 `study/history/anchors.json` 查旧锚点，并在 `study/memory/catalog.jsonl` 查历史记录。如需核验登记目录，可运行 `python3 -m scripts.study_memory --check study/memory`，该检查需要对应已登记的本地证据，公开仓库不依赖这套本地目录。

## 多步检索实机评测

历史评测清单 `eval/registrations/luna-batch.v1.json` 对应三组 48 道不同题、112 次运行，其中可评 107 次、缺测 5 次。当前默认清单为 `eval/registrations/luna-batch.v2.json`，依赖 v1 的整文件哈希与题序。v1 每个证据编号只记首个定位，v2 在内部轨迹保存全部定位。本轮对 v2 只做了离线回归，未重跑历史 112 项。

每个新批次需指定独立空目录。同一批次可在同目录接着跑，旧版、无版本或混版账本拒绝续写。

| 分组 | 题数 | 运行方法 | 任务量 |
| --- | ---: | --- | ---: |
| H（合成留出） | 12 | 每题运行 3 次 | 36 |
| JMLR（8 篇公开论文，每题比较 2 篇） | 12 | 每题运行 3 次 | 36 |
| astro（已见天文开发题） | 24 | 每题 1 次，其中 8 题另测 2 种步数上限 | 40 |

在仓库根目录使用 `backend/.venv` 的 Python 环境执行只读预览，列出评测清单并核验固定输入哈希，全程零远端请求，不验证本地模型或论文 PDF。

```bash
backend/.venv/bin/python -B -m eval.luna_batch
```

实机前需备齐本地 E5 与编码环境、后端依赖、支持 `gpt-6-luna` 和 `high` 推理强度的本地 Responses 服务（`127.0.0.1:8787`），并在进程环境中提供 `FOLIO_EVAL_MODEL_KEY`。`FOLIO_EVAL_ASSETS` 指向资源根目录（默认 `~/.local/share/folio/evals`），其下需有 `rag-assets/e5` 与 `jmlr31`。天文学 PDF 位于 `study/benchmarks/industry-v1/library/astronomy`。

仓库未跟踪本批复核所需的本地论文，执行前需自行备齐对应文件，并准备新的空输出目录。同一批复核要保存并持续复用该目录，只有开启新批次时才重新创建。以下首项实机命令用 `&&` 串联，避免前一步失败后误用空路径写入，后续步骤同样逐项串行执行。

```bash
mkdir -p eval/runs && \
run_dir="$(mktemp -d eval/runs/luna-batch-v2.XXXXXXXX)" && \
printf '%s\n' "$run_dir" && \
backend/.venv/bin/python -B -m eval.luna_batch H01-s1 --live --output "$run_dir"
```

同批共用同一 `--output` 目录（默认 `eval/runs/luna-batch`），每次仅启动一个新任务，从前一项结束到下一项开始至少间隔 61 秒，遇到故障立即停止。缺测单独保留，无法确定的用量和费用留空。历次结果仅作对照，与新运行分开记录。

`precheck` 只看末轮响应，末轮为工具调用或异常时记为未知，记录能否解析、证据不足声明与引用数，其中显式 `false`、空列表 `[]` 与缺失未知各自区分。`terminal_state` 只分类最终输出，取值为 `answer`、`no_evidence`、`unverified` 与 `missing`。引用定位、语义正确与重复稳定性分别统计。匿名交叉评审由模型独立打分，校准没有真人参与，客观引用位置另由脚本核对。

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

## 一份评测包能证明什么

本机已有完整 `summary.json` 和同级 `artifacts` 目录时直接做只读核验，无需重跑。缺少本地材料时先运行前两条只读命令查看模块现状和计划缺项，再按环境决定是否离线执行第三条命令。

```sh
./scripts/qa assessment
./scripts/qa plan --all-evals --max-tokens 0
./scripts/qa run --all-evals --max-tokens 0
```

第三条命令属于可选步骤。运行全套离线评测需要样本语料、冻结报告、Docker 沙箱等前置条件，缺件会按状态记入结果，全程不调用在线模型。

将 `run_dir` 设为用户本机选定且包含 `summary.json` 与同级 `artifacts` 的目录（例如 `eval/report/qa` 下某次运行产物目录），再显式把 `f` 指向其中的 `summary.json`，避免默认读取最新目录。

```sh
f="$run_dir/summary.json"
./scripts/qa acceptance "$f"
./scripts/qa acceptance "$f" --json
```

`acceptance` 读取传入的每份 `summary.json`、同级 `artifacts`、仓库固定基线 `eval/baselines/history.v1.json` 与登记文件，允许多包按从旧到新顺序传入并逐包单独裁定，禁止拼合多轮产物。JSON 输出含总项 `offline_passed` 和恒为 `false` 的总项 `product_eligible`，同时包含 `runs` 数组。登记缺失时 `runs` 数组依然存在，但内容可能为空。

每份包在 `runs[]` 内包含四个独立字段。

- `execution_complete` 表示全部 25 套已执行且状态通过，文件缺损或不可读时取 `null`，用于和未执行区分。
- `coverage_complete` 表示计划与模块矩阵齐全，可以包含预先登记的缺测和未知判定。
- `quality_passed` 要求 24 套归档对照的 110 项指标完成核验且严格可比无退化，`research-goal` 合成候选通过，负控（预先设计的应阻止、应拒答与应检出故障测试）核实无阻断，案例身份与追踪可用。
- `product_eligible` 恒为 `false`，即便离线质量项与合成候选全部通过，也无法授予上线资格。

退出码同样分成三档。

- `0` 表示离线判据全部通过，目前仅在合成单测覆盖，真实评测包尚未拿到 `0`。
- `1` 表示报告可读，但存在阻断项。
- `2` 表示输入缺失、附件缺漏、登记不可读或多包时序冲突。

统计范围含 21 个模块（16 个核心模块和 5 个扩展模块）、24 套归档对照和 1 套独立 `research-goal` 合成候选，合计 25 套。单模块可引用多套评测，多模块也可共享同一套，跨套或跨模块直接相加会重复计数。分组口径需区分 `unique_cases`（去重案例数）、`total_trials`（含重复执行的总题次）和 `eligible`（符合判定资格的题次）。假设某组有 3 道不同题各跑 2 次，其中 1 次缺返，其余 5 次均可判，对应 `unique_cases` 为 3、`total_trials` 为 6、`eligible` 为 5。110 项指标由 53 项现用、56 项冻结和 1 项混合组成。历史重放仅复现旧基线，观察类测量项不计入得分。缺测表示缺失样本或返回，未知判定表示现有规则无法定性，根因待核表示已判失败且原因未明，三者各自单列。长文确认、受限隔离试点、父块专项、公式专项及在线模型与人工评审均另行记录，统一入口的离线结果只覆盖已登记范围，未验收这些专项。

遇到非零退出时，按下面顺序逐层排查。

```sh
./scripts/qa attachments "$f"
./scripts/qa compare "$f" --strict
./scripts/qa gate "$f"
backend/.venv/bin/python -B scripts/qa_controls.py "$f"
./scripts/qa badcases --summary "$f" --json
./scripts/qa badcases --summary "$old" --summary "$new" --case "$case_id" --json
```

`attachments` 先核对所选子集的附件一致性，接着用 `compare --strict` 查严格基线退化，用 `gate` 看候选门禁，用 `qa_controls.py` 核对负控证据，再用 `badcases` 拉出失败索引。末行跨包追踪按从旧到新传入旧包和新包的 `summary.json` 路径（`old` 与 `new`），`case_id` 取 `badcases` 输出的 `case` 字段。验收只逐包裁定完整产物，禁止把两轮结果拼成一套齐全包。

以 2026-12-29 干净提交 `43b64e1` 生成并由 `a94cdb3` 验收的本地包为例，全部 25 套已执行且覆盖完整，`quality_passed` 为 `false`，退出码为 1。严格比较检出切块 D 三项退化，满足题数从 2/9 降到 1/9，`MRR`（平均倒数排名）从 0.2778 降到 0.2222，`NDCG`（归一化折损累计增益）从 0.2834 降到 0.1703。另观测到原句直查 P50（中位耗时）从 0.534 升至 0.541 ms。同期 1035 题次负控（1021 行为测试、14 故障测试）含 662 符合、14 检出、292 失败、28 历史未核（前序归档为 677 未核）、36 排除和 3 缺返，实包尚未拿到退出 0。包内 5689 个失败题次含 31 条 `UNKNOWN_PENDING`（已判失败且根因待核）。

最后留意追溯边界。哈希与复算核验能发现汇总数值与底层记录或登记观测值之间的不一致，边界在于无法证明全套底层原件与登记信息从未被同步改写。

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

本轮完整行业报告已改为可检索的 Markdown，本地资料入口是 `study/history/markdown/legacy-industry.md`。原始材料和报告全文都只留在本机，没有纳入公开仓库版本控制。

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

本轮 Agent 评测的本地阅读版已改为 Markdown，本地资料入口是 `study/history/markdown/legacy-agent.md`。报告和原始过程材料只留在本机，公开仓库只跟踪脚本、题集、计数和脱敏记录。

## 检索融合与 PDF 证据定位

本轮检索记录与 16 个模块的评测目录已改为可检索的 Markdown，本地资料入口是 `study/history/markdown/legacy-rag.md`。相关附录包括[主流评测依据与适用范围](../study/benchmarks/rag-v3/methodology/research.md)、[全文逐题得失](../study/benchmarks/rag-v3/transfer/failures.md)和[历史跨篇题双评](../study/benchmarks/rag-v3/claims/report.md)。运行 `python3 -B study/benchmarks/rag-v3/source/build.py` 只会从当前归档重新生成单独的历史报告，后续问答分数仍以各次运行目录为准。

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

本评测记录 QASPER 0.3.0 官方开发集（281 篇、1,005 题，非盲测）上的单因素篇内 BM25 检索对照。预登记协议 `eval/datasets/qasper-evidence.v1.protocol.json` 的 SHA-256 `2fd5c86af68c0388027d02e17e47db8e0adf2356b9d7bb088257e5756b5e1321` 仅指提交 `1a74923` 当时该文件的字节。按核对时的数据卡标注为 CC BY 4.0，固定版本来源：[allenai/qasper](https://huggingface.co/datasets/allenai/qasper/tree/fdc9d8214fbab5dd782958601db4d678e6934a54)、加载脚本 [qasper.py](https://huggingface.co/datasets/allenai/qasper/blob/fdc9d8214fbab5dd782958601db4d678e6934a54/qasper.py)（commit `fdc9d8214fbab5dd782958601db4d678e6934a54`，SHA-256 `381d623d4992118738c0a17b9c8219136f493eda381125716ab32b814d0b3c0a`）、论文 [Dasigi et al., NAACL 2021](https://aclanthology.org/2021.naacl-main.365/)；本仓库不作额外许可承诺，原始论文 PDF 的再分发权不由数据集许可推导，未下载或分发 PDF。

### 文件与哈希边界

- **外部原始压缩包（不入库，不自动下载）**：官方来源为 [qasper-train-dev-v0.3.tgz](https://qasper-dataset.s3.us-west-2.amazonaws.com/qasper-train-dev-v0.3.tgz)，须由本地缓存者自行放置于 `~/.local/share/folio/evals/qasper/qasper-train-dev-v0.3.tgz`（`10,835,856` 字节，SHA-256 `a28fdf966db827bcee3d873107d6b6669864fb7ca8fbf73a192f5e39191bdb5a`），并按原预登记协议校验压缩包及其中 `qasper-dev-v0.3.json`（SHA-256 `2ae7ee62a65b1c4225791c70de80c2aad4e8998cf1fd4f09a53103db4f21af93`）。
- **仓库脱敏快照（随库保存）**：`eval/baselines/qasper-evidence.v1.json.gz`（`281,801` 字节，SHA-256 `a79c6ebb2f47ac393fbaae142e3f980a29965fe3037fb1206036785c3d84f6f3`），仅含匿名 ID、段落序号、指标、哈希和两份台账，不含问题、答案或原文。

### 运行命令

以下脚本参数按实际 CLI 提供（`--run-local`、`--cache-dir`、`--snapshot`），无需额外安装步骤：

```sh
# 1. 本地重跑（需先准备受锁 archive；必须先新建目标目录并用 --snapshot 写入新文件，勿在 2b20a9d 上用默认输出覆盖仓库冻结快照，重跑结果与原快照分开）
out=$(mktemp -d) && backend/.venv/bin/python -S eval/qasper_evidence.py --run-local --cache-dir "$HOME/.local/share/folio/evals/qasper" --snapshot "$out/fresh.json.gz"

# 2. 直接校验并复算脱敏快照（默认读仓库快照，可用 --snapshot 覆盖）
backend/.venv/bin/python -S eval/qasper_evidence.py

# 3. 常规 CI / QA 冻结复算（无需原始 archive，来源记为 frozen_replay）
./scripts/qa run --eval qasper-evidence --max-tokens 0
```

### 结果与局限

`888` 题纳入计分，`117` 题按分组优先级归入三个互斥排除类别（4 未映射文本、35 图表引用、78 无答案或空证据，并非该类绝对没有其他证据）。`body` 与 `section_context` 的 `best-reference` 均值 `Recall@5`（平均找回比例）为 `0.500571` 对 `0.513970`（`+0.013399`，95% 区间 `[0.001106, 0.025980]`），不同于“完整找齐”（任意一个可用参考证据组的全部段落均进前 5：`394/888` 对 `408/888`）；主指标未达预登记 `+2` 个百分点门槛，判定 `inconclusive`。首跑因 `skipped` 行含 `latency_ms` 校验失败，修复后仅去该字段复测，两次记录均保留。本评测仅反映外部英文公开开发集词法检索（非盲测），不涉及向量、重排、生成或回答正确性；自建中文题另算。

## 离线复算短文与长论文的证据覆盖

在仓库根目录运行下列命令。先激活项目 Python 环境，确认已安装 PyMuPDF 以及本地编码依赖 `numpy`、`onnxruntime`、`tokenizers`。本地 E5 向量编码模型目录 `E5_DIR` 需包含 `model_quantized.onnx` 和 `tokenizer.json`，负责把文本转为向量以便比对相似度。缺少本地 PDF 素材时只能查阅已登记基线。运行前将下列变量设为本地路径，`NEW_SHORT_JSON` 与 `NEW_LONG_JSON` 分别指向两个尚不存在的输出文件。

```bash
PYTHONPATH=.:backend/src python -m eval.agent_search "$EVIDENCE_LIBRARY" "$E5_DIR" "$NEW_SHORT_JSON"
PYTHONPATH=.:backend/src python -m eval.agent_search_long "$ASTRONOMY_LIBRARY" "$E5_DIR" "$NEW_LONG_JSON"
```

`EVIDENCE_LIBRARY` 对应 `study/benchmarks/evidence-v4/library` 中的 12 篇开发 PDF，`ASTRONOMY_LIBRARY` 对应 `study/benchmarks/industry-v1/library/astronomy` 下平放的 12 份以 `P061` 至 `P072` 开头的 PDF。两套评测都使用真实 `SQLite`（轻量本地数据库）索引与本机 E5，不接入重排模型（对初筛结果再次打分的模型）。

短集题面与基线位于 `eval/datasets/agent-search.v1.json` 与 `eval/baselines/agent-search.v1.json`，共 28 题（16 道单篇、4 道原生跨篇、复用双篇与三篇各 4 题）、6 个方案、168 行记录。排除受同一定位问题及其复用影响的 5 题后，严格口径剩 23 题。离线合问与拆问对照里，严格可判的 8 道跨篇题经固定拆问混搜虽能找齐论文，但目标证据全齐只有 1 题，未测自主分流作答。归因时需要区分未找齐论文与论文命中但证据未落窗两类失败。

长文集选用另外一批天文学论文，共设 24 题，不与短集相加，对应 `eval/datasets/agent-search-long.v1.json`、`eval/registrations/agent-search-long.v1.json` 与 `eval/baselines/agent-search-long.v1.json`。53 个子查询预先知道论文范围，属于固定子查询对照，不同于生产 Agent 按缺口动态改写和追问。判定以整处页内标注落在单个返回窗口为准，全部目标命中才算证据找齐，62 个逐题位置去重后为 43 处。命令行输出的 312 行布尔命中向量与返回条数仅核对到前 13 档，字符整段截断、11 组策略比较与合成长任务由离线回放脚本另行计算。

| 每条子查询估算 token | 候选数 | 证据位置命中 | 整题证据齐全 | 跨篇整题齐全 |
| --- | --- | --- | --- | --- |
| 1800 | 6 条 | 33/62 | 11/24 | 5/17 |
| 6000 | 10 条 | 35/62 | 12/24 | 6/17 |
| 6000 | 20 条 | 43/62 | 17/24 | 11/17 |
| 10000 | 40 条 | 52/62 | 20/24 | 13/17 |

扩至每条子查询估算 15000 token 与 40 条候选后没有任何新增命中。仍有 10 处证据未命中，两道多篇矩阵题都没能找齐。

原文回填策略存在明确取舍，需分开查看末轮可见与累计可见。在 29 次串行长清单场景中，末轮可见由 0/33 升至 12/33，累计可见由 14/33 降至 12/33。在 24 次场景中，末轮可见由 10/29 升至 18/29，累计可见维持在 18/29。以上命令与对照全部属于离线检索评测，与真实模型作答质量、推理能力及调用费用完全分开，仓库也不包含全部论文素材。
