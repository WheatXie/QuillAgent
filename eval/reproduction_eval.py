"""两条内置论文验收用例。走真实 ASGI 和本机 Docker，标准输出只写结果 JSON。

backend/.venv/bin/python eval/reproduction_eval.py > /tmp/reproduction.json
仅在本机已经具备 python:3.13-slim 时执行。使用独立临时项目和 SQLite，不读 .env。
合成分量试验的出处、假设及预定判据见 datasets/scaled-dot-product.v1.md。
"""

import argparse
import asyncio
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import httpx
from alembic import command
from alembic.config import Config
from fastapi import FastAPI

from early_stop import checkpoint, machine, reject
from quill_agent.experiments.types import Plan, Record, Source

_ROOT = Path(__file__).resolve().parents[1]
_NOTE = _ROOT / "eval" / "datasets" / "scaled-dot-product.v1.md"
_LATENCY = _ROOT / "backend" / "tests" / "fixtures" / "attention-recheck.md"
_PAPER = "https://papers.nips.cc/paper_files/paper/2017/file/3f5ee243547dee91fbd053c1c4a845aa-Paper.pdf#page=4"
_DIM = 64
_PAIRS = 4096
_SEED = 1729
_TOLERANCE = 0.10

# 只用内置源码，不把资料、模型回答或命令行字符串当作可执行内容。
_SAMPLE_CODE = """import json, math, random, statistics
data = DATA["input"]
rng = random.Random(DATA["seed"])
d = data["dimension"]
denominator = math.sqrt(d) if DATA["params"]["scaled"] else 1
scores = []
for _ in range(data["pairs"]):
    q = [rng.choice(data["levels"]) for _ in range(d)]
    k = [rng.choice(data["levels"]) for _ in range(d)]
    dot = sum(x * y for x, y in zip(q, k, strict=True))
    scores.append(dot / denominator)
print(json.dumps({"score_variance": statistics.variance(scores)}))
"""
_LATENCY_CODE = """import json
start = DATA["input"]["heads_1_ms"]
end = DATA["input"]["heads_8_ms"]
gain = (end / start - 1) * DATA["params"]["scale"]
print(json.dumps({"increase_pct": gain}))
"""


def _sample(*, scaled: bool) -> Plan:
    return Plan(
        scope="sample",
        claim=("按 √d_k 缩放" if scaled else "负对照，移除缩放") + "，检验分数方差是否接近 1",
        metric="score_variance",
        expected=1,
        tolerance=_TOLERANCE,
        seed=_SEED,
        input_json=json.dumps({"dimension": _DIM, "pairs": _PAIRS, "levels": [-1, 1]}),
        params_json=json.dumps({"scaled": scaled}),
        code=_SAMPLE_CODE,
    )


def _latency(quote: str) -> Plan:
    values = re.search(r"从 ([\d.]+) 毫秒升至 ([\d.]+) 毫秒，增幅为 ([\d.]+)%", quote)
    if not values or values[3] != "23.29":
        raise ValueError("未找到约定的延迟复算原文")
    return Plan(
        claim="从 1 头增至 8 头时的中位延迟增幅",
        metric="increase_pct",
        unit="%",
        expected=float(values[3]),
        tolerance=0.01,
        seed=20260717,
        input_json=json.dumps({"heads_1_ms": float(values[1]), "heads_8_ms": float(values[2])}),
        params_json='{"scale":100}',
        code=_LATENCY_CODE,
    )


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args],
        check=True,
        text=True,
        capture_output=True,
        timeout=10,
    ).stdout.strip()


def _environment(root: Path) -> dict[str, str]:
    host = os.getenv("DOCKER_HOST") or _docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    )
    if not host.startswith("unix://"):
        raise RuntimeError("只允许本地 Docker Unix 套接字")
    return {
        "HOME": str(root),
        "PATH": os.getenv("PATH", os.defpath),
        "DOCKER_CONFIG": str(root / ".docker"),
        "DOCKER_HOST": host,
        "PYTHON_DOTENV_DISABLED": "1",
        "QUILL_DATA_DIR": str(root),
        "QUILL_PROJECTS_DIR": str(root / "projects"),
        "QUILL_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'isolated.db'}",
    }


def _app(root: Path) -> FastAPI:
    # 配置模块会在首次导入时固定路径。先切到一次性环境，再加载应用和运行迁移。
    from quill_agent import config, main  # noqa: PLC0415

    if (
        root != config.DATA_DIR
        or root / "projects" != config.PROJECTS_DIR
        or root / "derived" != config.DERIVED_DIR
        or root / "trash" != config.TRASH_DIR
        or f"sqlite+aiosqlite:///{root / 'isolated.db'}" != config.DATABASE_URL
    ):
        raise RuntimeError("隔离检查失败，拒绝访问数据库")
    command.upgrade(Config(str(_ROOT / "backend" / "alembic.ini")), "head")
    return main.app


def _observe(names: set[str]) -> None:
    """只观察当前进程真正发出的 docker run 名称，不替换命令或沙箱。"""

    def capture(event: str, args: tuple[Any, ...]) -> None:
        if event != "subprocess.Popen" or args[0] != "docker":
            return
        argv = args[1]
        if argv[1] == "run" and "--name" in argv:
            name = argv[argv.index("--name") + 1]
            if re.fullmatch(r"quill-sbx-[a-f0-9]{12}", name):
                names.add(name)

    sys.addaudithook(capture)


def _cleanup(names: set[str]) -> int:
    """额外清理限于本进程发出的确切名称；禁止批量清理共享 Docker。"""
    forced = 0
    for name in names:
        args = ("container", "ls", "-a", "--filter", f"name=^/{name}$", "--format", "{{.Names}}")
        if _docker(*args) == name:
            _docker("rm", "--force", name)
            forced += 1
        if _docker(*args):
            reject("container_remaining")
    return forced


def _ok(response: httpx.Response) -> dict[str, Any]:
    response.raise_for_status()
    return response.json()


def _report(response: httpx.Response) -> Record:
    return Record.model_validate(_ok(response))


async def _wait(api: httpx.AsyncClient, project: str, fid: str, revision: int) -> None:
    async with asyncio.timeout(20):
        while True:
            tree = _ok(await api.get(f"/api/projects/{project}/tree"))
            row = next(f for f in tree["files"] if f["id"] == fid)
            if row["status"] == "failed" or row["index_status"] == "failed":
                raise RuntimeError("本地解析或索引失败")
            if (
                row["status"] == row["index_status"] == "ready"
                and row["parse_revision"] == revision
            ):
                return
            await asyncio.sleep(0.05)


@dataclass(frozen=True)
class _Paper:
    api: httpx.AsyncClient
    fid: str
    source: Source
    digest: str

    @property
    def path(self) -> str:
        return f"/api/files/{self.fid}/experiments"

    async def draft(self, plan: Plan) -> Record:
        body = {"source": self.source.model_dump(), "plan": plan.model_dump()}
        return _report(await self.api.post(self.path, json=body))

    async def run(self, draft: Record, plan: Plan, expected: str = "passed") -> Record:
        path = f"{self.path}/{draft.id}"
        reviewed = _report(await self.api.get(path))
        snapshot = reviewed.snapshot
        # 只为上述两项确定性用例签批。核对服务端返回的选文、原件和全部冻结字段。
        if not (
            reviewed == draft
            and not reviewed.stale
            and draft.state == "review"
            and draft.approved_at is None
            and snapshot.plan == plan
            and snapshot.model is None
            and snapshot.source.file_id == self.fid
            and snapshot.source.file_hash == self.digest
            and snapshot.source.block_id == self.source.block_id
            and snapshot.source.quote == self.source.quote
            and snapshot.source.revision == self.source.revision
            and snapshot.image == "python:3.13-slim"
            and snapshot.timeout_seconds == 30
        ):
            reject("snapshot_binding")
        body = {"approved": True, "fingerprint": reviewed.fingerprint}
        started = _report(await self.api.post(path + "/approve", json=body))
        assert started.state == "running" and started.approved_at, reject("approval_started")
        async with asyncio.timeout(45):
            while True:
                if _ok(await self.api.get(path + "/progress"))["state"] != "running":
                    break
                await asyncio.sleep(0.08)
        report = _report(await self.api.get(path))
        assert report.snapshot == snapshot and report.fingerprint == reviewed.fingerprint, reject(
            "snapshot_binding"
        )
        assert report.state == expected, reject("run_state")
        out = report.result
        assert out and out.backend == "docker" and out.image_id and out.exit_code == 0, reject(
            "run_output"
        )
        assert out.measured is not None and not out.truncated and not out.error, reject(
            "run_output"
        )
        assert json.loads(out.stdout) == {plan.metric: out.measured}, reject("run_output")
        return report


async def _upload(api: httpx.AsyncClient, pid: str, path: Path, marker: str) -> _Paper:
    data = await asyncio.to_thread(path.read_bytes)
    files = {"file": (path.name, data, "text/markdown")}
    row = _ok(await api.post(f"/api/projects/{pid}/files", files=files))
    fid = row["id"]
    await _wait(api, pid, fid, 1)
    doc = _ok(await api.get(f"/api/files/{fid}/blocks"))
    assert doc["file_id"] == fid and doc["engine"] == "markdown"
    (block,) = (b for b in doc["blocks"] if marker in b["text"])
    assert block["text"] in data.decode()
    source = Source(revision=doc["parse_revision"], block_id=block["id"], quote=block["text"])
    return _Paper(api, fid, source, sha256(data).hexdigest())


def _value(report: Record) -> float:
    assert report.result and report.result.measured is not None
    return report.result.measured


async def _sample_runs(paper: _Paper) -> tuple[Record, Record, Record]:
    with checkpoint("scaled"):
        plan = _sample(scaled=True)
        first = await paper.run(await paper.draft(plan), plan)
    with checkpoint("repeat"):
        new = _report(await paper.api.post(f"{paper.path}/{first.id}/repeat"))
        assert new.id != first.id and new.snapshot.base_id == first.id, reject("repeat_binding")
        second = await paper.run(new, plan)
        assert first.result and second.result and first.result.stdout == second.result.stdout, (
            reject("repeat_output")
        )
    with checkpoint("unscaled_control"):
        control_plan = _sample(scaled=False)
        control = await paper.run(await paper.draft(control_plan), control_plan, "mismatch")
        assert abs(_value(first) - 1) <= _TOLERANCE and abs(_value(control) - 1) > _TOLERANCE, (
            reject("control_range")
        )
    with checkpoint("variance_ratio"):
        assert math.isclose(_value(control), _DIM * _value(first), rel_tol=1e-12), reject(
            "variance_ratio"
        )
    return first, second, control


def _blocked(response: httpx.Response, code: int) -> int:
    assert response.status_code == 409, reject(
        "guard_accepted" if 200 <= response.status_code < 300 else "guard_status"
    )
    actual = response.json()["code"]
    assert type(actual) is int and actual == code, reject("guard_binding")
    return actual


def _response(response: httpx.Response, path: str, code: int) -> dict[str, int]:
    actual = _blocked(response, code)
    request = response.request
    assert request.method == "POST" and request.url.path in {path + "/approve", path + "/repeat"}, (
        reject("guard_binding")
    )
    return {
        "repeat": int(request.url.path.endswith("/repeat")),
        "http_status": response.status_code,
        "service_code": actual,
    }


async def _approval(
    paper: _Paper, draft: Record, body: dict[str, object], code: int
) -> dict[str, int]:
    path = f"{paper.path}/{draft.id}"
    response = await paper.api.post(path + "/approve", json=body)
    readings = _response(response, path, code)
    sent = json.loads(response.request.content)
    assert sent == body and sent["approved"] is True, reject("guard_binding")
    # 只读同一草稿，避免将第二次拒绝后的终态套用到第一次审批。
    after = _report(await paper.api.get(path))
    assert after.id == draft.id and after.fingerprint == draft.fingerprint, reject("guard_binding")
    return readings | {
        "same_fingerprint": int(sent["fingerprint"] == draft.fingerprint),
        "stale": int(after.stale),
        "approved": int(after.approved_at is not None),
        "review": int(after.state == "review" and after.result is None),
    }


async def _guards(
    paper: _Paper, first: Record, pid: str, folder: Path
) -> dict[str, dict[str, int]]:
    with checkpoint("wrong_fingerprint"):
        draft = await paper.draft(_sample(scaled=True))
        path = f"{paper.path}/{draft.id}"
        api = paper.api
        bad = {"approved": True, "fingerprint": "0" * 64}
        wrong = await _approval(paper, draft, bad, 40917)
    with checkpoint("changed_file"):
        copy = folder / _NOTE.name
        source = await asyncio.to_thread(copy.read_bytes)
        assert sha256(source).hexdigest() == paper.digest, reject("source_changed")
        await asyncio.to_thread(copy.write_bytes, source + b"\n\nUpdated revision.\n")
        assert _report(await api.get(path)).stale, reject("stale_flag")
        approval = {"approved": True, "fingerprint": draft.fingerprint}
        changed = await _approval(paper, draft, approval, 40918)
    with checkpoint("repeat_old_revision"):
        parsed = _ok(await api.post(f"/api/files/{paper.fid}/parse"))
        assert parsed["parse_revision"] == 2, reject("revision_binding")
        await _wait(api, pid, paper.fid, 2)
        old = f"{paper.path}/{first.id}"
        stale = _response(await api.post(old + "/repeat"), old, 40918)
    with checkpoint("retention"):
        retained = _report(await api.get(old))
        assert (
            retained.stale
            and retained.result == first.result
            and retained.snapshot == first.snapshot
        ), reject("retention")
        rows = _ok(await api.get(paper.path))["items"]
        assert len(rows) == 4 and all(row["stale"] for row in rows), reject("retention")
        assert _report(await api.get(path)).approved_at is None, reject("retention")
        stale.update(
            stale=int(retained.stale),
            approved=int(retained.approved_at is not None),
            retained=int(
                retained.id == first.id
                and retained.state == first.state
                and retained.result == first.result
                and retained.snapshot == first.snapshot
            ),
            history_size=len(rows),
        )
    return {"wrong_fingerprint": wrong, "changed_file": changed, "repeat_old_revision": stale}


async def _suite(api: httpx.AsyncClient, root: Path) -> dict[str, object]:
    project = _ok(await api.post("/api/projects", json={"name": "缩放与方差核验"}))
    pid = project["id"]
    folder = root / "projects" / pid
    if not re.fullmatch(r"[0-9a-f]+", pid) or str(folder) != project["path"]:
        raise RuntimeError("仅能使用临时资料目录")
    with checkpoint("latency"):
        latency = await _upload(api, pid, _LATENCY, "增幅为")
        if not _ok(await api.get(latency.path))["ready"]:
            raise RuntimeError("需要预装本地镜像 python:3.13-slim，未尝试拉取或宿主执行")
        plan = _latency(latency.source.quote)
        original = await latency.run(await latency.draft(plan), plan)
        values = json.loads(plan.input_json, parse_float=Decimal)
        reference = (values["heads_8_ms"] / values["heads_1_ms"] - 1) * 100
        assert math.isclose(_value(original), float(reference), rel_tol=1e-12), reject(
            "latency_value"
        )
    sample = await _upload(api, pid, _NOTE, "原始点积")
    first, repeat, control = await _sample_runs(sample)
    guards = await _guards(sample, first, pid, folder)
    with checkpoint("images"):
        assert original.result and first.result and control.result and repeat.result
        assert (
            len(
                {x.image_id for x in (original.result, first.result, repeat.result, control.result)}
            )
            == 1
        ), reject("image_binding")
    return {
        "source": _PAPER,
        "scope": "仅复算报告增幅与模拟 softmax 前分数方差，未重训或复测原硬件",
        "standard_error": math.sqrt((3 - 2 / _DIM - (_PAIRS - 3) / (_PAIRS - 1)) / _PAIRS),
        "runs": {
            name: row.model_dump(mode="json")
            for name, row in (
                ("latency", original),
                ("scaled", first),
                ("repeat", repeat),
                ("unscaled_control", control),
            )
        },
        "repeat_stdout_identical": True,
        "variance_ratio": _value(control) / _value(first),
        "blocked": {name: m["service_code"] for name, m in guards.items()},
        "guards": guards,
        "retained_old_result": True,
    }


async def _run(app: FastAPI, root: Path) -> dict[str, object]:
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://local", trust_env=False) as api,
    ):
        return await _suite(api, root)


def _machine(report: dict[str, Any]) -> dict[str, Any]:
    """仅输出复算判据、计划与来源指纹，省去代码、原文、路径和容器输出。"""
    runs = {}
    for name, row in report["runs"].items():
        plan = row["snapshot"]["plan"]
        runs[name] = {
            "snapshot": {
                "plan": {"input_json": plan["input_json"]},
                "plan_sha256": sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest(),
                "source_sha256": row["snapshot"]["source"]["file_hash"],
            },
            "state": row["state"],
            "approved": bool(row["approved_at"]),
            "measured": row["result"]["measured"],
            "backend": row["result"]["backend"],
        }
    keys = (
        "blocked",
        "guards",
        "containers",
        "temporary_directory_removed",
        "retained_old_result",
        "repeat_stdout_identical",
        "variance_ratio",
    )
    return {key: report[key] for key in keys} | {"runs": runs}


def main() -> None:
    """命令行专用。测试完成后释放数据库和本进程启动的沙箱，输出可复核快照。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", action="store_true", help="只输出逐题核验与原指标所需的机器报告")
    args = parser.parse_args()
    with machine("reproduction", args.cases):
        if not __debug__:
            raise RuntimeError("请勿禁用 Python 验收断言")
        with TemporaryDirectory(prefix="quill-reproduction-") as work:
            root = Path(work).resolve()
            with patch.dict(os.environ, _environment(root), clear=True):
                names: set[str] = set()
                _observe(names)
                try:
                    report = asyncio.run(_run(_app(root), root))
                finally:
                    with checkpoint("cleanup"):
                        forced = _cleanup(names)
                with checkpoint("container_count"):
                    assert len(names) == 4, reject("container_count")
                    report["containers"] = {
                        "started": len(names),
                        "remaining": 0,
                        "forced_cleanup": forced,
                    }
        with checkpoint("directory_check"):
            report["temporary_directory_removed"] = not root.exists()
            assert report["temporary_directory_removed"], reject("directory_remaining")
        if args.cases:
            report = _machine(report)
        output = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    print(output)


if __name__ == "__main__":
    main()
