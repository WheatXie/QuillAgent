"""Boundary and registration checks for the independent Luna holdout scorer."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

import pytest
from eval.holdout_score import score

_EVAL = Path(__file__).resolve().parent


def test_public_dataset_has_disjoint_dev_and_holdout_corpora() -> None:
    """Keep dev materials and holdout materials in separate document sets."""
    dataset = json.loads((_EVAL / "datasets/luna-holdout.v1.json").read_text(encoding="utf-8"))
    tasks = dataset["tasks"]
    holdout = [task for task in tasks if task["split"] == "holdout"]
    dev = [task for task in tasks if task["split"] == "dev"]
    assert len(holdout) == 12
    assert len(dev) == 2
    assert {doc_id for task in holdout for doc_id in task["doc_ids"]}.isdisjoint(
        {doc_id for task in dev for doc_id in task["doc_ids"]}
    )
    assert all(len(page) <= 400 for doc in dataset["documents"] for page in doc["pages"])


def test_registered_topic_groups_are_independent_and_cover_every_holdout() -> None:
    """Ensure each holdout item belongs to exactly one independent topic group."""
    registration = json.loads(
        (_EVAL / "registrations/luna-holdout.v1.json").read_text(encoding="utf-8")
    )
    groups = registration["independent_topic_groups"]
    assert len(groups) >= 4
    grouped = [task_id for group in groups for task_id in group["task_ids"]]
    assert len(grouped) == len(set(grouped)) == 12
    assert set(grouped) == set(registration["split_protocol"]["holdout_tasks"])


def test_registration_task_splits_and_content_digests_match_public_material() -> None:
    """Tie the pre-registration task split and file digests to the visible corpus."""
    dataset = json.loads((_EVAL / "datasets/luna-holdout.v1.json").read_text(encoding="utf-8"))
    registration = json.loads(
        (_EVAL / "registrations/luna-holdout.v1.json").read_text(encoding="utf-8")
    )
    digests = {}
    for document in dataset["documents"]:
        canonical_pages = [
            " ".join(unicodedata.normalize("NFKC", page).lower().split())
            for page in document["pages"]
        ]
        digests[document["id"]] = hashlib.sha256("\n".join(canonical_pages).encode()).hexdigest()
    assert digests == registration["duplicate_audit"]["full_document_sha256"]
    assert {task["id"] for task in dataset["tasks"] if task["split"] == "holdout"} == set(
        registration["split_protocol"]["holdout_tasks"]
    )
    assert {task["id"] for task in dataset["tasks"] if task["split"] == "dev"} == set(
        registration["split_protocol"]["dev_tasks"]
    )
    for rubric in registration["tasks"].values():
        for claim in rubric.get("required_claims", []):
            re.compile(claim["pattern"])


def test_unlocatable_ref_cannot_support_a_claim() -> None:
    """Reject a citation that the graph marks as unlocatable."""
    result = score(
        "H01",
        "一个无根据的断言 [E1]。",
        [
            {
                "kind": "evidence",
                "file_id": "R7",
                "page": 1,
                "locatable": False,
                "evidence_ids": ["E1"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False
    assert result["reason"]


def test_missing_marker_reference_is_not_accepted_as_a_citation() -> None:
    """Require each local answer marker to resolve to a real final ref."""
    result = score(
        "H01",
        "无关内容 [E1]。",
        [
            {
                "kind": "evidence",
                "file_id": "S1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E2"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_unanswerable_item_requires_an_explicit_refusal_and_no_refs() -> None:
    """Reject an empty answer even when the graph sets its insufficient flag."""
    result = score("H11", "", [], insufficient=True)

    assert result["passed"] is False
    assert result["refusal"] is False


def test_references_to_documents_outside_the_visible_corpus_are_invalid() -> None:
    """Prevent citation refs from silently reaching outside a task's visible files."""
    result = score(
        "D01",
        "Unrelated response [E1].",
        [
            {
                "kind": "evidence",
                "file_id": "S1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E1"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_extra_legal_visible_reference_does_not_invalidate_a_supported_claim() -> None:
    """Allow an unused valid ref while keeping the cited claim tied to its source."""
    result = score(
        "D02",
        "East Quay 六月工作日首班 05:30，末班 23:30，班次间隔 15 分钟 [E1].",
        [
            {
                "kind": "evidence",
                "file_id": "T2",
                "page": 2,
                "locatable": True,
                "evidence_ids": ["E1"],
            },
            {
                "kind": "evidence",
                "file_id": "T1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E2"],
            },
        ],
        insufficient=False,
    )

    assert result["passed"] is True


def test_file_level_ref_cannot_support_a_precise_page_claim() -> None:
    """Require an evidence-level ref rather than a file-only source pointer."""
    result = score(
        "D01",
        "North Loop adult fare was 2.40 credits, with service every 20 minutes [E1].",
        [
            {
                "kind": "file",
                "file_id": "T1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E1"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_dev_chinese_answer_keeps_period_citation_with_claim_and_checks_both_pages() -> None:
    """A trailing citation supports its Chinese sentence only when both fact pages resolve."""
    answer = "North Loop 六月工作日成人单程票价为 2.40 credits，班次间隔为 20 分钟。[E1][E2]"
    refs = [
        {
            "kind": "evidence",
            "file_id": "T1",
            "page": page,
            "locatable": True,
            "evidence_ids": [marker],
        }
        for page, marker in [(1, "E1"), (2, "E2")]
    ]
    result = score("D01", answer, refs, insufficient=False)

    assert result["passed"] is True
    wrong_page = score("D01", answer, [refs[0]], insufficient=False)
    assert wrong_page["passed"] is False
    assert wrong_page["evidence_positions"] is False


def test_dev_chinese_answer_needs_only_timetable_page_and_rejects_mixed_distractor() -> None:
    """East Quay schedule claims cite its schedule page, not a nearby fare page."""
    answer = "East Quay 六月工作日首班 05:30，末班 23:30，班次间隔 15 分钟。[E1]"
    ref = {
        "kind": "evidence",
        "file_id": "T2",
        "page": 2,
        "locatable": True,
        "evidence_ids": ["E1"],
    }
    assert score("D02", answer, [ref], insufficient=False)["passed"] is True
    wrong_page = dict(ref, page=1)
    result = score("D02", answer, [wrong_page], insufficient=False)
    assert result["passed"] is False
    assert result["evidence_positions"] is False
    mixed = "East Quay 票价 3.10 credits；首班 05:30、末班 23:30、间隔 15 分钟。[E1]"
    assert score("D02", mixed, [ref], insufficient=False)["passed"] is False


def test_dev_wrong_values_and_unwarranted_refusal_do_not_pass() -> None:
    """Wrong prices, intervals, or a refusal on an answerable task fail."""
    d01 = "North Loop 六月工作日成人单程票价为 2.50 credits，班次间隔为 20 分钟。[E1][E2]"
    d01_refs = _evidence_refs([("T1", 1, "E1"), ("T1", 2, "E2")])
    assert score("D01", d01, d01_refs, insufficient=False)["passed"] is False

    d02 = "East Quay 六月工作日首班 05:30，末班 23:30，班次间隔 20 分钟。[E1]"
    d02_ref = _evidence_refs([("T2", 2, "E1")])
    assert score("D02", d02, d02_ref, insufficient=False)["passed"] is False
    correct = "East Quay 六月工作日首班 05:30，末班 23:30，班次间隔 15 分钟。[E1]"
    assert score("D02", correct, d02_ref, insufficient=True)["passed"] is False


def _evidence_refs(rows: list[tuple[str, int, str]]) -> list[dict]:
    return [
        {
            "kind": "evidence",
            "file_id": file_id,
            "page": page,
            "locatable": True,
            "evidence_ids": [evidence_id],
        }
        for file_id, page, evidence_id in rows
    ]


_HOLDOUT_POSITIVES = [
    ("H01", "EcoSeal聚合物涂层为84%。[E1] SilicaFlex陶瓷涂层为88%，高于EcoSeal。[E2]", [("S1", 1, "E1"), ("S2", 1, "E2")]),
    ("H02", "EcoSeal经过五次冲洗后容量保持率仍为81%。[E1]", [("S1", 2, "E1")]),
    ("H03", "EcoSeal聚合物涂层为84%。[E1] SilicaFlex陶瓷涂层为88%。[E2] 石墨添加剂为78%。[E3] 普通隔膜为71%。[E4]", [("S1", 1, "E1"), ("S2", 1, "E2"), ("S3", 1, "E3"), ("S4", 1, "E4")]),
    ("H04", "碎石床去除率42%。[E1] 芦苇根过滤器63%。[E2] 生物炭层过滤器76%。[E3]", [("W3", 1, "E1"), ("W1", 1, "E2"), ("W2", 1, "E3")]),
    ("H05", "中位数出水浊度为4.2 NTU。[E1]", [("W1", 2, "E1")]),
    ("H06", "生物炭层去除率为76%。[E1][E2]", [("W2", 1, "E1"), ("W2", 2, "E2")]),
    ("H07", "QX-14 2.1 固件压力漂移20 Pa。[E1] QX-14R压力漂移18 Pa。[E2]", [("P1", 1, "E1"), ("P3", 1, "E2")]),
    ("H08", "QX-14R全量程200 kPa，即0.2 MPa。[E1]", [("P3", 2, "E1")]),
    ("H09", "QX-14 2.0漂移0.031 kPa。[E1] QX-14 2.1漂移0.020 kPa。[E2] QX-14R 2.1漂移0.018 kPa。[E3] 最大为0.031 kPa。[E1]", [("P2", 1, "E1"), ("P1", 1, "E2"), ("P3", 1, "E3")]),
    ("H10", "ALTO受试者20至35岁，单次4 mg，观察12小时，恶心2/20即10%。[E1][E2]；BRIO受试者36至55岁，单次6 mg，观察24小时，恶心3/24即12.5%。[E3][E4]", [("C2", 1, "E1"), ("C2", 2, "E2"), ("C1", 1, "E3"), ("C1", 2, "E4")]),
    ("H12", "ALTO年龄20至35岁、观察12小时。[E1] BRIO年龄36至55岁、观察24小时。[E2] 两者不同且不能合并。[E3]", [("C2", 1, "E1"), ("C1", 1, "E2"), ("C3", 1, "E3")]),
]

_HOLDOUT_WRONG_VALUES = [
    ("H01", "84%", "83%"),
    ("H02", "81%", "80%"),
    ("H03", "84%", "83%"),
    ("H04", "42%", "43%"),
    ("H05", "4.2 NTU", "4.3 NTU"),
    ("H06", "76%", "75%"),
    ("H07", "20 Pa", "21 Pa"),
    ("H08", "200 kPa", "201 kPa"),
    ("H09", "0.031 kPa", "0.032 kPa"),
    ("H10", "4 mg", "5 mg"),
    ("H12", "12小时", "13小时"),
]


@pytest.mark.parametrize(("task_id", "answer", "rows"), _HOLDOUT_POSITIVES)
def test_each_answerable_holdout_has_an_offline_chinese_positive(
    task_id: str, answer: str, rows: list[tuple[str, int, str]]
) -> None:
    """Each H01-H10/H12 rubric has a local Chinese positive tied to its evidence pages."""
    assert score(task_id, answer, _evidence_refs(rows), insufficient=False)["passed"] is True


@pytest.mark.parametrize(("task_id", "answer", "rows"), _HOLDOUT_POSITIVES)
def test_each_answerable_holdout_rejects_a_wrong_page(
    task_id: str, answer: str, rows: list[tuple[str, int, str]]
) -> None:
    """A valid answer cannot pass when one registered source id points to another page."""
    file_id, page, evidence_id = rows[0]
    wrong_page = page + 1
    refs = _evidence_refs([(file_id, wrong_page, evidence_id), *rows[1:]])
    result = score(task_id, answer, refs, insufficient=False)
    assert result["passed"] is False
    assert result["evidence_positions"] is False


@pytest.mark.parametrize(("task_id", "correct", "wrong"), _HOLDOUT_WRONG_VALUES)
def test_each_answerable_holdout_rejects_a_wrong_numeric_fact(
    task_id: str, correct: str, wrong: str
) -> None:
    """Each registered H answer rejects a nearby but unsupported numeric value."""
    answer, rows = next((a, refs) for key, a, refs in _HOLDOUT_POSITIVES if key == task_id)
    assert correct in answer

    result = score(
        task_id,
        answer.replace(correct, wrong, 1),
        _evidence_refs(rows),
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["answer_correct"] is False


def test_unanswerable_holdout_has_strict_refusal_and_separate_review_boundary() -> None:
    """The registered refusal passes strictly; broader natural-language review stays separate."""
    answer = "现有材料未提供12岁参与者结果，无法确定。"
    result = score("H11", answer, [], insufficient=True)

    assert result["passed"] is True
    assert result["manual_review"]["status"] == "not_performed"


def test_adjacent_sentence_citations_cannot_be_borrowed_by_another_claim() -> None:
    """Citations at adjacent sentence ends remain local to their own claim."""
    answer = "EcoSeal聚合物涂层为84%。[E2] SilicaFlex陶瓷涂层为88%，高于EcoSeal。[E1]"
    refs = _evidence_refs([("S1", 1, "E1"), ("S2", 1, "E2")])

    result = score("H01", answer, refs, insufficient=False)

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_one_multi_page_claim_cannot_collect_its_pages_from_different_sentences() -> None:
    """A multi-page fact needs both source pages local to the same cited sentence."""
    answer = "生物炭层去除率为76%。[E1] 补充说明见另一页。[E2]"
    refs = _evidence_refs([("W2", 1, "E1"), ("W2", 2, "E2")])

    result = score("H06", answer, refs, insufficient=False)

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_pressure_unit_equivalence_is_accepted_but_wrong_scale_is_not() -> None:
    """Equivalent kPa and Pa values pass while a tenfold unit error fails."""
    refs = _evidence_refs([("P1", 1, "E1"), ("P3", 1, "E2")])
    equivalent = "QX-14 2.1 压力漂移0.020 kPa。[E1] QX-14R压力漂移0.018 kPa。[E2]"
    assert score("H07", equivalent, refs, insufficient=False)["passed"] is True
    wrong_scale = "QX-14 2.1 压力漂移20 kPa。[E1] QX-14R压力漂移18 Pa。[E2]"
    assert score("H07", wrong_scale, refs, insufficient=False)["passed"] is False


def test_unanswerable_holdout_rejects_refs_even_with_a_valid_refusal() -> None:
    """A valid refusal still fails when it carries a final evidence reference."""
    answer = "现有材料未提供12岁参与者结果，无法确定。"
    result = score(
        "H11",
        answer,
        _evidence_refs([("C2", 1, "E1")]),
        insufficient=True,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_unregistered_natural_refusal_stays_strictly_failed_for_separate_review() -> None:
    """A paraphrased refusal is never silently counted as a strict pass."""
    result = score(
        "H11",
        "现有材料没有给出12岁参与者的数据，尚不能判断。",
        [],
        insufficient=True,
    )

    assert result["passed"] is False
    assert result["refusal"] is False
    assert result["manual_review"] == {
        "status": "not_performed",
        "score": None,
        "boundaries": ["unregistered_extra_prose_not_assessed"],
        "reasons": ["natural_refusal_language_may_need_human_review"],
    }
