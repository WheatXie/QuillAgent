"""#69 从单次模拟执行到可移地复核，不接触 Docker、样本库或模型。"""

import asyncio
import json
import subprocess
import sys
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "eval")]

import reproduction_eval as repro  # noqa: E402
import team_contrast as contrast  # noqa: E402
from qa_lib.attachments import read_attachments, verify_attachments  # noqa: E402
from qa_lib.coverage_plan import verify_coverage  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def _invoke(script: ModuleType, capsys: pytest.CaptureFixture[str]) -> bytes:
    with patch.object(sys, "argv", ["probe", "--cases"]), pytest.raises(SystemExit) as exc:
        script.main()
    assert exc.value.code == 1
    out = capsys.readouterr()
    assert not out.err and "PRIVATE" not in out.out
    return out.out.encode()


def _package(tmp_path: Path, suite: str, raw: bytes) -> Path:
    with patch("qa_lib.runner._check_eval_prereqs", return_value=[]):
        plan = build_plan(SelectionRequest(evals=(suite,)))
    proc = subprocess.CompletedProcess([], 1, raw, b"PRIVATE")
    with (
        patch(
            "qa_lib.runner._git_metadata",
            return_value={"commit": "unknown", "branch": None, "dirty": None},
        ),
        patch("qa_lib.runner.subprocess.run", return_value=proc) as run,
    ):
        code, report = execute_plan(plan, out_root=tmp_path)
    run.assert_called_once()
    step = report["steps"][0]
    assert code == step["exit_code"] == 1 and not step["metrics"]
    assert step["diagnostics"]["category"] == "nonzero_exit"
    assert not any(b"PRIVATE" in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    return Path(report["summary_json"])


def test_first_search(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """模拟第一次检索返回失败，后续调用未发生，无完整题次可供评分。"""

    async def probe(_root: Path) -> None:
        await contrast._pair({"queries": ["aa", "bb"], "need": []}, Mock(), {}, {})

    with (
        patch.object(contrast, "_run", probe),
        patch.object(
            contrast, "execute_tool", AsyncMock(return_value=SimpleNamespace(ok=False))
        ) as search,
    ):
        raw = _invoke(contrast, capsys)
    search.assert_awaited_once()
    path = _package(tmp_path, "team-contrast", raw)
    summary, details = read_attachments(path)
    early = summary["steps"][0]["diagnostics"]["early_stop"]
    assert early["failed"] == {"01.one3_search": "search_failed"}
    assert "search_failed" in path.with_suffix(".md").read_text()
    assert "01.wide6_search" in early["not_run"]
    assert not details["team-contrast"]["groups"]
    assert not verify_coverage(summary, details)["suites"]["team-contrast"]["complete"]
    early["failed"]["01.one3_search"] = "citation_binding"
    path.write_text(json.dumps(summary))
    assert not verify_attachments(path)["consistent"]


@pytest.mark.parametrize(
    ("status", "actual", "failure"),
    [
        (409, 40917, None),
        (200, 40917, "guard_accepted"),
        (409, 40918, "guard_binding"),
        (409, 40917.0, "guard_binding"),
        (503, 40917, "guard_status"),
    ],
)
def test_refusal(status: int, actual: int | float, failure: str | None) -> None:
    """只有状态码和拒绝码双匹配可通过。"""
    response = Mock(status_code=status)
    response.json.return_value = {"code": actual}
    if failure:
        with pytest.raises(AssertionError) as exc:
            repro._blocked(response, 40917)
        assert getattr(exc.value, "code", None) == failure
    else:
        assert repro._blocked(response, 40917) == 40917


def _repro(capsys: pytest.CaptureFixture[str], ratio: float, cleanup: bool) -> bytes:
    def record(value: float) -> SimpleNamespace:
        return SimpleNamespace(
            id="PRIVATE", result=SimpleNamespace(stdout="PRIVATE", measured=value)
        )

    paper = Mock()
    paper.api.post = AsyncMock(return_value=Mock(status_code=409))
    paper.api.post.return_value.json.return_value = {"code": 40918}
    paper.run = AsyncMock(side_effect=[record(1), record(1), record(ratio)])
    paper.draft = AsyncMock(return_value=record(1))

    async def probe(_app: object, root: Path) -> None:
        with repro.checkpoint("latency"):
            pass
        first, _, _ = await repro._sample_runs(paper)
        await repro._guards(paper, first, "PRIVATE", root)

    new = SimpleNamespace(id="PRIVATE2", snapshot=SimpleNamespace(base_id="PRIVATE"))
    with (
        patch.object(repro, "_environment", return_value={}),
        patch.object(repro, "_observe", side_effect=lambda names: names.add("PRIVATE")),
        patch.object(repro, "_docker", return_value="PRIVATE" if cleanup else "") as docker,
        patch.object(repro, "_app"),
        patch.object(repro, "_run", probe),
        patch.object(repro, "_report", return_value=new),
    ):
        raw = _invoke(repro, capsys)
    assert paper.api.post.await_count == (1 if ratio != 64 else 2)
    assert paper.run.await_count == 3
    assert docker.call_count == (3 if cleanup else 2)
    return raw


@pytest.mark.parametrize(
    ("ratio", "cleanup", "failure"),
    [
        (63, False, {"variance_ratio": "variance_ratio"}),
        (63, True, {"variance_ratio": "variance_ratio", "cleanup": "container_remaining"}),
        (64, False, {"wrong_fingerprint": "guard_binding"}),
    ],
)
def test_repro(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ratio: float,
    cleanup: bool,
    failure: dict[str, str],
) -> None:
    """清理必做且仅做一次，不能覆盖首个失败。"""
    raw = _repro(capsys, ratio, cleanup)
    path = _package(tmp_path, "reproduction", raw)
    summary, details = read_attachments(path)
    stop = details["reproduction"]["early_stop"]
    assert stop["failed"] == failure
    assert stop["earliest_stage"] == ("numeric" if ratio != 64 else "approval")
    assert ("cleanup" in stop["completed"]) is not cleanup
    assert "changed_file" in stop["not_run"] and not stop["unjudged"]
    assert not verify_coverage(summary, details)["suites"]["reproduction"]["complete"]


@pytest.mark.parametrize(
    "fault", ["order", "code", "extra", "duplicate", "suite", "stage", "missing"]
)
def test_invalid_wire(tmp_path: Path, capsys: pytest.CaptureFixture[str], fault: str) -> None:
    """拒绝乱序、错绑、额外字段、重键，以及跨任务重放。"""
    data = json.loads(_repro(capsys, 63, False))
    match fault:
        case "order":
            data["completed"].reverse()
        case "code":
            data["failed"]["variance_ratio"] = "guard_binding"
        case "extra":
            data["args"] = "PRIVATE"
        case "suite":
            data["suite"] = "team-contrast"
        case "stage":
            data["earliest_stage"] = "citation"
        case "missing":
            data["not_run"].pop()
    raw = (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if fault == "duplicate":
        raw = b'{"suite":"PRIVATE",' + raw[1:]
    path = _package(tmp_path, "reproduction", raw)
    assert not verify_attachments(path)["consistent"]
    assert "early_stop" not in json.loads(path.read_text())["steps"][0]["diagnostics"]


@pytest.mark.parametrize("fault", ["branch", "citation", "unknown"])
def test_contrast(tmp_path: Path, capsys: pytest.CaptureFixture[str], fault: str) -> None:
    """分支未完成、引用错配和相同字面异常必须分开。"""

    async def probe(_root: Path) -> None:
        await contrast._pair(
            {"queries": ["aa", "bb"], "question": "PRIVATE", "need": []},
            Mock(),
            {("PRIVATE",): "label"},
            {},
        )

    packet = contrast.Packet([(), ()], contrast.EvidenceRegistry(), {})
    report = {
        "searches": 2,
        "tool_errors": 0,
        "evidence_scout": "completed",
        "claim_reviewer": "failed",
    }

    def fake_team() -> AbstractContextManager[object]:
        if fault == "branch":
            return patch.object(
                contrast.team, "investigate", AsyncMock(return_value=SimpleNamespace(report=report))
            )
        return patch.object(contrast, "_team", AsyncMock(return_value=packet))

    verify = (
        Mock(side_effect=AssertionError("citation_binding PRIVATE"))
        if fault == "unknown"
        else Mock(return_value=("", [{"locatable": True, "evidence_ids": ["PRIVATE"]}], []))
    )
    with (
        patch.object(contrast, "_run", probe),
        patch.object(contrast, "_search", AsyncMock(return_value=())) as search,
        fake_team(),
        patch.object(contrast.graph, "_verify_final_answer", verify),
        patch.object(contrast, "_location", return_value=("PRIVATE",)),
    ):
        raw = _invoke(contrast, capsys)
    assert search.await_count == 4
    path = _package(tmp_path, "team-contrast", raw)
    _, details = read_attachments(path)
    stop = details["team-contrast"]["early_stop"]
    if fault == "unknown":
        assert not stop["failed"] and stop["unjudged"] == ["01.one3"]
    elif fault == "branch":
        assert stop["failed"] == {"01.branches": "branch_incomplete"}
    else:
        assert stop["failed"] == {"01.one3": "citation_binding"}


def test_successful_contrast(capsys: pytest.CaptureFixture[str]) -> None:
    """合成 15 次空结果，四臂各计拒答，不将正常拒答误记为早停。"""
    cases = [
        {"id": str(i), "queries": ["aa", "bb"], "question": "PRIVATE", "need": []}
        for i in range(15)
    ]
    packet = contrast.Packet([(), ()], contrast.EvidenceRegistry(), {})

    async def probe(_root: Path) -> dict[str, object]:
        rows = {q["id"]: await contrast._pair(q, Mock(), {}, {}) for q in cases}
        with contrast.checkpoint("integrity"):
            assert len(rows) == len(cases)
        return {
            "questions": rows,
            "summary": {arm: contrast._summary(cases, rows, arm) for arm in contrast.ARMS},
        }

    with (
        patch.object(sys, "argv", ["probe", "--cases"]),
        patch.object(contrast, "_run", probe),
        patch.object(contrast, "_search", AsyncMock(return_value=())) as search,
        patch.object(contrast, "_team", AsyncMock(return_value=packet)) as branches,
        patch.object(
            contrast.graph,
            "_verify_final_answer",
            return_value=(contrast.graph.NO_EVIDENCE_REPLY, [], []),
        ),
    ):
        contrast.main()
    assert search.await_count == 60 and branches.await_count == 15
    out = capsys.readouterr()
    assert not out.err and "PRIVATE" not in out.out
    report = json.loads(out.out)
    assert set(report) == {"questions", "summary"}
    assert all(row["refusal"] == [15, 15] for row in report["summary"].values())


def test_unknown_before_task(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """准备阶段未知异常不虚构失败，也不携带日志、异常或调用参数。"""

    async def probe(_root: Path) -> None:
        print("PRIVATE")
        print("PRIVATE", file=sys.stderr)
        raise RuntimeError("PRIVATE", _root)

    with patch.object(contrast, "_run", probe):
        raw = _invoke(contrast, capsys)
    path = _package(tmp_path, "team-contrast", raw)
    _, details = read_attachments(path)
    stop = details["team-contrast"]["early_stop"]
    assert not stop["failed"] and not stop["completed"] and stop["earliest_stage"] is None
    assert "01.query" in stop["not_run"]


@pytest.mark.parametrize("changed", [False, True])
def test_approval_samples_same_draft_once(changed: bool) -> None:
    """只读取一次拒绝后的草稿，保留响应、指纹关系和实际终态。"""
    path = "/PRIVATE/draft"
    code = 40918 if changed else 40917
    body = {"approved": True, "fingerprint": "PRIVATE" if changed else "0" * 64}
    request = repro.httpx.Request("POST", "http://local" + path + "/approve", json=body)
    response = repro.httpx.Response(409, request=request, json={"code": code, "error": "PRIVATE"})
    paper = Mock(path="/PRIVATE")
    paper.api.post = AsyncMock(return_value=response)
    paper.api.get = AsyncMock()
    draft = Mock(id="draft", fingerprint="PRIVATE")
    after = Mock(
        id="draft",
        fingerprint="PRIVATE",
        stale=changed,
        approved_at=None,
        state="review",
        result=None,
    )
    with patch.object(repro, "_report", return_value=after):
        m = asyncio.run(repro._approval(paper, draft, body, code))
    paper.api.post.assert_awaited_once_with(path + "/approve", json=body)
    paper.api.get.assert_awaited_once_with(path)
    assert m == {
        "http_status": 409,
        "service_code": code,
        "repeat": 0,
        "same_fingerprint": int(changed),
        "stale": int(changed),
        "approved": 0,
        "review": 1,
    }
    assert "PRIVATE" not in json.dumps(m)
