"""论文指标复算回归。使用临时数据库、模拟模型与假容器，绝不执行用户代码。"""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import httpx
import pymupdf
import pytest
from fastapi import UploadFile
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from test_agent_hybrid_qa import SETTINGS, _TestEnv
from test_markdown_source import _drain, _isolated, _visible

from quill_agent import config, main, schemas
from quill_agent.agent import sandbox
from quill_agent.db import engine as db_engine
from quill_agent.db.models import File, PaperExperiment
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.experiments import measure, planner, runner, store
from quill_agent.experiments.types import MAX_DATA, Plan, Record, Snapshot, Source
from quill_agent.model_providers.client import Completion
from quill_agent.parse import load_blocks

_SAMPLE = (Path(__file__).parent / "fixtures" / "attention-recheck.md").read_bytes()
_PLAN = Plan(
    claim="前向延迟增加 23.29%",
    metric="increase_pct",
    unit="%",
    expected=23.29,
    input_json='{"heads_1_ms":0.261365,"heads_8_ms":0.322235}',
    params_json='{"scale":100}',
    seed=20260717,
    code='import json\na=DATA["input"]\nprint(json.dumps({"increase_pct":'
    '(a["heads_8_ms"]/a["heads_1_ms"]-1)*DATA["params"]["scale"]}))',
)


def _fake(**changes: object) -> sandbox.SandboxResult:
    fields = {
        "ok": True,
        "exit_code": 0,
        "stdout": '{"increase_pct":23.289}',
        "stderr": "",
        "timed_out": False,
        "truncated": False,
        "backend": "docker",
        "duration_ms": 4,
        "image_id": "sha256:fixture",
        "error": None,
    }
    return cast(sandbox.SandboxResult, SimpleNamespace(**(fields | changes)))


@pytest.mark.parametrize(
    "output",
    [
        "",
        "true",
        '{"increase_pct":true}',
        '{"increase_pct":"23.29"}',
        '{"increase_pct":NaN}',
        '{"increase_pct":1e9999}',
        '{"increase_pct":null}',
        '{"other":23.29}',
        '{"increase_pct":23.29,"passed":true}',
        '{"increase_pct":0,"increase_pct":23.29}',
        '{"increase_pct":23.29}\nextra',
    ],
)
def test_reject_unverifiable_output(output: str) -> None:
    """缺少数值、非有限、重复键或额外输出不得判为通过。"""
    state, result = measure.assess(_PLAN, _fake(stdout=output))
    assert state == "invalid" and result.measured is None


def test_comparison_and_limits() -> None:
    """误差边界包含本身，区分超出、失败、超时、截断和错误运行环境。"""
    assert measure.assess(_PLAN, _fake(stdout='{"increase_pct":23.30}'))[0] == "passed"
    state, result = measure.assess(_PLAN, _fake(stdout='{"increase_pct":12}'))
    assert state == "mismatch" and result.difference == -11.29
    assert measure.assess(_PLAN, _fake(timed_out=True))[0] == "timeout"
    assert measure.assess(_PLAN, _fake(exit_code=1))[0] == "failed"
    assert measure.assess(_PLAN, _fake(backend="process"))[0] == "failed"
    assert measure.assess(_PLAN, _fake(truncated=True))[0] == "invalid"
    assert measure.assess(_PLAN, _fake(stderr="x" * 17000))[0] == "invalid"
    for bad in ("[NaN]", '{"n":1,"n":2}', "true", json.dumps(["x" * MAX_DATA])):
        with pytest.raises(ApiError):
            measure.data_payload(_PLAN.model_copy(update={"input_json": bad}))


@dataclass(slots=True)
class _Lab:
    env: _TestEnv
    file_id: str
    source: Source
    run: AsyncMock
    ready: AsyncMock

    @property
    def path(self) -> str:
        return f"/api/files/{self.file_id}/experiments"

    def submit(self, **changes: object) -> dict[str, object]:
        return {"source": self.source.model_dump(), "plan": _PLAN.model_dump() | changes}


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Lab]:
    """真实上传、解析与迁移，替代所有容器及网络入口。"""
    env = _isolated(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DERIVED_DIR", env.derived_dir)
    monkeypatch.setattr(db_engine, "SessionFactory", env.session_factory)
    ready = AsyncMock(return_value=True)
    run = AsyncMock(return_value=_fake())
    monkeypatch.setattr(sandbox, "sandbox_ready", ready)
    monkeypatch.setattr(sandbox, "run_python_sandbox", run)
    monkeypatch.setattr(planner.settings, "load_settings", lambda: SETTINGS)

    async def upload() -> str:
        async with env.session_factory() as db:
            row = await main.upload_file(
                env.project_id, db, UploadFile(BytesIO(_SAMPLE), filename="attention.md")
            )
        await _drain()
        return row["id"]

    file_id = asyncio.run(upload())
    doc = load_blocks(env.derived_dir / file_id)
    block = next(b for b in doc["blocks"] if "0.261365" in b["text"])
    source = Source(revision=doc["parse_revision"], block_id=block["id"], quote=block["text"])
    try:
        yield _Lab(env, file_id, source, run, ready)
    finally:
        asyncio.run(env.engine.dispose())


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


def _record(response: httpx.Response) -> Record:
    assert response.status_code == 200, response.text
    return Record.model_validate_json(response.content)


async def _approved(lab: _Lab, api: httpx.AsyncClient, draft: Record) -> Record:
    path = f"{lab.path}/{draft.id}/approve"
    body = {"approved": True, "fingerprint": draft.fingerprint}
    running = _record(await api.post(path, json=body))
    assert running.state == "running" and running.approved_at
    return running


async def _completed(lab: _Lab, api: httpx.AsyncClient, draft: Record) -> Record:
    await _approved(lab, api, draft)
    if job := runner._active.get(draft.id):
        await job.task
    return _record(await api.get(f"{lab.path}/{draft.id}"))


def test_review_approval_repeat_and_delete(lab: _Lab) -> None:
    """审批前零执行、绑定审核指纹和当前原件，重跑另建只读快照，独立删除。"""

    async def scenario() -> None:
        async with _client() as api:
            draft = _record(await api.post(lab.path, json=lab.submit()))
            assert draft.state == "review" and draft.snapshot.source.location == "第 3 段"
            path = f"{lab.path}/{draft.id}"
            approval = {"approved": True, "fingerprint": draft.fingerprint}
            for patch in ({"approved": False}, {"fingerprint": "0" * 64}):
                rejected = await api.post(path + "/approve", json=approval | patch)
                assert rejected.status_code == 409
            lab.ready.return_value = False
            assert (await api.post(path + "/approve", json=approval)).status_code == 412
            lab.run.assert_not_awaited()
            lab.ready.return_value = True
            passed = await _completed(lab, api, draft)
            assert passed.state == "passed" and passed.result and passed.result.difference == -0.001
            assert passed.result.image_id == "sha256:fixture"
            assert (await api.post(path + "/approve", json=approval)).status_code == 409
            lab.run.assert_awaited_once()
            options = lab.run.await_args.kwargs
            assert options["mode"] == "docker" and options["timeout_seconds"] == 30
            assert json.loads(options["data_json"]) == {
                "input": json.loads(_PLAN.input_json),
                "params": {"scale": 100},
                "seed": 20260717,
            }
            trial = _record(await api.post(path + "/repeat"))
            assert trial.snapshot.base_id == draft.id and trial.snapshot.plan == _PLAN
            assert trial.id != draft.id and trial.state == "review" and not trial.approved_at
            lab.run.return_value = _fake(stdout='{"increase_pct":15}')
            assert (await _completed(lab, api, trial)).state == "mismatch"
            assert (await api.delete(path)).status_code == 200
            assert (await api.get(path)).status_code == 404
            assert len((await api.get(lab.path)).json()["items"]) == 1

    asyncio.run(scenario())


def test_missing_source_version_and_materials(lab: _Lab) -> None:
    """缺材料时留缺口，旧引用或磁盘原件变化后不可批准。"""

    async def scenario() -> None:
        async with _client() as api:
            draft = _record(await api.post(lab.path, json=lab.submit()))
            missing = _record(
                await api.post(lab.path, json=lab.submit(input_json="", expected=None))
            )
            assert (
                missing.state == "missing"
                and missing.result
                and "缺少对照" in missing.result.reason
            )
            body = {"approved": True, "fingerprint": missing.fingerprint}
            assert (
                await api.post(f"{lab.path}/{missing.id}/approve", json=body)
            ).status_code == 409
            bad = lab.submit() | {"source": lab.source.model_dump() | {"quote": "编造句子"}}
            assert (await api.post(lab.path, json=bad)).status_code == 400
            async with lab.env.session_factory() as db:
                raw = await main.file_raw(lab.file_id, db)
                await asyncio.to_thread(Path(raw.path).write_bytes, _SAMPLE + b"\n")
                path = f"{lab.path}/{draft.id}"
                assert _record(await api.get(path)).stale
                body["fingerprint"] = draft.fingerprint
                assert (await api.post(path + "/approve", json=body)).status_code == 409
                await main.reparse_file(lab.file_id, db)
            await _drain()
            assert (await api.post(lab.path, json=lab.submit())).status_code == 409
            assert _record(await api.get(path)).snapshot.plan == _PLAN
            assert all(row["stale"] for row in (await api.get(lab.path)).json()["items"])
            lab.run.assert_not_awaited()

    asyncio.run(scenario())


def test_model_receives_only_excerpt_and_claim(lab: _Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """仅发送精确片段，模型结果与人工修改都须审查，模型不授予执行权限。"""
    complete = AsyncMock(return_value=Completion(text=_PLAN.model_dump_json(), usage=None))
    monkeypatch.setattr(planner.client, "complete", complete)

    async def scenario() -> None:
        async with _client() as api:
            req = {"source": lab.source.model_dump(), "claim": "请复算"}
            draft = _record(await api.post(lab.path + "/suggest", json=req))
            assert draft.state == "review" and draft.snapshot.model == SETTINGS.model
            assert complete.await_args
            sent = complete.await_args.args[1][1]["content"]
            assert json.loads(sent) == {"选文": lab.source.quote, "目标": "请复算"}
            edited = _record(
                await api.post(lab.path, json=lab.submit(seed=12) | {"base_id": draft.id})
            )
            assert (
                edited.snapshot.model == SETTINGS.model and edited.fingerprint != draft.fingerprint
            )
            lab.run.assert_not_awaited()

    asyncio.run(scenario())


def _hold_run(lab: _Lab) -> tuple[asyncio.Event, asyncio.Event]:
    started, release = asyncio.Event(), asyncio.Event()

    async def wait(*_args: object, **_kwargs: object) -> sandbox.SandboxResult:
        started.set()
        await release.wait()
        return _fake()

    lab.run.side_effect = wait
    return started, release


def test_cancel_soft_delete_and_cascade(lab: _Lab) -> None:
    """停止后拒绝迟到的结果；软删回收运行，恢复保留记录，永久删除级联。"""
    started, _ = _hold_run(lab)

    async def scenario() -> None:
        async with _client() as api:
            draft = _record(await api.post(lab.path, json=lab.submit()))
            await _approved(lab, api, draft)
            await asyncio.wait_for(started.wait(), timeout=2)
            path = f"{lab.path}/{draft.id}"
            assert (await api.get(path + "/progress")).json() == {"state": "running"}
            assert (await api.delete(path)).status_code == 409
            assert _record(await api.post(path + "/cancel")).state == "cancelled"
            assert (await api.get(path + "/progress")).json() == {"state": "cancelled"}
            assert draft.id not in runner._active
            async with lab.env.session_factory() as db:
                assert not await store.finish(db, draft.id, *measure.assess(_PLAN, _fake()))
                other = _record(await api.post(path + "/repeat"))
                await _approved(lab, api, other)
                await main.delete_file(lab.file_id, db)
                assert (await api.get(path)).status_code == 404
                await main.restore_file(lab.file_id, db)
                assert _record(await api.get(f"{lab.path}/{other.id}")).state == "cancelled"
                await db.execute(delete(File).where(File.id == lab.file_id))
                await db.commit()
                assert await db.get(PaperExperiment, draft.id) is None

    asyncio.run(scenario())


def test_pdf_evidence_is_bound_to_current_file(lab: _Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实 PyMuPDF 解析与页面位置，跨文献记录不可见。"""
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((70, 100), "CPU latency increase = 23.29%")
        data = pdf.tobytes()
    monkeypatch.setattr(main, "is_scanned", lambda _path: False)

    async def offline(file_id: str) -> None:
        await main._finish_parse(file_id, 1, enrich=True, detail="结构补充未启用")

    monkeypatch.setattr(main, "run_enrich", offline)

    async def scenario() -> None:
        async with lab.env.session_factory() as db:
            row = await main.upload_file(
                lab.env.project_id, db, UploadFile(BytesIO(data), filename="measurement.pdf")
            )
        await _drain()
        doc = await asyncio.to_thread(load_blocks, lab.env.derived_dir / row["id"])
        block = next(b for b in doc["blocks"] if "23.29%" in b["text"])
        source = Source(revision=doc["parse_revision"], block_id=block["id"], quote="23.29%")
        async with _client() as api:
            path = f"/api/files/{row['id']}/experiments"
            draft = _record(
                await api.post(path, json=lab.submit() | {"source": source.model_dump()})
            )
            assert draft.snapshot.source.location == "第 1 页"
            assert draft.snapshot.source.engine == "pymupdf"
            assert (await api.get(f"{lab.path}/{draft.id}")).status_code == 404
            assert (await api.delete(f"{lab.path}/{draft.id}")).status_code == 404
            assert not _record(await api.get(f"{path}/{draft.id}")).stale
            lab.run.assert_not_awaited()

    asyncio.run(scenario())


def test_capacity_and_recovery(lab: _Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """满额时不覆盖原方案，重启只终止上次运行中的实验。"""
    monkeypatch.setattr(store, "MAX_RECORDS", 1)

    async def scenario() -> None:
        async with _client() as api:
            draft = _record(await api.post(lab.path, json=lab.submit()))
            assert (await api.post(lab.path, json=lab.submit(seed=3))).status_code == 409
            async with lab.env.session_factory() as db:
                row = await store.find(db, lab.file_id, draft.id)
                await store.start(db, row, draft.snapshot)
                await store.recover(db)
                await db.commit()
            after = _record(await api.get(f"{lab.path}/{draft.id}"))
            assert after.state == "interrupted" and after.snapshot == draft.snapshot
            lab.run.assert_not_awaited()

    asyncio.run(scenario())


def test_move_keeps_same_name_sources_separate(lab: _Lab) -> None:
    """把同名材料移到同一目录，再删除其中一份，另一份原件、索引与历史实验仍可核对。"""
    extra = b"# Auxiliary\n\nquartzneedle sample"

    async def scenario() -> None:
        async with _client() as api, lab.env.session_factory() as db:
            draft = _record(await api.post(lab.path, json=lab.submit()))
            passed = await _completed(lab, api, draft)
            folder = await main.create_dir(lab.env.project_id, schemas.CreateDir(name="补充"), db)
            other = await main.upload_file(
                lab.env.project_id,
                db,
                UploadFile(BytesIO(extra), filename="attention.md"),
                folder["id"],
            )
            await _drain()
            moved = await main.move_or_rename_file(other["id"], schemas.PatchFile(dir_id=None), db)
            original = Path((await main.file_raw(lab.file_id, db)).path)
            moved_raw = Path((await main.file_raw(other["id"], db)).path)
            assert await asyncio.to_thread(original.read_bytes) == _SAMPLE
            assert await asyncio.to_thread(moved_raw.read_bytes) == extra
            assert original != moved_raw and moved["name"] == "attention (2).md"
            assert await _visible(lab.env, "quartzneedle") == {other["id"]}
            untracked = original.with_name("local.md")
            await asyncio.to_thread(untracked.write_bytes, b"external")
            with pytest.raises(ApiError) as clash:
                await main.move_or_rename_file(other["id"], schemas.PatchFile(name="local.md"), db)
            assert clash.value.code is ErrorCode.FILE_NAME_TAKEN
            assert await asyncio.to_thread(untracked.read_bytes) == b"external"
            await main.delete_file(other["id"], db)
            assert not await _visible(lab.env, "quartzneedle")
            assert await asyncio.to_thread(original.read_bytes) == _SAMPLE
            assert _record(await api.get(f"{lab.path}/{passed.id}")) == passed

    asyncio.run(scenario())


async def _replace_material(lab: _Lab) -> None:
    assert await _visible(lab.env, "ScholarAgent") == {lab.file_id}
    async with lab.env.session_factory() as db:
        raw = await main.file_raw(lab.file_id, db)
        await asyncio.to_thread(Path(raw.path).write_bytes, b"# Updated\n\nquartzneedle sample")
        queued = await main.reparse_file(lab.file_id, db)
        assert queued["parse_revision"] == 2
    await _drain()
    assert await _visible(lab.env, "quartzneedle") == {lab.file_id}
    assert not await _visible(lab.env, "ScholarAgent")


def test_running_export_tracks_reparsed_source(lab: _Lab) -> None:
    """旧实验在冻结输入上继续。新索引发布后，无论执行中还是终态，都按旧版导出。"""
    started, release = _hold_run(lab)

    async def scenario() -> None:
        async with _client() as api:
            draft = _record(await api.post(lab.path, json=lab.submit()))
            path = f"{lab.path}/{draft.id}"
            await _approved(lab, api, draft)
            job = runner._active[draft.id]
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                await _replace_material(lab)
                assert (await api.get(lab.path)).json()["items"][0]["stale"]
                running = _record(await api.get(path))
                assert running.snapshot == draft.snapshot and running.stale
            finally:
                release.set()
                await job.task
            passed = _record(await api.get(path))
            assert passed.state == "passed" and passed.stale and passed.revision == 1
            assert passed.snapshot == draft.snapshot and passed.fingerprint == draft.fingerprint
            assert (await api.post(path + "/repeat")).status_code == 409
            lab.run.assert_awaited_once()

    asyncio.run(scenario())


def _delay_registration(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """在真实批准提交后暂缓返回，直至删除提交并要求回收任务。"""
    committed, deleting = asyncio.Event(), asyncio.Event()
    start, stop = store.start, runner.stop_all

    async def delayed_start(db: AsyncSession, row: PaperExperiment, snapshot: Snapshot) -> None:
        await start(db, row, snapshot)
        committed.set()
        await asyncio.wait_for(deleting.wait(), timeout=3)

    async def deleting_file(file_id: str | None = None) -> None:
        deleting.set()
        await stop(file_id)

    monkeypatch.setattr(runner, "_gate", asyncio.Lock())
    monkeypatch.setattr(store, "start", delayed_start)
    monkeypatch.setattr(runner, "stop_all", deleting_file)
    return committed, deleting


def test_delete_between_approval_and_registration(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """批准刚提交、任务还未登记时删除，返回前也必须收回任务，撤回后不能重新执行。"""
    committed, deleting = _delay_registration(monkeypatch)
    _hold_run(lab)

    async def scenario() -> None:
        async with _client() as api, lab.env.session_factory() as db:
            draft = _record(await api.post(lab.path, json=lab.submit()))
            approval = asyncio.create_task(_approved(lab, api, draft))
            try:
                await asyncio.wait_for(committed.wait(), timeout=3)
                await asyncio.wait_for(main.delete_file(lab.file_id, db), timeout=3)
                await approval
                assert draft.id not in runner._active
                await main.restore_file(lab.file_id, db)
                record = _record(await api.get(f"{lab.path}/{draft.id}"))
                assert record.state == "cancelled" and record.snapshot == draft.snapshot
            finally:
                deleting.set()
                await asyncio.gather(approval, return_exceptions=True)
                await runner.stop_all(lab.file_id)

    asyncio.run(scenario())
