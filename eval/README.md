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
