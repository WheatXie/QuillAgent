# 评测、统一回归入口与基线指引

本仓库使用根入口 `./scripts/qa` 统一调度 **快速逻辑回归**、**白名单离线质量评测**、**付费项目预算预览与门禁** 以及 **历史基线同口径对比**；所有原有单脚本命令保持兼容。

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

这是一份独立的受限阅读实验，未列入统一入口的 16 项离线实验。版本 ed1973b 使用 8 个领域各 12 篇英文摘要。问题包含 66 道数值、30 道事实、16 道跨篇和 16 道资料不足题。32 条中文改写在首轮检索后追加，属于配对诊断。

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
