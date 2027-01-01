"""测试模块、离线评测白名单、静态门禁与付费预算预览登记表。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_QA_OUT_ROOT = REPO_ROOT / "eval" / "report" / "qa"
BASELINE_PATH = REPO_ROOT / "eval" / "baselines" / "history.v1.json"
DEFAULT_SANDBOX_IMAGE = "python:3.13-slim"

# 8 篇公开 PDF 样本，位于仓库平级目录 ../论文合集
LOCAL_CORPUS_PDFS: tuple[str, ...] = (
    "01_长篇综述_Schmidhuber_2015_Deep_Learning_in_Neural_Networks_An_Overview.pdf",
    "02_公式密集_Kingma_Welling_2014_Auto_Encoding_Variational_Bayes.pdf",
    "03_表格实验报告_2024_Benchmark_Machine_and_Deep_Learning_Across_Tabular_Datasets.pdf",
    "05_中文论文_基于深度学习的类别增量学习算法综述.pdf",
    "06_学位论文_NTU_2014_Deep_Learning_with_Application_to_Hashing.pdf",
    "07_IEEE双栏_He_2016_Deep_Residual_Learning_for_Image_Recognition_CVPR.pdf",
    "08_图表多_Karras_2019_A_Style_Based_Generator_StyleGAN_CVPR.pdf",
    "09_四页短文_2026_blaris_Windowless_Random_Access_LZSS_for_Constrained_Microcontrollers.pdf",
)

HYBRID_RUN_FILES_8: tuple[str, ...] = (
    "eval/runs/hybrid/01-long-survey.json",
    "eval/runs/hybrid/02-formula.json",
    "eval/runs/hybrid/03-table.json",
    "eval/runs/hybrid/05-chinese.json",
    "eval/runs/hybrid/06-thesis.json",
    "eval/runs/hybrid/07-twocol.json",
    "eval/runs/hybrid/08-figure.json",
    "eval/runs/hybrid/09-short.json",
)

HYBRID_RUN_FILES_9: tuple[str, ...] = (
    *HYBRID_RUN_FILES_8,
    "eval/runs/hybrid/attention-is-all-you-need.json",
)


@dataclass(frozen=True)
class ModuleSpec:
    """按用户场景分组的快速逻辑回归模块。"""

    name: str
    title: str
    description: str
    backend_tests: tuple[str, ...]
    frontend_tests: tuple[str, ...]
    optional_pg: bool = False
    optional_docker: bool = False


@dataclass(frozen=True)
class OfflineEvalSpec:
    """明确白名单登记的离线可重放质量评测项（新增模型 token 恒为 0）。"""

    id: str
    title: str
    description: str
    script: str
    args: tuple[str, ...]
    required_files: tuple[str, ...]
    output_kind: str
    parser_key: str = ""
    comparability_key: str | None = None
    baseline_id: str | None = None
    needs_local_pdfs: bool = False
    needs_docker: bool = False
    replay_approx_tokens: int | None = None
    replay_note: str = ""


@dataclass(frozen=True)
class PaidPreviewSpec:
    """付费/在线脚本预算预览项（当前无硬限，仅做预算预估，拒绝直接执行）。"""

    id: str
    title: str
    script: str
    example_args: tuple[str, ...]
    estimated_tokens_min: int | None
    estimated_tokens_max: int | None
    estimate_basis: str
    unknown_factors: tuple[str, ...]
    prerequisites: tuple[str, ...]
    historical_model_tokens: int | None
    historical_baseline_id: str | None
    hard_cap_enforced: bool = False
    executable: bool = False


LOGIC_MODULES: tuple[ModuleSpec, ...] = (
    ModuleSpec(
        name="parse",
        title="解析与原文结构",
        description="PDF/Markdown 解析、块结构、融合、切块、ReadingDoc、精读与迁移 Schema",
        backend_tests=(
            "backend/tests/test_blocks.py",
            "backend/tests/test_parse.py",
            "backend/tests/test_parse_lifecycle.py",
            "backend/tests/test_parse_queue.py",
            "backend/tests/test_merge.py",
            "backend/tests/test_chunking.py",
            "backend/tests/test_reading_doc.py",
            "backend/tests/test_passages.py",
            "backend/tests/test_markdown_source.py",
            "backend/tests/test_markdown_qa.py",
            "backend/tests/test_stage2_schema.py",
        ),
        frontend_tests=(
            "frontend/tests/markdown-source.test.mjs",
            "frontend/tests/position.test.mjs",
            "frontend/tests/outline-spy.test.mjs",
            "frontend/tests/library.test.mjs",
        ),
    ),
    ModuleSpec(
        name="retrieval",
        title="检索与缓存",
        description="BM25/混合检索、倒排缓存、向量与重排配置、草稿检索、跨文献混合问答",
        backend_tests=(
            "backend/tests/test_retrieval.py",
            "backend/tests/test_hybrid_retrieval.py",
            "backend/tests/test_retrieval_providers.py",
            "backend/tests/test_arxiv.py",
            "backend/tests/test_search_cache.py",
            "backend/tests/test_draft_search.py",
            "backend/tests/test_agent_hybrid_qa.py",
        ),
        frontend_tests=(),
        optional_pg=True,
    ),
    ModuleSpec(
        name="memory",
        title="记忆与断点续跑",
        description="会话记忆、项目约定、上下文压缩、证据回查和断点恢复",
        backend_tests=(
            "backend/tests/test_agent_memory.py",
            "backend/tests/test_project_memory.py",
            "backend/tests/test_procedures.py",
            "backend/tests/test_procedure_review.py",
            "backend/tests/test_context_window.py",
            "backend/tests/test_research_pauses.py",
            "backend/tests/test_continuation_actions.py",
        ),
        frontend_tests=("frontend/tests/pausedStatus.test.mjs",),
    ),
    ModuleSpec(
        name="compression",
        title="上下文压缩",
        description="工具结果压缩、目录映射、数值可见性与批次幂等约束",
        backend_tests=("backend/tests/test_tool_compression.py",),
        frontend_tests=(),
    ),
    ModuleSpec(
        name="citation",
        title="引用、数值核验与图解",
        description="句内引文跳转、摘录量值核对与 OpenUI 图解输出协议",
        backend_tests=("backend/tests/test_numeric_evidence.py",),
        frontend_tests=(
            "frontend/tests/citations.test.mjs",
            "frontend/tests/figure.test.mjs",
        ),
    ),
    ModuleSpec(
        name="agent",
        title="研究 Agent 与流式问答",
        description="研究状态图、阅读选区、执行中追加指令、人工审批 SSE、单篇问答、流式收尾、模型客户端与面板模块",
        backend_tests=(
            "backend/tests/test_agent_graph.py",
            "backend/tests/test_note_routing.py",
            "backend/tests/test_mcp.py",
            "backend/tests/test_agent_approval_stream.py",
            "backend/tests/test_agent_qa.py",
            "backend/tests/test_agent_stream.py",
            "backend/tests/test_reading_context.py",
            "backend/tests/test_research_studio.py",
            "backend/tests/test_visual_reading.py",
            "backend/tests/test_resumable_stream.py",
            "backend/tests/test_steering.py",
            "backend/tests/test_public_progress.py",
            "backend/tests/test_agent_activity.py",
            "backend/tests/test_model_client.py",
        ),
        frontend_tests=(
            "frontend/tests/panel-modules.test.mjs",
            "frontend/tests/chatHub.test.mjs",
            "frontend/tests/modelMarks.test.mjs",
            "frontend/tests/mcp.test.mjs",
            "frontend/tests/memoryReview.test.mjs",
        ),
    ),
    ModuleSpec(
        name="team",
        title="只读协作",
        description="只读研究子助手与父模型协作回归",
        backend_tests=(
            "backend/tests/test_research_team.py",
            "backend/tests/test_team_budget.py",
        ),
        frontend_tests=(),
    ),
    ModuleSpec(
        name="trace",
        title="运行轨迹",
        description="父子运行轨迹、整轮与子助手用量分账与流式落库一致",
        backend_tests=("backend/tests/test_run_traces.py",),
        frontend_tests=(
            "frontend/tests/runTrace.test.mjs",
            "frontend/tests/timelineRun.test.mjs",
            "frontend/tests/runControl.test.mjs",
            "frontend/tests/activityStream.test.mjs",
        ),
    ),
    ModuleSpec(
        name="studio",
        title="工作台、编辑与导出",
        description="稿件编辑、原件保护、换源冲突、工作台助手、离线校样与便携导出",
        backend_tests=(
            "backend/tests/test_paper_studio.py",
            "backend/tests/test_studio_assistant.py",
            "backend/tests/test_studio_paper_change.py",
        ),
        frontend_tests=(
            "frontend/tests/studio.test.mjs",
            "frontend/tests/readingContext.test.mjs",
            "frontend/tests/proof.test.mjs",
            "frontend/tests/portable.test.mjs",
        ),
    ),
    ModuleSpec(
        name="draw",
        title="批注与原页手绘",
        description="留白避让、手绘笔压配色、并行回放调度与标准 PDF Ink 往返",
        backend_tests=(
            "backend/tests/test_studio_illustration.py",
            "backend/tests/test_studio_ink.py",
            "backend/tests/test_studio_space.py",
        ),
        frontend_tests=(
            "frontend/tests/freehand.test.mjs",
            "frontend/tests/illustration.test.mjs",
            "frontend/tests/ink-color.test.mjs",
            "frontend/tests/ink-schedule.test.mjs",
        ),
    ),
    ModuleSpec(
        name="experiments",
        title="论文复算实验",
        description="指标复算、误差判定与实验图表渲染",
        backend_tests=("backend/tests/test_experiments.py",),
        frontend_tests=(
            "frontend/tests/experiments.test.mjs",
            "frontend/tests/experiment-figures.test.mjs",
        ),
    ),
    ModuleSpec(
        name="sandbox",
        title="沙箱与科研工具",
        description="Docker 六重隔离沙箱、5 个科研工具与容器生命周期",
        backend_tests=(
            "backend/tests/test_sandbox_and_tools.py",
            "backend/tests/test_sandbox_lifecycle.py",
        ),
        frontend_tests=(),
        optional_docker=True,
    ),
    ModuleSpec(
        name="skills",
        title="项目 Skill 指引",
        description="项目指引匹配、完整篇预算、导入校验与前端管理",
        backend_tests=(
            "backend/tests/test_project_skills.py",
            "backend/tests/test_skill_choice93.py",
        ),
        frontend_tests=("frontend/tests/skills.test.mjs",),
    ),
    ModuleSpec(
        name="eval-tests",
        title="评测管线与 QA 底座单测",
        description="切块/混合/Agent 评测管线全离线单测、语料校验、独立复核冻结契约与 QA 入口自测",
        backend_tests=(
            "backend/tests/test_chunking_eval.py",
            "backend/tests/test_chunking_challenge.py",
            "backend/tests/test_parent_target_protocol.py",
            "backend/tests/test_parent_target_run.py",
            "backend/tests/test_parent_target_window83.py",
            "backend/tests/test_parent_target_window84.py",
            "backend/tests/test_hybrid_eval.py",
            "backend/tests/test_agent_eval.py",
            "backend/tests/test_research_goal.py",
            "backend/tests/test_goal_links.py",
            "backend/tests/test_goal_diagnosis.py",
            "backend/tests/test_note_citations.py",
            "backend/tests/test_trace_replay.py",
            "backend/tests/test_evidence_corpus.py",
            "backend/tests/test_evidence_review_freeze.py",
            "backend/tests/test_benchmark_dataset.py",
            "backend/tests/test_case_ledger.py",
            "backend/tests/test_historical_cases.py",
            "backend/tests/test_history_manifest.py",
            "backend/tests/test_blind_review.py",
            "backend/tests/test_review_order.py",
            "backend/tests/test_citation_calibration.py",
            "backend/tests/test_citation_calibration_archive.py",
            "backend/tests/test_qa_harness.py",
            "backend/tests/test_study_history.py",
            "backend/tests/test_study_memory.py",
            "backend/tests/test_study_archive.py",
            "backend/tests/test_study_recompute.py",
            "backend/tests/test_study_book.py",
            "backend/tests/test_study_runtime.py",
            "backend/tests/test_study_observations.py",
            "backend/tests/test_study_mechanisms.py",
            "backend/tests/test_qa_logic.py",
            "backend/tests/test_qa_history_metrics.py",
            "backend/tests/test_qa_privacy.py",
            "backend/tests/test_qa_pipe.py",
            "backend/tests/test_qa_chunk_stages.py",
            "backend/tests/test_qa_candidate.py",
            "backend/tests/test_qa_cases.py",
            "backend/tests/test_qa_control_evidence.py",
            "backend/tests/test_qa_coverage_plan.py",
            "backend/tests/test_qa_metric_evidence.py",
            "backend/tests/test_qa_attachments.py",
            "backend/tests/test_qa_assessment.py",
            "backend/tests/test_qa_acceptance.py",
            "backend/tests/test_qa_recurrence.py",
            "backend/tests/test_qa_retrieval_controls.py",
            "backend/tests/test_qa_evidence.py",
            "backend/tests/test_qa_early_stop.py",
            "backend/tests/test_qa_frozen.py",
            "backend/tests/test_qa_metrics_history.py",
            "backend/tests/test_qa_memory.py",
            "backend/tests/test_qa_memory_controls.py",
            "backend/tests/test_qa_performance.py",
            "backend/tests/test_qa_metrics_operations.py",
            "backend/tests/test_qa_state_signals.py",
            "backend/tests/test_qa_metrics_performance.py",
            "eval/test_agent_reliability.py",
            "eval/test_compression_paired.py",
            "eval/test_runtime36_protocol.py",
            "eval/test_runtime36_runner.py",
            "eval/test_runtime36_ledger.py",
            "eval/test_runtime95.py",
            "eval/test_runtime98_steering.py",
            "eval/test_runtime96_compression.py",
            "eval/test_runtime96_diagnostics.py",
            "eval/test_runtime97_memory.py",
            "eval/test_runtime99.py",
            "eval/test_runtime100_team.py",
            "eval/test_memory53_panel.py",
            "eval/test_memory_evolution56.py",
            "eval/test_memory57_adapter.py",
            "eval/test_memory57_collect.py",
            "eval/test_memory57_prepare.py",
            "eval/test_memory57_protocol.py",
            "eval/test_parse_quality91.py",
            "eval/test_execution_fixtures92.py",
            "eval/test_formula_score.py",
            "eval/test_industry_score.py",
            "eval/test_memory_paired.py",
            "eval/test_rag_rank.py",
            "eval/test_markdown_grep.py",
            "eval/test_rag_score.py",
            "eval/test_rag_transfer.py",
            "eval/test_qasper_evidence.py",
            "eval/test_state_trials.py",
            "eval/test_trial_metrics.py",
            "eval/test_source_audit.py",
            "eval/test_identity67.py",
            "eval/test_content89.py",
            "eval/test_long_evidence09.py",
            "eval/test_luna_responses.py",
            "eval/test_luna_steering.py",
            "eval/test_luna_batch.py",
            "eval/test_luna_lifecycle.py",
            "eval/test_luna_metrics.py",
            "eval/test_holdout_score.py",
            "eval/test_jmlr_cross.py",
            "eval/test_luna_legacy.py",
            "eval/test_luna_memory.py",
            "eval/test_luna_read.py",
            "eval/test_trial_graph.py",
            "eval/test_pilot35.py",
        ),
        frontend_tests=(),
    ),
    ModuleSpec(
        name="guardrails",
        title="架构与运行期护栏",
        description="路由契约、冻结列/字段、依赖白名单、撤回窗口与文档死链检查",
        backend_tests=(
            "backend/tests/test_architecture.py",
            "backend/tests/test_dependencies.py",
            "backend/tests/test_guardrails.py",
            "backend/tests/test_check_docs.py",
        ),
        frontend_tests=(),
    ),
)

OFFLINE_EVALS: tuple[OfflineEvalSpec, ...] = (
    OfflineEvalSpec(
        id="agent-reliability",
        title="重复试验与证据链",
        description="同一 8 题、两版各 3 轮的冻结记录复算，未包含语义判分",
        script="eval/agent_reliability.py",
        args=(),
        required_files=(
            "eval/datasets/research-benchmark.v2.json",
            "eval/baselines/agent-reliability.v1.json",
        ),
        output_kind="stdout_json",
        parser_key="agent_reliability",
        comparability_key="agent-reliability:v1:8x3",
        baseline_id="agent-reliability-v1",
    ),
    OfflineEvalSpec(
        id="rag-scifact",
        title="BEIR SciFact 检索复算",
        description="复核 809 题选型锁与 300 题配对结果。运行成功仅表示复算完成",
        script="eval/rag_score.py",
        args=(),
        required_files=(
            "eval/datasets/rag-protocol.v1.json",
            "eval/baselines/rag-choice.json",
            "eval/baselines/rag-scifact.json",
        ),
        output_kind="stdout_json",
        parser_key="rag_scifact",
        comparability_key="rag-scifact:v1:809+300",
        baseline_id="rag-scifact-v1",
    ),
    OfflineEvalSpec(
        id="rag-transfer",
        title="跨领域 PDF 证据定位复算",
        description="复算前五窗中的标注位置与等预算裁剪，D16 和 H32 分开报告",
        script="eval/rag_transfer.py",
        args=(),
        required_files=(
            "eval/datasets/rag-transfer.v1.json",
            "eval/baselines/rag-choice.json",
            "eval/baselines/rag-transfer.json",
            "eval/datasets/rag-crop.v1.json",
            "eval/baselines/rag-crop.json",
        ),
        output_kind="stdout_json",
        parser_key="rag_transfer",
        comparability_key="rag-transfer:v1:D16+H32",
        baseline_id="rag-transfer-v1",
    ),
    OfflineEvalSpec(
        id="qasper-evidence",
        title="QASPER dev 段落证据检索",
        description="复算 1005 道官方 dev 题的脱敏本地 BM25 对照；原始数据不随仓库分发",
        script="eval/qasper_evidence.py",
        args=(),
        required_files=(
            "eval/datasets/qasper-evidence.v1.protocol.json",
            "eval/baselines/qasper-evidence.v1.json.gz",
        ),
        output_kind="stdout_json",
        parser_key="qasper_evidence",
        comparability_key="qasper-evidence-v1-dev1005-bm25-top5",
        baseline_id="qasper-evidence-v1",
    ),
    OfflineEvalSpec(
        id="industry",
        title="跨行业摘要问答",
        description="复算 112 道可答、16 道拒答与 32 条改写。改写题单列",
        script="eval/industry_score.py",
        args=(),
        required_files=("eval/datasets/industry.v1.json", "eval/baselines/industry.v1.json"),
        output_kind="stdout_json",
        parser_key="industry",
        comparability_key="industry:v1:128+32",
        baseline_id="industry-v1",
    ),
    OfflineEvalSpec(
        id="agent-state",
        title="研究助手动作与最终状态",
        description="在临时库执行脚本模型的 11 条轨迹，另检查 4 条负控",
        script="eval/state_trials.py",
        args=(),
        required_files=("eval/datasets/state-trials.v1.json",),
        output_kind="stdout_json",
        parser_key="state",
        comparability_key="agent-state:v1:11+4",
        baseline_id="agent-state-v1",
    ),
    OfflineEvalSpec(
        id="memory-paired",
        title="新旧版本本地记忆对比",
        description="需要 Git 提交 c4ae3db 与 208dbaa，离线隔离运行两版本",
        script="eval/memory_paired.py",
        args=(),
        required_files=(
            "eval/datasets/memory-check.v1.json",
            "eval/datasets/memory-holdout.v1.json",
            "eval/datasets/memory-paper.v1.json",
            "eval/datasets/memory-field.v1.json",
            "eval/datasets/memory-blind.v1.json",
        ),
        output_kind="stdout_json",
        parser_key="memory_pair",
        comparability_key="memory-paired:v1:104+40",
        baseline_id="memory-paired-v1",
    ),
    OfflineEvalSpec(
        id="compression-paired",
        title="新旧版本压缩对比",
        description="按逐题数字复核已冻结的 14 道工具记录与配对差值",
        script="eval/compression_paired.py",
        args=("--verify-snapshot",),
        required_files=(
            "eval/datasets/compression-snapshot.v1.json",
            "eval/datasets/research-benchmark.v2.json",
        ),
        output_kind="stdout_json",
        parser_key="compression_pair",
        comparability_key="compression-paired:v1:14",
        baseline_id="compression-paired-v1",
        replay_approx_tokens=234506,
    ),
    OfflineEvalSpec(
        id="memory-check",
        title="会话记忆选择（20 题开发集）",
        description="纯离线评测旧提问召回与误报（不调用模型）",
        script="eval/memory_eval.py",
        args=("eval/datasets/memory-check.v1.json",),
        required_files=("eval/datasets/memory-check.v1.json",),
        output_kind="stdout_json",
        parser_key="memory_check",
        comparability_key="memory-check:v1:20",
        baseline_id="memory-check-v1",
    ),
    OfflineEvalSpec(
        id="memory-arena",
        title="会话记忆多策略对照（104 题开发集）",
        description="使用随库冻结语义分数离线比较 8 种记忆策略（不覆盖历史报告）",
        script="eval/memory_arena.py",
        args=("--qa-stdout",),
        required_files=(
            "eval/datasets/memory-check.v1.json",
            "eval/datasets/memory-holdout.v1.json",
            "eval/datasets/memory-paper.v1.json",
            "eval/datasets/memory-field.v1.json",
            "eval/datasets/memory-scores/local-99b4a65.json",
            "eval/datasets/memory-scores/semantic-check-scores.json",
            "eval/datasets/memory-scores/semantic-holdout-scores.json",
            "eval/datasets/memory-scores/semantic-paper-scores.json",
            "eval/datasets/memory-scores/semantic-field-scores.json",
        ),
        output_kind="stdout_json",
        parser_key="memory_arena_dev",
        comparability_key="memory-arena:dev:v1:104",
        baseline_id="memory-arena-dev",
    ),
    OfflineEvalSpec(
        id="memory-arena-blind",
        title="会话记忆盲测离线重放（40 题）",
        description="使用随库冻结分数与历史缓存选择离线重放 40 道盲测题",
        script="eval/memory_arena.py",
        args=(
            "--qa-stdout",
            "--blind",
        ),
        required_files=(
            "eval/datasets/memory-blind.v1.json",
            "eval/datasets/memory-scores/local-99b4a65.json",
            "eval/datasets/memory-scores/semantic-blind-scores.json",
            "eval/datasets/memory-scores/choice-blind.json",
        ),
        output_kind="stdout_json",
        parser_key="memory_arena_blind",
        comparability_key="memory-arena:blind:v1:40",
        baseline_id="memory-arena-blind",
    ),
    OfflineEvalSpec(
        id="numeric-check",
        title="数值证据核验（66 题基线集）",
        description="离线比较数字/检索/引文/逐句四种核对口径（66 合成题）",
        script="eval/numeric_evidence.py",
        args=("eval/datasets/numeric-check.v1.json",),
        required_files=("eval/datasets/numeric-check.v1.json",),
        output_kind="stdout_json",
        parser_key="numeric_evidence",
        comparability_key="numeric-evidence:check:v1:66",
        baseline_id="numeric-check-v1",
    ),
    OfflineEvalSpec(
        id="numeric-challenge",
        title="数值证据换算挑战集（36 题）",
        description="离线评测单位换算、跳过策略与误报控制（36 合成挑战题）",
        script="eval/numeric_evidence.py",
        args=("eval/datasets/numeric-challenge.v1.json",),
        required_files=("eval/datasets/numeric-challenge.v1.json",),
        output_kind="stdout_json",
        parser_key="numeric_evidence",
        comparability_key="numeric-evidence:challenge:v1:36",
        baseline_id="numeric-challenge-v1",
    ),
    OfflineEvalSpec(
        id="numeric-replay",
        title="公开回放数值核验（依赖本机 context 报告）",
        description="读取本机 final_read 与 tools.json 重放公开回答及 11 条人工探针",
        script="eval/numeric_replay.py",
        args=("--cases",),
        required_files=(
            "eval/report/context/tools.json",
            "eval/report/context/final_read.json",
            "eval/report/context/final_read_anchors.json",
            "eval/report/context/compact_pair.v1.json",
        ),
        output_kind="stdout_json",
        parser_key="numeric_replay",
        comparability_key="numeric-replay:probes:v1:11",
        baseline_id="numeric-replay-v1",
    ),
    OfflineEvalSpec(
        id="team-contrast",
        title="检索宽度/拆题/协作对照（15 题 62 段）",
        description="规则代理离线对照 one3 / wide6 / pooled / team 四组证据损耗",
        script="eval/team_contrast.py",
        args=("--cases",),
        required_files=(
            "eval/datasets/team-contrast.v1.json",
            "eval/datasets/research-benchmark.v2.json",
        ),
        output_kind="stdout_json",
        parser_key="team_contrast",
        comparability_key="team-contrast:v1:15",
        baseline_id="team-contrast-v1",
    ),
    OfflineEvalSpec(
        id="annotation",
        title="批注字框定位（32 合成情形 × 4 旋转）",
        description="纯离线合成 PDF 检验边界匹配、歧义拒绝与四向旋转一致性",
        script="eval/annotation_eval.py",
        args=("--check",),
        required_files=(),
        output_kind="stdout_json",
        parser_key="annotation_synthetic",
        comparability_key="annotation:synthetic:v1:32",
        baseline_id="annotation-synthetic",
    ),
    OfflineEvalSpec(
        id="annotation-papers",
        title="批注字框定位（含本机 8 篇公开论文 1152 行）",
        description="合成 32 题 + 本机 8 篇公开 PDF 整行字框定位校验",
        script="eval/annotation_eval.py",
        args=("--papers", "--check"),
        required_files=(),
        output_kind="stdout_json",
        parser_key="annotation_papers",
        comparability_key="annotation:papers:v1:1152",
        baseline_id="annotation-papers",
        needs_local_pdfs=True,
    ),
    OfflineEvalSpec(
        id="compression",
        title="工具输出上下文压缩回放（14 题 111 次调用）",
        description="复用本机 tools.json 离线对比 6 种压缩策略的证据保留与估算体积",
        script="eval/context_eval.py",
        args=("--qa-stdout",),
        required_files=(
            "eval/datasets/research-benchmark.v2.json",
            "eval/report/context/tools.json",
        ),
        output_kind="stdout_json",
        parser_key="compression",
        comparability_key="compression:holdout:v2:14",
        baseline_id="compression-holdout",
        replay_approx_tokens=243504,
        replay_note="回放估算值（文本长度近似，不触发任何模型调用）",
    ),
    OfflineEvalSpec(
        id="rank-replay",
        title="检索预算排序回放（dev/holdout 冻结候选）",
        description="复用本机 rank-candidates.json 离线比较预算取舍策略",
        script="eval/rank_replay.py",
        args=("--qa-stdout",),
        required_files=(
            "eval/datasets/research-benchmark.v2.json",
            "eval/report/context/rank-candidates.json",
        ),
        output_kind="stdout_json",
        parser_key="rank_replay",
        comparability_key="rank-replay:holdout-1800:v2:11",
        baseline_id="rank-replay-holdout-1800",
        replay_approx_tokens=1758,
        replay_note="单题平均上下文预算估算（离线回放，不触发模型调用）",
    ),
    OfflineEvalSpec(
        id="passages",
        title="长页连续精读覆盖（9 篇 307 页 51 条证据）",
        description="依赖本机 eval/runs/hybrid 快照验证单次与连续窗口精读覆盖",
        script="eval/passage_eval.py",
        args=("--qa-stdout",),
        required_files=(
            "eval/datasets/research-benchmark.v2.json",
            *HYBRID_RUN_FILES_9,
        ),
        output_kind="stdout_json",
        parser_key="passages",
        comparability_key="passages:v2:51",
        baseline_id="passages-v2",
    ),
    OfflineEvalSpec(
        id="edit-bench",
        title="编辑期检索与延迟基准（9 篇 144 改 + 20 语义题）",
        description="依赖本机 hybrid 快照与随库冻结语义分数，测量直接查找/索引/缓存对比",
        script="eval/edit_bench.py",
        args=("--qa-stdout",),
        required_files=(
            "eval/datasets/research-benchmark.v2.json",
            "eval/datasets/revision.v1.json",
            "eval/datasets/revision-scores.v1.json",
            *HYBRID_RUN_FILES_9,
        ),
        output_kind="stdout_json",
        parser_key="edit_bench",
        comparability_key="edit-bench:v1:144+20",
        baseline_id="edit-bench-v1",
    ),
    OfflineEvalSpec(
        id="search-bench",
        title="BM25 倒排检索延迟与确定性（8 篇 3059 块，3 轮）",
        description="依赖本机 hybrid 快照隔离测量 SQLite BM25 3 轮冷/热查询耗时与指纹一致（与基线同口径）",
        script="eval/search_bench.py",
        args=("--qa-stdout", "--rounds", "3", "--pairs", "0", "--label", "after"),
        required_files=(
            "eval/datasets/research-benchmark.v2.json",
            *HYBRID_RUN_FILES_9,
        ),
        output_kind="stdout_json",
        parser_key="search_bench",
        comparability_key="search-bench:v1:8docs-22q",
        baseline_id="search-bench-bm25",
    ),
    OfflineEvalSpec(
        id="chunking",
        title="阶段 1 切块对照 A/B/C/D（8 篇 10 题）",
        description="依赖本机 hybrid 快照重算 Stage 1 四策略切块指标与归因",
        script="eval/chunking_eval.py",
        args=("--qa-stdout",),
        required_files=(
            "eval/datasets/chunking-pilot.v1.json",
            *HYBRID_RUN_FILES_8,
        ),
        output_kind="stdout_json",
        parser_key="chunking",
        comparability_key="stage1-chunking:v1:9answer",
        baseline_id="stage1-chunking-v1",
    ),
    OfflineEvalSpec(
        id="reproduction",
        title="论文复算实验（真实 ASGI + 本机 Docker 沙箱）",
        description="离线运行 2 条内置论文数值复算用例（无 LLM 调用，需本机 Docker 与镜像）",
        script="eval/reproduction_eval.py",
        args=("--cases",),
        required_files=(
            "eval/datasets/scaled-dot-product.v1.md",
            "backend/tests/fixtures/attention-recheck.md",
        ),
        output_kind="stdout_json",
        parser_key="reproduction",
        comparability_key="reproduction:docker:v1:2",
        baseline_id="reproduction-docker",
        needs_docker=True,
    ),
)

PAID_PREVIEWS: tuple[PaidPreviewSpec, ...] = (
    PaidPreviewSpec(
        id="live:agent-holdout",
        title="Stage 3 研究 Agent 盲测全量（14 题）",
        script="eval/agent_eval.py",
        example_args=(
            "--dataset",
            "eval/datasets/research-benchmark.v2.json",
            "--split",
            "holdout",
        ),
        estimated_tokens_min=380_000,
        estimated_tokens_max=650_000,
        estimate_basis="基于 eval/report/holdout_agent/SUMMARY.md 历史实测：14 题共 489,596 tokens（均 34,971/题，max_steps=6）",
        unknown_factors=(
            "reasoning/thinking tokens 随上游模型波动",
            "网络抖动与上游重试可能增加实际请求数",
            "本地统计 token 数不等于厂商账单费用（未含单价/缓存折扣/汇率）",
            "脚本未内建硬性 token 熔断上限",
        ),
        prerequisites=(
            "本机已配置可用 LLM、Embedding、Rerank 服务与凭证",
            "本地 eval/runs/hybrid 快照与向量缓存或一次性 PostgreSQL 测试库",
            "需在脚本侧实现硬 token 熔断后才可开放通过统一入口执行",
        ),
        historical_model_tokens=489_596,
        historical_baseline_id="stage3-agent-holdout",
    ),
    PaidPreviewSpec(
        id="live:agent-dev",
        title="Stage 3 研究 Agent 开发集（10 题）",
        script="eval/agent_eval.py",
        example_args=(
            "--dataset",
            "eval/datasets/chunking-pilot.v1.json",
        ),
        estimated_tokens_min=200_000,
        estimated_tokens_max=400_000,
        estimate_basis="基于 eval/report/agent/SUMMARY.md 历史实测：10 题共 272,202 tokens（均 27,220/题）",
        unknown_factors=(
            "上游模型输出长度与步数波动",
            "本地统计 token 数不等于实际账单费用",
            "脚本未内建硬性 token 熔断上限",
        ),
        prerequisites=(
            "本机已配置可用 LLM、Embedding、Rerank 服务",
            "需在脚本侧实现硬 token 熔断后才可开放执行",
        ),
        historical_model_tokens=272_202,
        historical_baseline_id="stage3-agent-dev",
    ),
    PaidPreviewSpec(
        id="live:hybrid-qa",
        title="Stage 2 混合检索 + QA 质检（线上向量/重排/LLM）",
        script="eval/hybrid_eval.py",
        example_args=("--with-qa",),
        estimated_tokens_min=None,
        estimated_tokens_max=None,
        estimate_basis="向量与重排命中缓存时仅消耗 QA 生成与评审 LLM；缓存未命中时会全量重建向量，历史未记录独立 token 上限",
        unknown_factors=(
            "缓存命中率与 QA 评审 LLM 输出长度未知，无法给出可靠上限",
            "Embedding / Rerank 计费口径按输入块数或字符计费，非标准 chat token",
            "脚本未内建硬性 token 熔断上限",
        ),
        prerequisites=(
            "本机已配置 Embedding/Rerank/LLM 服务",
            "需补充缓存缺口估算与硬 token 上限后才可开放执行",
        ),
        historical_model_tokens=None,
        historical_baseline_id="stage2-hybrid-dev",
    ),
    PaidPreviewSpec(
        id="live:memory-arena-blind",
        title="会话记忆 40 题盲测实时 LLM 选择",
        script="eval/memory_arena.py",
        example_args=("--blind", "--live"),
        estimated_tokens_min=12_000,
        estimated_tokens_max=35_000,
        estimate_basis="40 题按 batch=5 共 8 批短提问片段（单批约 1.5k–4k tokens），历史存在 1 批超时",
        unknown_factors=(
            "批量调用超时后重跑次数未知",
            "本地估算 token 不等于实际计费金额",
            "脚本未内建硬性 token 熔断上限",
        ),
        prerequisites=(
            "本机已配置 Chat LLM 服务",
            "日常回归请改用离线重放 --eval memory-arena-blind（0 新 token）",
        ),
        historical_model_tokens=None,
        historical_baseline_id="memory-arena-blind",
    ),
    PaidPreviewSpec(
        id="live:memory-semantic",
        title="会话记忆合成题实时 Embedding 打分",
        script="eval/memory_semantic.py",
        example_args=("--live",),
        estimated_tokens_min=None,
        estimated_tokens_max=None,
        estimate_basis="5 个切分共约 1,142 条短文本输入 Embedding 服务，历史未记录服务端 token 账单",
        unknown_factors=(
            "Embedding 服务端 token 计费口径未知",
            "脚本未内建硬性 token 上限",
        ),
        prerequisites=(
            "本机已配置 Embedding 服务",
            "日常回归请直接使用随库冻结分数（--eval memory-arena，0 新 token）",
        ),
        historical_model_tokens=None,
        historical_baseline_id="memory-arena-dev",
    ),
    PaidPreviewSpec(
        id="live:final-read",
        title="压缩策略配对真实模型末轮阅读",
        script="eval/final_read.py",
        example_args=("--live",),
        estimated_tokens_min=60_000,
        estimated_tokens_max=180_000,
        estimate_basis="对压缩后的工具上下文发起末轮配对生成，受压缩策略与回答长度影响",
        unknown_factors=(
            "各策略最终输出长度与上游推理 token 未知",
            "脚本未内建硬性 token 熔断上限",
        ),
        prerequisites=(
            "本机已配置 LLM 服务与 eval/report/context/tools.json",
            "离线压缩对照请改用 --eval compression（0 新 token）",
        ),
        historical_model_tokens=None,
        historical_baseline_id="compression-holdout",
    ),
)

MODULE_BY_NAME: dict[str, ModuleSpec] = {m.name: m for m in LOGIC_MODULES}
# 单独登记候选。只有 OFFLINE_EVALS 有归档基线。
RESEARCH_GOAL = OfflineEvalSpec(
    id="research-goal",
    title="跨文件核对与审批写入（脚本演练）",
    description="临时 SQLite 与真实文件，按题检查研究任务终态和三项负控",
    script="eval/research_goal.py",
    args=(),
    required_files=("eval/datasets/research-goal.v1.json",),
    output_kind="stdout_json",
    comparability_key="note.v1",
)
EVAL_BY_ID = {e.id: e for e in (*OFFLINE_EVALS, RESEARCH_GOAL)}
PAID_BY_ID: dict[str, PaidPreviewSpec] = {p.id: p for p in PAID_PREVIEWS}


def discover_test_files(root: Path = REPO_ROOT) -> tuple[list[str], list[str]]:
    """动态枚举磁盘上全部 eval/test_*.py、backend/tests/test_*.py 与 frontend/tests/*.test.mjs。"""
    backend = sorted(
        p.relative_to(root).as_posix()
        for directory in (root / "backend" / "tests", root / "eval")
        for p in directory.glob("test_*.py")
    )
    frontend = sorted(
        p.relative_to(root).as_posix() for p in (root / "frontend" / "tests").glob("*.test.mjs")
    )
    return backend, frontend


def registered_test_files() -> tuple[set[str], set[str]]:
    """返回登记表中所有后端与前端测试文件集合。"""
    backend = {path for mod in LOGIC_MODULES for path in mod.backend_tests}
    frontend = {path for mod in LOGIC_MODULES for path in mod.frontend_tests}
    return backend, frontend
