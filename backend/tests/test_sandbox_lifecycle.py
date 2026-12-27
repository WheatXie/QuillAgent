"""沙箱生命周期只用短小、可控的计算与等待。Docker 测试只操作本次生成的名字。"""

import asyncio
import json

import pytest

from quill_agent.agent import sandbox
from quill_agent.agent.tools import ToolContext


def test_unavailable_stays_off_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """镜像缺失时，应用工具不会把计算转给本机 Python。"""

    async def unavailable() -> None:
        return None

    monkeypatch.setattr(sandbox, "_image_id", unavailable)
    monkeypatch.setenv("QUILL_SANDBOX_MODE", "subprocess")
    mode = ToolContext("offline").sandbox_mode
    assert mode == "docker"
    result = asyncio.run(sandbox.run_python_sandbox("print(12)", mode=mode))
    assert result.error == "sandbox_unavailable" and not result.ok
    assert not result.stdout and result.image_id is None


def test_caps_precede_dispatch() -> None:
    """超过输入上限、无效 JSON 和非有限数值在启动子进程前拒绝。"""
    for code, value in (
        ("一" * (1 + sandbox.MAX_CODE_BYTES // 3), None),
        ("pass", " " * (1 + sandbox.MAX_DATA_BYTES)),
        ("pass", '{"n": NaN}'),
        ("pass", "1e800"),
        ("pass", "[[]"),
    ):
        result = asyncio.run(sandbox.run_python_sandbox(code, data_json=value, mode="docker"))
        assert result.error == "invalid_input" and result.image_id is None
    assert len(sandbox._decode("中文".encode()[:5], 5).encode()) <= 5


async def _wait_for_container(names: list[str], task: asyncio.Task[object]) -> None:
    async with asyncio.timeout(8):
        while (
            not names
            or await sandbox._docker_info("inspect", "--format", "{{.State.Running}}", names[0])
            != "true"
        ):
            assert not task.done()
            await asyncio.sleep(0.06)


def test_docker_cancel_drains_and_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    """容器确实运行后再取消，结束时容器已清除，槽位可供下一份实验使用。"""
    names: list[str] = []
    command = sandbox._docker_command

    def record(name: str, image: str) -> list[str]:
        names.append(name)
        return command(name, image)

    monkeypatch.setattr(sandbox, "_docker_command", record)

    async def check() -> None:
        task = asyncio.create_task(
            sandbox.run_python_sandbox("import time; time.sleep(12)", mode="docker")
        )
        try:
            await _wait_for_container(names, task)
            assert sandbox._ACTIVE.acquire(blocking=False)
            try:
                refused = await sandbox.run_python_sandbox("print(3)", mode="docker")
                assert refused.error == "sandbox_busy" and len(names) == 1
            finally:
                sandbox._ACTIVE.release()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert await sandbox._docker_info("ps", "-aq", "--filter", "name=^/" + names[0] + "$") == ""
        result = await sandbox.run_python_sandbox(
            "print(sum(DATA))", data_json=json.dumps([1, 2, 3]), mode="docker"
        )
        assert result.ok and result.image_id and result.image_id.startswith("sha256:")
        assert result.stdout.strip() == "6"

    asyncio.run(check())
    assert sandbox._ACTIVE.acquire(blocking=False)
    assert sandbox._ACTIVE.acquire(blocking=False)
    sandbox._ACTIVE.release(2)
