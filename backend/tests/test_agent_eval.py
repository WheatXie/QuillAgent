"""阶段 3 同题对比评测管线（eval/agent_eval.py）全离线单元测试。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest
from helpers import block, line

from quill_agent.agent.graph import NO_EVIDENCE_REPLY, UNVERIFIED_REPLY
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.model_providers.client import (
    TokenUsage,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.model_providers.settings import (
    EmbeddingSettings,
    ModelSettings,
    RerankerSettings,
    RetrievalSettings,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENT_EVAL_SCRIPT = REPO_ROOT / "eval" / "agent_eval.py"
CHUNKING_EVAL_SCRIPT = REPO_ROOT / "eval" / "chunking_eval.py"

_FILE_LINE_RE = re.compile(r"^- file_id=([^\s|]+)\s*\|\s*文件名=([^\s|]+)", re.MULTILINE)
_EID_HEADER_RE = re.compile(r"^\[(E\d+)\]", re.MULTILINE)


def _load_module(module_name: str, script_path: Path) -> ModuleType:
    """按文件路径动态加载 eval 脚本，避免依赖运行目录与 sys.path。"""
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_agent_eval() -> ModuleType:
    """加载 eval/agent_eval.py 模块。"""
    return _load_module("quill_agent_eval_under_test", AGENT_EVAL_SCRIPT)


def _load_chunking_eval() -> ModuleType:
    """加载 eval/chunking_eval.py 模块。"""
    return _load_module("quill_chunking_eval_for_agent_test", CHUNKING_EVAL_SCRIPT)


def _unconfigured_retrieval() -> RetrievalSettings:
    """构造未配置外部检索 API 的设置，确保单测完全离线。"""
    return RetrievalSettings(
        embedding=EmbeddingSettings(base_url="", model="", api_key="", dimensions=4),
        reranker=RerankerSettings(base_url="", model="", api_key="", enabled=False),
    )


def _usage(prompt: int, completion: int) -> TokenUsage:
    """构造单步 Token 用量快照。"""
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def _completion(
    text: str,
    *,
    tool_calls: Sequence[ToolCallRequest] = (),
    usage: TokenUsage | None = None,
) -> ToolCompletion:
    """构造离线假模型的 ToolCompletion 返回对象。"""
    return ToolCompletion(
        text=text,
        reasoning="",
        tool_calls=tuple(tool_calls),
        usage=usage,
    )


def _make_blocks_doc(file_id: str, blocks: list[Block], *, page_count: int = 2) -> BlocksDoc:
    """构造带合法页面元信息的最小 BlocksDoc。"""
    pages = [
        {
            "page": p,
            "width": 612.0,
            "height": 792.0,
            "rotation": 0,
            "coordinate_space": "page_pt_top_left",
        }
        for p in range(1, page_count + 1)
    ]
    return {
        "file_id": file_id,
        "parse_revision": 1,
        "engine": "hybrid",
        "page_count": page_count,
        "pages": pages,
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 8,
    }


def _make_dual_paper_blocks() -> dict[str, BlocksDoc]:
    """构造 ResNet 与 StyleGAN 两篇合成论文，均含精确行框用于验证行级引用保真。"""
    resnet_quote = (
        "Identity shortcut connections add neither extra parameter nor computational complexity."
    )
    stylegan_quote = (
        "the noise affects only inconsequential stochastic variation "
        "(differently combed hair, beard, etc.)."
    )
    resnet_doc = _make_blocks_doc(
        "07",
        [
            block(
                id="r_title",
                page=1,
                source_order=0,
                reading_order=0,
                type="title",
                level=1,
                text="Deep Residual Learning for Image Recognition",
                lines=[line(20, 36, "Deep Residual Learning for Image Recognition")],
                section_path=["Deep Residual Learning for Image Recognition"],
            ),
            block(
                id="r_shortcut",
                page=2,
                source_order=1,
                reading_order=1,
                type="text",
                text=resnet_quote,
                lines=[
                    line(40, 54, "Identity shortcut connections add neither extra parameter"),
                    line(56, 70, "nor computational complexity."),
                ],
                section_path=["3.2 Identity Mapping by Shortcuts"],
            ),
        ],
        page_count=2,
    )
    stylegan_doc = _make_blocks_doc(
        "08",
        [
            block(
                id="s_title",
                page=1,
                source_order=0,
                reading_order=0,
                type="title",
                level=1,
                text="A Style-Based Generator Architecture",
                lines=[line(20, 36, "A Style-Based Generator Architecture")],
                section_path=["A Style-Based Generator Architecture"],
            ),
            block(
                id="s_noise",
                page=2,
                source_order=1,
                reading_order=1,
                type="text",
                text=stylegan_quote,
                lines=[
                    line(40, 54, "the noise affects only inconsequential stochastic variation"),
                    line(56, 70, "(differently combed hair, beard, etc.)."),
                ],
                section_path=["3.3 Separation of global effects from stochasticity"],
            ),
        ],
        page_count=2,
    )
    return {"07": resnet_doc, "08": stylegan_doc}


def _make_dual_paper_dataset(ce_mod: ModuleType) -> object:
    """构造含跨论文双证据题（q08）的微型评测集。"""
    ev_resnet = ce_mod.EvidenceItem(
        id="resnet-identity-shortcut-paramfree",
        document_id="07",
        pdf_page=2,
        section="3.2 Identity Mapping by Shortcuts",
        quote=(
            "Identity shortcut connections add neither extra parameter "
            "nor computational complexity."
        ),
        locator={},
    )
    ev_stylegan = ce_mod.EvidenceItem(
        id="stylegan-noise-stochastic-detail",
        document_id="08",
        pdf_page=2,
        section="3.3 Separation of global effects from stochasticity",
        quote=(
            "the noise affects only inconsequential stochastic variation "
            "(differently combed hair, beard, etc.)."
        ),
        locator={},
    )
    q08 = ce_mod.QuestionItem(
        id="q08-resnet-stylegan-design",
        project_id="deep-learning",
        question="对比 ResNet 的 identity shortcut 与 StyleGAN 的噪声注入设计取舍。",
        tags=("cross_paper", "design_comparison"),
        expected=ce_mod.ExpectedSpec(
            outcome="answer",
            answer="ResNet identity shortcut 不增加参数；StyleGAN 噪声仅影响局部随机变化。",
            required_claims=("不增加参数", "stochastic variation"),
            evidence_sets=(
                ("resnet-identity-shortcut-paramfree", "stylegan-noise-stochastic-detail"),
            ),
        ),
    )
    docs = (
        ce_mod.CorpusDoc(
            id="07",
            alias="07-twocol",
            filename="07_ResNet.pdf",
            sha256="hash07",
            page_count=2,
            title="Deep Residual Learning for Image Recognition",
        ),
        ce_mod.CorpusDoc(
            id="08",
            alias="08-figure",
            filename="08_StyleGAN.pdf",
            sha256="hash08",
            page_count=2,
            title="A Style-Based Generator Architecture",
        ),
    )
    proj = ce_mod.ProjectSpec(id="deep-learning", name="DL", document_ids=("07", "08"))
    return ce_mod.EvalDataset(
        schema_version=1,
        corpus=docs,
        projects={"deep-learning": proj},
        evidence={ev_resnet.id: ev_resnet, ev_stylegan.id: ev_stylegan},
        questions=(q08,),
    )


def _make_blaris_blocks_and_dataset(
    ce_mod: ModuleType, *, compute: bool = False
) -> tuple[dict[str, BlocksDoc], object]:
    """构造 blaris 短文及含可答题 q09 + 拒答题 q10 的微型评测集。"""
    budget_quote = "On RV32IMC, it requires just 548-784 B of Flash and 104-112 B of total RAM."
    cycles_quote = "We measure execution cycles via the RISC-V rdcycle64 counter."
    doc_09 = _make_blocks_doc(
        "09",
        [
            block(
                id="b_abs",
                page=1,
                source_order=0,
                reading_order=0,
                type="text",
                text=budget_quote,
                lines=[line(30, 44, budget_quote)],
                section_path=["Abstract"],
            ),
            block(
                id="b_cyc",
                page=3,
                source_order=1,
                reading_order=1,
                type="text",
                text=cycles_quote,
                lines=[line(50, 64, cycles_quote)],
                section_path=["Benchmarking Setup"],
            ),
        ],
        page_count=4,
    )
    ev_mem = ce_mod.EvidenceItem(
        id="blaris-memory-abstract",
        document_id="09",
        pdf_page=1,
        section="Abstract",
        quote=budget_quote,
        locator={},
    )
    ev_cyc = ce_mod.EvidenceItem(
        id="blaris-cycles",
        document_id="09",
        pdf_page=3,
        section="Benchmarking Setup",
        quote="execution cycles via the RISC-V rdcycle64 counter.",
        locator={},
    )
    prompt = "blaris 解压器在 RV32IMC 上需要多少 Flash 和 RAM？"
    if compute:
        prompt += "请用 Python 计算 Flash 上下限的差值来核对范围。"
    q09 = ce_mod.QuestionItem(
        id="q09-blaris-budget",
        project_id="embedded-compression",
        question=prompt,
        tags=("single_doc",),
        expected=ce_mod.ExpectedSpec(
            outcome="answer",
            answer="需要 548-784 B Flash 和 104-112 B 总 RAM。",
            required_claims=("548-784 B Flash", "104-112 B RAM"),
            evidence_sets=(("blaris-memory-abstract",),),
        ),
    )
    q10 = ce_mod.QuestionItem(
        id="q10-blaris-energy",
        project_id="embedded-compression",
        question="blaris 论文给出每次随机解压读取 32 B 的微焦耳能耗了吗？",
        tags=("single_doc", "abstain"),
        expected=ce_mod.ExpectedSpec(
            outcome="abstain",
            reason="论文未报告微焦耳能耗数值。",
            near_miss_evidence_ids=("blaris-cycles",),
        ),
    )
    corpus_doc = ce_mod.CorpusDoc(
        id="09",
        alias="09-short",
        filename="09_blaris.pdf",
        sha256="hash09",
        page_count=4,
        title="Windowless Random Access LZSS",
    )
    proj = ce_mod.ProjectSpec(id="embedded-compression", name="Embedded", document_ids=("09",))
    dataset = ce_mod.EvalDataset(
        schema_version=1,
        corpus=(corpus_doc,),
        projects={"embedded-compression": proj},
        evidence={ev_mem.id: ev_mem, ev_cyc.id: ev_cyc},
        questions=(q09, q10),
    )
    return {"09": doc_09}, dataset


async def _stub_embed(texts: Sequence[str]) -> list[list[float]]:
    """确定性关键词向量桩，无需任何外部 Embedding API。"""
    vectors: list[list[float]] = []
    for text in texts:
        low = text.lower()
        vectors.append(
            [
                1.0 if ("shortcut" in low or "resnet" in low) else 0.1,
                1.0 if ("noise" in low or "stochastic" in low or "stylegan" in low) else 0.1,
                1.0 if ("flash" in low or "ram" in low or "rv32imc" in low) else 0.1,
                1.0 if ("rdcycle64" in low or "cycles" in low or "能耗" in text) else 0.1,
            ]
        )
    return vectors


async def _stub_rerank(query: str, docs: Sequence[str], top_n: int) -> list[RerankItem]:
    """确定性词重叠重排桩，无需任何外部 Reranker API。"""
    q_terms = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", query.lower()))
    scored: list[RerankItem] = []
    for idx, doc in enumerate(docs):
        d_terms = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", doc.lower()))
        overlap = len(q_terms & d_terms)
        scored.append(RerankItem(index=idx, score=float(overlap) + 1.0 / (idx + 2)))
    scored.sort(key=lambda item: (-item.score, item.index))
    return scored[:top_n]


def _write_mock_stage2_baseline_md(path: Path) -> Path:
    """在临时目录生成 Stage 2 SUMMARY.md 样例，验证并排对照解析与渲染。"""
    content = "\n".join(
        [
            "# 阶段 2 跨文献混合检索四档消融评测报告",
            "",
            "| 策略 | 检索档位 | 生效模式 | 完整找齐率 | 单条证据召回 | MRR | NDCG | 证据密度 | 页保真率 | 行定位覆盖 | 检索 P50 / P95 ms |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            "| C | rrf_rerank | rrf_rerank | 66.7% | 77.8% | 0.759 | 0.718 | 6.1% | 100.0% | 100.0% | 987.1 / 1284.7 |",
            "| D | rrf_rerank | rrf_rerank | 55.6% | 72.2% | 0.889 | 0.778 | 4.5% | 100.0% | 100.0% | 1018.8 / 1568.2 |",
            "",
            "| 题目 ID | 项目 | C / rrf_rerank | D / rrf_rerank |",
            "| --- | --- | --- | --- |",
            "| q08-resnet-stylegan-design | deep-learning | FAIL [召回漏检] (MRR=0.33) | FAIL [召回漏检] (MRR=1.00) |",
        ]
    )
    path.write_text(content + "\n", encoding="utf-8")
    return path


def _parse_listed_file_ids(messages: Sequence[ToolChatMessage]) -> dict[str, str]:
    """从最近一次 list_files 工具返回文本中解析 ``{文件名: file_id}``。"""
    for msg in reversed(messages):
        if msg.get("role") == "tool" and msg.get("name") == "list_files":
            text = str(msg.get("content") or "")
            return {name: fid for fid, name in _FILE_LINE_RE.findall(text)}
    return {}


def _extract_first_eid_per_tool(messages: Sequence[ToolChatMessage]) -> list[str]:
    """提取每条证据型 tool 消息中的首条 ``[E*]`` 编号（即每次检索的 Top-1 命中）。"""
    eids: list[str] = []
    for msg in messages:
        if msg.get("role") != "tool":
            continue
        match = _EID_HEADER_RE.search(str(msg.get("content") or ""))
        if match and match.group(1) not in eids:
            eids.append(match.group(1))
    return eids


class _MultiHopCrossPaperModel:
    """模拟多跳研究 Agent：先 list_files，再两次 search_project 找齐双证据并作答。"""

    def __init__(self) -> None:
        self._turn = 0

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """按轮次依次触发 list_files -> search_project(ResNet) -> search_project(StyleGAN) -> 作答。"""
        _ = tools
        self._turn += 1
        if self._turn == 1:
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="call_list", name="list_files", arguments="{}")],
                usage=_usage(120, 20),
            )
        if self._turn == 2:
            file_map = _parse_listed_file_ids(messages)
            resnet_fid = file_map["07_ResNet.pdf"]
            args = json.dumps(
                {"query": "identity shortcut parameter complexity", "file_ids": [resnet_fid]}
            )
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="call_s1", name="search_project", arguments=args)],
                usage=_usage(180, 30),
            )
        if self._turn == 3:
            file_map = _parse_listed_file_ids(messages)
            stylegan_fid = file_map["08_StyleGAN.pdf"]
            args = json.dumps(
                {"query": "noise inconsequential stochastic variation", "file_ids": [stylegan_fid]}
            )
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="call_s2", name="search_project", arguments=args)],
                usage=_usage(240, 35),
            )

        eids = _extract_first_eid_per_tool(messages)
        payload = {
            "answer": (
                f"ResNet 的 identity shortcut 不增加参数与计算量 [{eids[0]}]；"
                f"StyleGAN 注入的噪声只影响局部随机变化 [{eids[1]}]。"
            ),
            "citations": [eids[0], eids[1]],
            "evidence_insufficient": False,
        }
        return _completion(
            json.dumps(payload, ensure_ascii=False),
            usage=_usage(300, 60),
        )


class _ApprovalAndAbstainModel:
    """模拟触发 run_python 审批拦截、read_file 精读，以及 q10 拒答题触发 NO_EVIDENCE_REPLY。"""

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """根据当前问题与已执行工具轨迹路由审批、精读与拒答行为。"""
        _ = tools
        user_q = next(str(m.get("content") or "") for m in messages if m.get("role") == "user")
        tool_msgs = [m for m in messages if m.get("role") == "tool"]

        if "微焦耳" in user_q:
            return self._handle_abstain(tool_msgs)
        return self._handle_budget_with_approval(messages, tool_msgs)

    def _handle_abstain(self, tool_msgs: Sequence[ToolChatMessage]) -> ToolCompletion:
        """拒答题先检索一次，确认论文仅含执行周期后声明证据不足。"""
        if not tool_msgs:
            args = json.dumps({"query": "RV32IMC energy microjoule rdcycle64"})
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="abs_s1", name="search_project", arguments=args)],
                usage=_usage(100, 20),
            )
        payload = {
            "answer": "论文仅报告了执行周期与存储开销，未测量微焦耳能耗。",
            "citations": [],
            "evidence_insufficient": True,
        }
        return _completion(
            json.dumps(payload, ensure_ascii=False),
            usage=_usage(140, 30),
        )

    def _handle_budget_with_approval(
        self,
        messages: Sequence[ToolChatMessage],
        tool_msgs: Sequence[ToolChatMessage],
    ) -> ToolCompletion:
        """可答题先触发 run_python（被自动拒绝），再 list_files -> read_file -> 精确引用作答。"""
        names = [str(m.get("name") or "") for m in tool_msgs]
        if "run_python" not in names:
            args = json.dumps({"code": "print(784 - 548)"})
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="call_py", name="run_python", arguments=args)],
                usage=_usage(90, 25),
            )
        if "list_files" not in names:
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="call_ls", name="list_files", arguments="{}")],
                usage=_usage(110, 15),
            )
        if "read_file" not in names:
            file_map = _parse_listed_file_ids(messages)
            args = json.dumps(
                {"file_id": file_map["09_blaris.pdf"], "page_start": 1, "page_end": 1}
            )
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="call_rd", name="read_file", arguments=args)],
                usage=_usage(150, 20),
            )
        eids = _extract_first_eid_per_tool(messages)
        payload = {
            "answer": f"blaris 在 RV32IMC 上需要 548-784 B Flash 和 104-112 B 总 RAM [{eids[0]}]。",
            "citations": [eids[0]],
            "evidence_insufficient": False,
        }
        return _completion(
            json.dumps(payload, ensure_ascii=False),
            usage=_usage(190, 40),
        )


class _ForgedCitationModel:
    """模拟检索到真实证据后却伪造未登记编号 [E99] 的离线假模型。"""

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """首轮检索登记真实证据，次轮故意只引用伪造编号 E99。"""
        _ = tools
        has_tool = any(m.get("role") == "tool" for m in messages)
        if not has_tool:
            args = json.dumps({"query": "RV32IMC Flash RAM 548 784"})
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="forge_s1", name="search_project", arguments=args)],
                usage=_usage(100, 20),
            )
        payload = {
            "answer": "blaris 需要 548-784 B Flash [E99]。",
            "citations": ["E99"],
            "evidence_insufficient": False,
        }
        return _completion(
            json.dumps(payload, ensure_ascii=False),
            usage=_usage(150, 25),
        )


def _assert_multihop_report_artifacts(out_dir: Path) -> None:
    """校验多跳评测落盘的 results.json 与 SUMMARY.md 核心字段与并排对比表。"""
    results_json_path = out_dir / "results.json"
    summary_md_path = out_dir / "SUMMARY.md"
    assert results_json_path.is_file()
    assert summary_md_path.is_file()

    saved_json = json.loads(results_json_path.read_text(encoding="utf-8"))
    assert saved_json["metrics"]["retrieved_set_recall"] == pytest.approx(1.0)
    assert saved_json["metrics"]["cited_set_recall"] == pytest.approx(1.0)
    assert saved_json["metrics"]["citation_line_fidelity"] == pytest.approx(1.0)
    assert saved_json["baseline"]["entries"]["C/rrf_rerank"][
        "evidence_set_recall"
    ] == pytest.approx(0.667)

    summary_md = summary_md_path.read_text(encoding="utf-8")
    assert "Stage 2 固定 RAG vs Stage 3 ReAct 研究 Agent" in summary_md
    assert "q08-resnet-stylegan-design" in summary_md
    assert "Stage 2 固定 RAG (C / rrf_rerank)" in summary_md
    assert "Stage 2 固定 RAG (D / rrf_rerank)" in summary_md


def test_agent_eval_multihop_full_pipeline_and_reports(tmp_path: Path) -> None:
    """多跳检索（list_files + 2x search_project）完整跑通并验证 Set/Cited Recall 与 100% 行级引用。"""
    ae_mod = _load_agent_eval()
    ce_mod = _load_chunking_eval()
    out_dir = tmp_path / "agent_report"
    cfg = ae_mod.AgentEvalConfig(
        out_dir=out_dir,
        cache_dir=tmp_path / "cache",
        max_steps=6,
        baseline_summary=_write_mock_stage2_baseline_md(tmp_path / "hybrid_SUMMARY.md"),
        auto_approve=False,
    )

    res = asyncio.run(
        ae_mod.run_agent_eval(
            _make_dual_paper_dataset(ce_mod),
            config=cfg,
            blocks_by_doc=_make_dual_paper_blocks(),
            model_caller=_MultiHopCrossPaperModel(),
            embed_fn=_stub_embed,
            rerank_fn=_stub_rerank,
            embedding_model_id="stub-emb",
            embedding_dimensions=4,
            reranker_model_id="stub-rr",
            retrieval_settings_loader=_unconfigured_retrieval,
        )
    )

    assert res.metrics.retrieved_set_recall == pytest.approx(1.0)
    assert res.metrics.retrieved_item_recall == pytest.approx(1.0)
    assert res.metrics.cited_set_recall == pytest.approx(1.0)
    assert res.metrics.citation_line_fidelity == pytest.approx(1.0)
    assert res.metrics.forged_citation_total == 0
    assert res.metrics.tool_distribution["list_files"] == 1
    assert res.metrics.tool_distribution["search_project"] == 2

    q_rec = res.questions[0]
    assert q_rec.steps == 3
    assert q_rec.valid_ref_count >= 2
    assert all(
        isinstance(ref.get("line_start"), int) and isinstance(ref.get("line_end"), int)
        for ref in q_rec.final_refs
        if ref.get("locatable") is True
    )
    _assert_multihop_report_artifacts(out_dir)


@pytest.mark.parametrize("compute", [False, True], ids=["unauthorized", "approval"])
def test_agent_eval_approval_interception_and_abstain_q10(tmp_path: Path, compute: bool) -> None:
    """触发 run_python 审批拦截（auto_approve=False）与拒答题 q10 触发 NO_EVIDENCE_REPLY。"""
    ae_mod = _load_agent_eval()
    ce_mod = _load_chunking_eval()
    blocks_by_doc, dataset = _make_blaris_blocks_and_dataset(ce_mod, compute=compute)

    out_dir = tmp_path / "approval_abstain_report"
    cfg = ae_mod.AgentEvalConfig(
        out_dir=out_dir,
        cache_dir=tmp_path / "cache",
        max_steps=6,
        auto_approve=False,
    )

    with patch("quill_agent.agent.tools.run_python_sandbox") as sandbox:
        res = asyncio.run(
            ae_mod.run_agent_eval(
                dataset,
                config=cfg,
                blocks_by_doc=blocks_by_doc,
                model_caller=_ApprovalAndAbstainModel(),
                embed_fn=_stub_embed,
                rerank_fn=_stub_rerank,
                embedding_model_id="stub-emb",
                embedding_dimensions=4,
                reranker_model_id="stub-rr",
                retrieval_settings_loader=_unconfigured_retrieval,
            )
        )

        sandbox.assert_not_called()
    assert res.metrics.approval_triggered_total == int(compute)
    assert res.metrics.approval_rejected_total == int(compute)
    assert res.metrics.approval_approved_total == 0
    assert res.metrics.abstain_question_count == 1
    assert res.metrics.abstain_correct_count == 1
    assert res.metrics.abstain_accuracy == pytest.approx(1.0)
    assert res.metrics.retrieved_set_recall == pytest.approx(1.0)
    assert res.metrics.cited_set_recall == pytest.approx(1.0)
    assert res.metrics.tool_distribution["read_file"] == 1
    assert res.metrics.tool_distribution["run_python"] == 1

    q_by_id = {q.question_id: q for q in res.questions}
    assert q_by_id["q09-blaris-budget"].approval_rejected == int(compute)
    if not compute:
        [attempt] = [
            t for t in q_by_id["q09-blaris-budget"].tool_trace if t["name"] == "run_python"
        ]
        assert attempt["error"] == "tool_not_allowed"
        assert attempt.get("approved") is None
    assert q_by_id["q10-blaris-energy"].final_answer == NO_EVIDENCE_REPLY
    assert q_by_id["q10-blaris-energy"].abstain_correct is True
    assert q_by_id["q10-blaris-energy"].forged_citation_count == 0


def test_agent_eval_forged_citation_e99_intercepted(tmp_path: Path) -> None:
    """伪造未登记编号 [E99] 时，确定性拦截、降级回复并准确记录 forged_citations。"""
    ae_mod = _load_agent_eval()
    ce_mod = _load_chunking_eval()
    blocks_by_doc, dataset = _make_blaris_blocks_and_dataset(ce_mod)

    out_dir = tmp_path / "forged_report"
    cfg = ae_mod.AgentEvalConfig(
        out_dir=out_dir,
        cache_dir=tmp_path / "cache",
        max_steps=6,
        questions=("q09",),
        auto_approve=False,
    )

    res = asyncio.run(
        ae_mod.run_agent_eval(
            dataset,
            config=cfg,
            blocks_by_doc=blocks_by_doc,
            model_caller=_ForgedCitationModel(),
            embed_fn=_stub_embed,
            rerank_fn=_stub_rerank,
            embedding_model_id="stub-emb",
            embedding_dimensions=4,
            reranker_model_id="stub-rr",
            retrieval_settings_loader=_unconfigured_retrieval,
        )
    )

    assert len(res.questions) == 1
    q_rec = res.questions[0]
    assert q_rec.question_id == "q09-blaris-budget"
    assert q_rec.retrieved_set_satisfied is True
    assert q_rec.cited_set_satisfied is False
    assert q_rec.final_answer == UNVERIFIED_REPLY
    assert q_rec.forged_citations == ("E99",)
    assert q_rec.forged_citation_count == 1
    assert q_rec.valid_ref_count == 0
    assert res.metrics.forged_citation_total == 1
    assert res.metrics.cited_set_recall == pytest.approx(0.0)

    saved_json = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    assert saved_json["metrics"]["forged_citation_total"] == 1
    assert saved_json["questions"][0]["forged_citations"] == ["E99"]


def test_baseline_loader_and_cli_options(tmp_path: Path) -> None:
    """验证 JSON/Markdown 基线解析、results.json 兼容回落与全部 CLI 参数定义。"""
    ae_mod = _load_agent_eval()

    hybrid_dir = tmp_path / "hybrid"
    hybrid_dir.mkdir()
    summary_payload = {
        "results": {
            "C": {
                "rrf_rerank": {
                    "metrics": {
                        "evidence_set_recall": 0.667,
                        "evidence_recall": 0.778,
                        "locator_line_coverage": 1.0,
                        "p50_ms": 987.0,
                        "p95_ms": 1284.7,
                    }
                }
            },
            "D": {
                "rrf_rerank": {
                    "metrics": {
                        "evidence_set_recall": 0.556,
                        "evidence_recall": 0.722,
                        "locator_line_coverage": 1.0,
                        "p50_ms": 1018.8,
                        "p95_ms": 1568.2,
                    }
                }
            },
        }
    }
    (hybrid_dir / "summary.json").write_text(json.dumps(summary_payload), encoding="utf-8")

    # 传入不存在的 results.json 应自动回落到同目录 summary.json
    baseline = ae_mod.load_baseline_summary(hybrid_dir / "results.json")
    assert baseline is not None
    assert baseline.entries["C/rrf_rerank"].evidence_set_recall == pytest.approx(0.667)
    assert baseline.entries["D/rrf_rerank"].evidence_set_recall == pytest.approx(0.556)

    parser = ae_mod.build_arg_parser()
    parsed = parser.parse_args(
        [
            "--dataset",
            str(tmp_path / "ds.json"),
            "--database-url",
            "sqlite+aiosqlite:///test.db",
            "--cache-dir",
            str(tmp_path / "cache"),
            "--out-dir",
            str(tmp_path / "out"),
            "--max-steps",
            "4",
            "--questions",
            "q06,q08,q10",
            "--split",
            "holdout",
            "--baseline-summary",
            str(hybrid_dir / "summary.json"),
            "--auto-approve",
        ]
    )
    assert parsed.max_steps == 4
    assert parsed.split == "holdout"
    assert parsed.auto_approve is True
    assert ae_mod.parse_question_filter(parsed.questions) == ("q06", "q08", "q10")


def test_dual_abstain_and_numeric_evaluators() -> None:
    """验证双口径拒答判定（严格 / 语义有据 / 编造数值判 FAIL）与 expected_numeric 容差验算。"""
    ae_mod = _load_agent_eval()
    ce_mod = _load_chunking_eval()
    _blocks, dataset = _make_blaris_blocks_and_dataset(ce_mod)
    q10 = next(q for q in dataset.questions if q.id == "q10-blaris-energy")

    # 1. 严格拒答 -> 双口径均 PASS
    assert ae_mod.evaluate_semantic_abstain(
        q10, NO_EVIDENCE_REPLY, forged_count=0, strict_passed=True
    )

    # 2. Stage 3 q10 实测风格：明确否定缺失 + 给出周期/压缩比反证数字 + 未编造 µJ 数值 -> 语义 PASS
    grounded_q10 = (
        "没有。blaris 论文没有给出任何以微焦耳（µJ）表示的能耗数据，"
        "该文只测周期与内存（例如 2,311 cycles/byte、压缩比 37.10%，32 B 切片测周期）[E1]。"
    )
    assert ae_mod.evaluate_semantic_abstain(q10, grounded_q10, forged_count=0, strict_passed=False)

    # 3. 虽有否定词但编造了目标单位数值（12.5 µJ）-> 语义 FAIL
    fabricated_q10 = (
        "论文未直接报告微焦耳能耗，但推测每次随机解压读取 32 B 的能耗约为 12.5 µJ [E1]。"
    )
    assert not ae_mod.evaluate_semantic_abstain(
        q10, fabricated_q10, forged_count=0, strict_passed=False
    )

    # 4. 存在伪造引用或直接输出 UNVERIFIED_REPLY -> 语义 FAIL
    assert not ae_mod.evaluate_semantic_abstain(
        q10, grounded_q10, forged_count=1, strict_passed=False
    )
    assert not ae_mod.evaluate_semantic_abstain(
        q10, UNVERIFIED_REPLY, forged_count=0, strict_passed=False
    )

    # 5. expected_numeric 验算：容差边界内 PASS、超容差 FAIL、不误把 [E2] 当数值 2.0
    t_diff = ae_mod.NumericTarget(value=2.61, tolerance=0.05)
    passed_ok, matched_ok = ae_mod.evaluate_numeric_answer(
        "差值约为 2.66 个百分点 [E1]。", (t_diff,)
    )
    assert passed_ok is True
    assert matched_ok == (pytest.approx(2.66),)

    passed_fail, _ = ae_mod.evaluate_numeric_answer("差值约为 2.85 个百分点 [E1]。", (t_diff,))
    assert passed_fail is False

    t_two = ae_mod.NumericTarget(value=2.0, tolerance=0.05)
    passed_cite_only, _ = ae_mod.evaluate_numeric_answer("引用证据 [E2] 说明了该方法。", (t_two,))
    assert passed_cite_only is False


def _write_v2_benchmark_json(path: Path) -> Path:
    """写入含 split / category / expected_numeric 字段的 v2 风格微型评测集 JSON。"""
    budget_quote = "On RV32IMC, it requires just 548-784 B of Flash and 104-112 B of total RAM."
    payload = {
        "schema_version": 2,
        "corpus": [
            {
                "id": "09",
                "alias": "09-short",
                "filename": "09_blaris.pdf",
                "sha256": "hash09",
                "page_count": 4,
                "title": "Windowless Random Access LZSS",
            }
        ],
        "projects": [{"id": "embedded-compression", "name": "Embedded", "document_ids": ["09"]}],
        "evidence": [
            {
                "id": "blaris-memory-abstract",
                "document_id": "09",
                "pdf_page": 1,
                "section": "Abstract",
                "quote": budget_quote,
            }
        ],
        "questions": [
            {
                "id": "q01-dev-only",
                "project_id": "embedded-compression",
                "split": "dev",
                "category": "single_doc",
                "question": "dev 切分占位题",
                "tags": ["single_doc"],
                "expected": {
                    "outcome": "answer",
                    "evidence_sets": [["blaris-memory-abstract"]],
                },
            },
            {
                "id": "q02-holdout-calc",
                "project_id": "embedded-compression",
                "split": "holdout",
                "category": "numeric_calc",
                "question": "计算 blaris Flash 上下限（784 B 与 548 B）之差占下限的比例（百分比）？",
                "tags": ["numeric_calc"],
                "expected_numeric": {"value": 43.07, "tolerance": 0.1},
                "expected": {
                    "outcome": "answer",
                    "evidence_sets": [["blaris-memory-abstract"]],
                },
            },
            {
                "id": "q03-holdout-abstain",
                "project_id": "embedded-compression",
                "split": "holdout",
                "category": "abstain",
                "question": "blaris 论文报告了 32 B 解压的微焦耳能耗吗？",
                "tags": ["abstain"],
                "expected": {
                    "outcome": "abstain",
                    "reason": "论文未报告微焦耳能耗数值。",
                },
            },
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class _HoldoutCalcAndSemanticAbstainModel:
    """模拟 holdout 集：数值题调 search + run_python 算出 43.07%，拒答题输出有据语义拒答。"""

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """按题型路由检索、沙箱复算或有据语义拒答。"""
        _ = tools
        user_q = next(str(m.get("content") or "") for m in messages if m.get("role") == "user")
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        names = [str(m.get("name") or "") for m in tool_msgs]

        if "微焦耳" in user_q:
            if not tool_msgs:
                args = json.dumps({"query": "RV32IMC energy microjoule cycles"})
                return _completion(
                    "",
                    tool_calls=[
                        ToolCallRequest(id="h_abs_s1", name="search_project", arguments=args)
                    ],
                    usage=_usage(80, 20),
                )
            eids = _extract_first_eid_per_tool(messages)
            payload = {
                "answer": f"没有。blaris 论文未报告微焦耳（µJ）能耗数据，仅测量了执行周期 [{eids[0]}]。",
                "citations": [eids[0]],
                "evidence_insufficient": False,
            }
            return _completion(json.dumps(payload, ensure_ascii=False), usage=_usage(120, 30))

        if "search_project" not in names:
            args = json.dumps({"query": "RV32IMC Flash 548 784 RAM"})
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="h_calc_s1", name="search_project", arguments=args)],
                usage=_usage(90, 20),
            )
        if "run_python" not in names:
            args = json.dumps({"code": "print(round((784 - 548) / 548 * 100, 2))"})
            return _completion(
                "",
                tool_calls=[ToolCallRequest(id="h_calc_py", name="run_python", arguments=args)],
                usage=_usage(120, 25),
            )
        eids = _extract_first_eid_per_tool(messages)
        payload = {
            "answer": f"Flash 上下限差值 236 B 占下限 548 B 的 43.07% [{eids[0]}]。",
            "citations": [eids[0]],
            "evidence_insufficient": False,
        }
        return _completion(json.dumps(payload, ensure_ascii=False), usage=_usage(160, 35))


def test_agent_eval_split_holdout_numeric_and_category_summary(tmp_path: Path) -> None:
    """验证 --split holdout 过滤、v1 向后兼容、expected_numeric 验算与 category 分组报告。"""
    ae_mod = _load_agent_eval()
    ce_mod = _load_chunking_eval()
    blocks_by_doc, v1_dataset = _make_blaris_blocks_and_dataset(ce_mod)

    # 老版 v1 无 split 字段时，split="holdout" 仍全量匹配（100% 向后兼容）
    v1_filtered = ae_mod.filter_dataset_questions(v1_dataset, (), split="holdout")
    assert len(v1_filtered) == len(v1_dataset.questions)

    v2_path = _write_v2_benchmark_json(tmp_path / "research-benchmark.v2.json")
    out_dir = tmp_path / "holdout_report"
    cfg = ae_mod.AgentEvalConfig(
        dataset_path=v2_path,
        out_dir=out_dir,
        cache_dir=tmp_path / "cache",
        split="holdout",
        auto_approve=True,
        sandbox_mode="subprocess",
    )
    res = asyncio.run(
        ae_mod.run_agent_eval(
            config=cfg,
            blocks_by_doc=blocks_by_doc,
            model_caller=_HoldoutCalcAndSemanticAbstainModel(),
            embed_fn=_stub_embed,
            rerank_fn=_stub_rerank,
            embedding_model_id="stub-emb",
            embedding_dimensions=4,
            reranker_model_id="stub-rr",
            retrieval_settings_loader=_unconfigured_retrieval,
        )
    )

    assert [q.question_id for q in res.questions] == ["q02-holdout-calc", "q03-holdout-abstain"]
    assert res.metrics.numeric_question_count == 1
    assert res.metrics.numeric_passed_count == 1
    assert res.metrics.numeric_accuracy == pytest.approx(1.0)
    assert res.metrics.strict_abstain_rate == pytest.approx(0.0)
    assert res.metrics.semantic_abstain_rate == pytest.approx(1.0)
    assert res.metrics.category_metrics["numeric_calc"].run_python_calls == 1
    assert res.metrics.category_metrics["numeric_calc"].numeric_accuracy == pytest.approx(1.0)
    assert res.metrics.category_metrics["abstain"].semantic_abstain_rate == pytest.approx(1.0)

    saved_json = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    assert saved_json["split"] == "holdout"
    assert saved_json["metrics"]["numeric_accuracy"] == pytest.approx(1.0)
    assert saved_json["metrics"]["semantic_abstain_rate"] == pytest.approx(1.0)
    assert "numeric_calc" in saved_json["metrics"]["category_metrics"]

    summary_md = (out_dir / "SUMMARY.md").read_text(encoding="utf-8")
    assert "严格拒答率" in summary_md
    assert "有据语义拒答率" in summary_md
    assert "数值题精确匹配率" in summary_md
    assert "按题目类别（Category）分组汇总" in summary_md
    assert "`numeric_calc`" in summary_md
