"""全合成公式评测。禁把预言机输入、异常或路径写到管道之外。"""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest
from eval import score
from eval.schema import RunPayload, make_block

SECRET = "SYNTHETIC_PRIVATE"
FORMULAS = ["x+y", "\\frac{" + SECRET, r"\label{a}"]
LOCAL = pytest.mark.skipif(
    not shutil.which("node") or not (score.EVAL_DIR / ".tools/node_modules/katex").is_dir(),
    reason="本地 KaTeX 未安装",
)


def _run(*texts: str) -> RunPayload:
    return {
        "doc": "fixture",
        "engine": "mineru",
        "tier": "basic",
        "page_count": 1,
        "page_sizes": {"1": [100, 100]},
        "elapsed_ms": 1,
        "wall_ms": 1,
        "notes": [SECRET],
        "blocks": [
            make_block(
                doc="fixture", page=1, index=i, bbox=[10, 10, 20, 20], type="formula", text=t
            )
            for i, t in enumerate(texts)
        ],
    }


@pytest.fixture(autouse=True)
def _no_temp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", Mock(side_effect=AssertionError("temp")))


@LOCAL
def test_actual_katex(monkeypatch: pytest.MonkeyPatch) -> None:
    """真跑本地渲染器，核对两个进程的输出与传参。"""
    runner = Mock(wraps=subprocess.run)
    monkeypatch.setattr(subprocess, "run", runner)
    out = score.formula_metrics(_run(*FORMULAS), [{"gold": "x+y"}])
    args, kwargs = runner.call_args
    assert args == (["node", "katex_check.cjs"],)
    assert json.loads(kwargs["input"]) == {"formulas": FORMULAS}
    assert out["LC"] == 1 / 3 and out["FS"] == 1
    assert out["formula_admissible"] is True
    assert out["formula_results"] == [
        {"id": "F1", "status": "ok"},
        {"id": "F2", "status": "errored"},
        {"id": "F3", "status": "unsupported"},
    ]
    assert out["formula_counts"] == {"ok": 1, "errored": 1, "unsupported": 1}
    assert SECRET not in json.dumps(out)


@LOCAL
@pytest.mark.parametrize("data", [FORMULAS, {"formulas": FORMULAS}, SECRET, [None]])
def test_node_protocol(data: object) -> None:
    """两种旧输入形状及坏输入，禁回显原文。"""
    result = subprocess.run(
        ["node", "katex_check.cjs"],
        cwd=score.EVAL_DIR,
        input=json.dumps(data),
        capture_output=True,
        text=True,
        check=False,
    )
    if data in (FORMULAS, {"formulas": FORMULAS}):
        assert result.returncode == 0 and not result.stderr
        assert json.loads(result.stdout) == {
            "results": [
                {"id": "F1", "status": "ok"},
                {"id": "F2", "status": "errored"},
                {"id": "F3", "status": "unsupported"},
            ]
        }
    else:
        assert result.returncode != 0 and result.stderr.strip() == "invalid_input"
        assert not result.stdout


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (FileNotFoundError(SECRET), "unavailable"),
        (subprocess.TimeoutExpired(SECRET, 1), "timeout"),
        (RuntimeError(SECRET), "runner_error"),
        (subprocess.CompletedProcess([], 1, "", SECRET), "runner_error"),
        (subprocess.CompletedProcess([], 0, "", SECRET), "empty_response"),
        (subprocess.CompletedProcess([], 0, SECRET, SECRET), "invalid_response"),
        (subprocess.CompletedProcess([], 0, '{"results":[]}', SECRET), "incomplete"),
        (
            subprocess.CompletedProcess([], 0, '{"results":[{"id":"F1","status":"ok"}]}'),
            "incomplete",
        ),
    ],
)
def test_missing_batch(monkeypatch: pytest.MonkeyPatch, response: object, status: str) -> None:
    """整批缺测时不计 LC，独立的结构分仍保留。"""
    runner = (
        Mock(side_effect=response)
        if isinstance(response, Exception)
        else Mock(return_value=response)
    )
    monkeypatch.setattr(subprocess, "run", runner)
    out = score.formula_metrics(_run(*FORMULAS), [{"gold": "x+y"}])
    assert out["LC"] is None and out["LC_status"] == status
    assert out["FS"] == 1 and out["formula_admissible"] is False
    assert out["formula_counts"] is None
    assert out["formula_results"] == [{"id": f"F{i}", "status": "missing"} for i in range(1, 4)]
    assert SECRET not in json.dumps(out)


@pytest.mark.parametrize(
    "row",
    [
        None,
        {},
        {"ok": True},
        {"id": "F2", "status": "ok"},
        {"id": "F1", "status": SECRET},
        {"id": "F1", "status": "ok", "error": SECRET},
    ],
)
def test_invalid_row(monkeypatch: pytest.MonkeyPatch, row: object) -> None:
    """拒收未知键、错位和非枚举状态。"""
    response = subprocess.CompletedProcess([], 0, json.dumps({"results": [row]}))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=response))
    out = score.formula_metrics(_run("y"), [])
    assert out["LC"] is None and out["LC_status"] == "invalid_response"
    assert SECRET not in json.dumps(out)


def test_no_output_or_gold(monkeypatch: pytest.MonkeyPatch) -> None:
    """未出公式、无人工标注和真正的零分分别列示。"""
    runner = Mock()
    monkeypatch.setattr(subprocess, "run", runner)
    empty = score.formula_metrics(_run(" "), [{"gold": "y"}])
    assert empty["LC"] is None and empty["LC_status"] == "no_output"
    assert empty["FS"] == 0 and not empty["formula_admissible"]
    runner.assert_not_called()
    runner.return_value = subprocess.CompletedProcess(
        [], 0, '{"results":[{"id":"F1","status":"errored"}]}'
    )
    bad = score.formula_metrics(_run("{"), [{"gold": None}, {"gold": " "}])
    assert bad["LC"] == 0 and bad["LC_status"] == "scored"
    assert bad["FS"] is None and bad["FS_status"] == "no_gold"
    assert not bad["formula_admissible"]


def test_missing_script(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """脚本缺失不运行，部分标注单列。"""
    monkeypatch.setattr(score, "KATEX_SCRIPT", tmp_path / SECRET)
    out = score.formula_metrics(_run("x"), [{"gold": "x"}, {"gold": " "}])
    assert out["LC_status"] == "unavailable" and out["LC"] is None
    assert out["FS_status"] == "partial_gold" and out["FS_pending"] == 1
    assert out["FS"] == 1 and not out["formula_admissible"]
    assert SECRET not in json.dumps(out)
