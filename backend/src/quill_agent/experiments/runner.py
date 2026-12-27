"""显式批准后才进入现有离线 Docker 沙箱。没有宿主机回退。"""

import asyncio
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from quill_agent.agent import sandbox
from quill_agent.db.models import utcnow
from quill_agent.errors import ApiError, ErrorCode

from . import store
from .measure import assess, data_payload, fingerprint
from .source import verify
from .types import MAX_LOG, Approval, Record, Result, Snapshot, State

_MAX_ACTIVE = 2
_gate = asyncio.Lock()


@dataclass(frozen=True, slots=True)
class _Job:
    file_id: str
    task: asyncio.Task[None]


_active: dict[str, _Job] = {}


async def _execute(snapshot: Snapshot, data_json: str) -> tuple[State, Result]:
    try:
        run = await sandbox.run_python_sandbox(
            snapshot.plan.code,
            data_json=data_json,
            mode="docker",
            timeout_seconds=snapshot.timeout_seconds,
            max_output_bytes=MAX_LOG,
        )
        return assess(snapshot.plan, run)
    except asyncio.CancelledError:
        return "cancelled", Result(reason="实验已停止")
    except TimeoutError:
        return "timeout", Result(reason="容器执行超时")
    except Exception:  # noqa: BLE001 不把容器启动参数、宿主路径或异常堆栈写入报告
        return "failed", Result(reason="无法取得容器结果，请检查本机 Docker 状态")


async def _run(
    factory: async_sessionmaker[AsyncSession], run_id: str, snapshot: Snapshot, data_json: str
) -> None:
    state, result = await _execute(snapshot, data_json)
    async with factory() as db:
        await store.finish(db, run_id, state, result)


async def approve(db: AsyncSession, file_id: str, run_id: str, body: Approval) -> Record:
    """审核指纹绑定整份原文与判据，容器不可用或未确认时保持待审。"""
    row = await store.find(db, file_id, run_id)
    frozen = Snapshot.model_validate(row.snapshot)
    if not (
        body.approved
        and row.state == "review"
        and body.fingerprint == row.fingerprint == fingerprint(frozen)
    ):
        raise ApiError(ErrorCode.EXPERIMENT_CONFLICT, "请核对完整方案后再批准")
    payload, missing = data_payload(frozen.plan)
    if missing:
        raise ApiError(ErrorCode.EXPERIMENT_INVALID, missing)
    if frozen.image != sandbox.DEFAULT_SANDBOX_IMAGE or not await sandbox.sandbox_ready():
        raise ApiError(ErrorCode.EXPERIMENT_OFFLINE)
    await verify(db, frozen.source)
    async with _gate:
        if len(_active) >= _MAX_ACTIVE or any(job.file_id == file_id for job in _active.values()):
            raise ApiError(ErrorCode.EXPERIMENT_CONFLICT, "实验正在运行，请等待完成或停止后再试")
        await store.start(db, row, frozen)
        factory = async_sessionmaker(db.bind, expire_on_commit=False)
        task = asyncio.create_task(_run(factory, run_id, frozen, payload))
        _active[run_id] = _Job(file_id, task)
        task.add_done_callback(lambda _: _active.pop(run_id, None))
    return store.report(row)


async def _stop(*, file_id: str | None = None, run_id: str | None = None) -> None:
    # 批准提交与任务登记之间可能收到停止或删除。等待登记结束再取任务，锁外等容器退出。
    async with _gate:
        tasks = [
            job.task
            for key, job in _active.items()
            if (file_id is None or job.file_id == file_id) and (run_id is None or key == run_id)
        ]
        for task in tasks:
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def cancel(db: AsyncSession, file_id: str, run_id: str) -> Record:
    """先争取终态，再等待容器完成清理。"""
    row = await store.find(db, file_id, run_id)
    elapsed = int((utcnow() - row.approved_at).total_seconds() * 1000) if row.approved_at else 0
    result = Result(reason="已按请求停止，本次没有判定结果", duration_ms=max(elapsed, 0))
    if not await store.finish(db, run_id, "cancelled", result):
        raise ApiError(ErrorCode.EXPERIMENT_CONFLICT)
    await _stop(run_id=run_id)
    return await store.detail(db, file_id, run_id)


async def stop_all(file_id: str | None = None) -> None:
    """软删原件和关服时收回容器，永久删除时数据库外键会清除记录。"""
    await _stop(file_id=file_id)
