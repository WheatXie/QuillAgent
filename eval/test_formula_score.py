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


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """只提供空文件占位，实际块和标注全部在内存里。"""
    for name in ("REPORT_DIR", "GOLD_DIR", "RUNS_DIR"):
        directory = tmp_path / name
        directory.mkdir()
        monkeypatch.setattr(score, name, directory)
    monkeypatch.setattr(score, "PAPERS", [Mock(alias="fixture")])
    (score.GOLD_DIR / "fixture.json").touch()
    (score.RUNS_DIR / "mineru").mkdir()
    (score.RUNS_DIR / "mineru/fixture.json").touch()
    gold = _run(*FORMULAS)
    gold["engine"] = "gold"
    pred = _run(*FORMULAS)
    monkeypatch.setattr(
        score, "read_run", lambda path: gold if path.parent == score.GOLD_DIR else pred
    )
    monkeypatch.setattr(
        score, "_load_items", Mock(return_value=[{"doc": "fixture", "gold": "x+y"}])
    )
    return score.REPORT_DIR


def test_cli_failure(
    cli: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """缺测不通过，旧报告不动，异常正文与路径不写入报告或终端。"""
    archive = cli / "score-mineru.json"
    archive.write_bytes(b"history")
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=RuntimeError(SECRET + str(cli))))
    assert score.main(["--engine", "mineru", "--alias", "fixture"]) == 1
    assert archive.read_bytes() == b"history"
    report = (cli / "score-mineru-1.json").read_text()
    captured = capsys.readouterr()
    assert captured.err.strip() == "runner_error"
    for marker in (SECRET, str(cli), str(score.EVAL_DIR)):
        assert marker not in report + captured.err + captured.out
    payload = json.loads(report)
    assert payload["formula_admissible"] is False
    assert payload["mean"]["LC"] is None and payload["mean"]["FS"] == 1
    assert payload["docs"][0]["LC_status"] == "runner_error"


@LOCAL
def test_cli_complete(cli: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """正常报告不落原文，重复运行只追加。"""
    for _ in range(2):
        assert score.main(["--engine", "mineru", "--all"]) == 0
    assert len(list(cli.iterdir())) == 2
    report = (cli / "score-mineru.json").read_text()
    captured = capsys.readouterr()
    assert SECRET not in report + captured.err + captured.out
    assert not captured.err
    data = json.loads(report)
    assert data["formula_admissible"] is True
    assert data["mean"]["LC"] == 1 / 3
    assert data["docs"][0]["formula_counts"]["errored"] == 1


@pytest.mark.parametrize("args", [["--engine", SECRET], ["--alias", SECRET], [SECRET]])
def test_cli_arguments(args: list[str], cli: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """未知参数不回显。"""
    assert score.main(args) == 2
    assert capsys.readouterr() == ("", "invalid_arguments\n")
    assert not list(cli.iterdir())


def test_cli_bad_input(
    cli: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """输入解码错误仅给出短码。"""
    monkeypatch.setattr(score, "read_run", Mock(side_effect=ValueError(SECRET + str(cli))))
    assert score.main(["--engine", "mineru"]) == 1
    assert capsys.readouterr().err.strip() == "invalid_input"
    assert SECRET not in (cli / "score-mineru.json").read_text()


@LOCAL
def test_node_console() -> None:
    """KaTeX 诊断宏也不能向 stdout 和 stderr 打印公式片段。"""
    result = subprocess.run(
        ["node", "katex_check.cjs"],
        cwd=score.EVAL_DIR,
        input=json.dumps([f"\\message{{{SECRET}}}\\errmessage{{{SECRET}}}x"]),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0 and not result.stderr
    assert json.loads(result.stdout) == {"results": [{"id": "F1", "status": "ok"}]}


def test_cli_mixed(
    cli: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """不能靠仅汇总成功样本掩盖另一个缺测样本。"""
    monkeypatch.setattr(score, "PAPERS", [Mock(alias="fixture"), Mock(alias="missing")])
    rows = [{"id": f"F{i}", "status": "ok"} for i in range(1, 4)]
    response = subprocess.CompletedProcess([], 0, json.dumps({"results": rows}))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=response))
    assert score.main(["--engine", "mineru"]) == 1
    assert capsys.readouterr().err.strip() == "missing_input"
    report = json.loads((cli / "score-mineru.json").read_text())
    assert report["docs"][0]["LC"] == 1 and report["mean"]["LC"] is None
    assert report["formula_admissible"] is False


@pytest.mark.parametrize(
    ("source", "field", "value"),
    [
        ("gold", "doc", SECRET),
        ("gold", "engine", "mineru"),
        ("pred", "doc", SECRET),
        ("pred", "engine", "hybrid"),
    ],
)
def test_cli_identity(
    cli: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    source: str,
    field: str,
    value: str,
) -> None:
    """评分前核对标注、产物与命令行的身份，不准跨文档或跨引擎计分。"""
    directory = score.GOLD_DIR if source == "gold" else score.RUNS_DIR / "mineru"
    payload = score.read_run(directory / "fixture.json")
    if field == "doc":
        payload["doc"] = value
    else:
        payload["engine"] = value
    runner = Mock()
    monkeypatch.setattr(subprocess, "run", runner)
    assert score.main(["--engine", "mineru", "--alias", "fixture"]) == 1
    runner.assert_not_called()
    captured = capsys.readouterr()
    assert captured.err == "invalid_input\n"
    text = (cli / "score-mineru.json").read_text()
    assert SECRET not in text + captured.out
    report = json.loads(text)
    assert report["formula_admissible"] is False
    assert report["mean"]["LC"] is None and report["mean"]["FS"] is None
    assert report["docs"] == [
        {"doc": "fixture", "error": "invalid_input", "formula_admissible": False}
    ]
