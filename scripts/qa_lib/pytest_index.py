"""QA 独占的 pytest 子进程。仅将采集位置与计数交给父进程。"""

import json
import os
import sys
from collections import Counter
from pathlib import Path

import pytest

from qa_lib.catalog import registered_test_files


class _Index:
    def __init__(self, files: list[str]) -> None:
        if not files or not set(files) <= registered_test_files()[0]:
            raise ValueError
        self.files = {Path(path).absolute(): i for i, path in enumerate(files)}
        if any(path.resolve() != path for path in self.files):
            raise ValueError
        self.items: dict[str, tuple[int, int]] = {}
        self.locations: Counter[tuple[int, int, str]] = Counter()
        self.passed = self.skipped = self.collected = self.missing = 0
        self.collect_skipped = self.teardown_skipped = 0

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        """收集失败时只确认文件，无法知道未采集到多少测试。"""
        if report.failed:
            self.locations[self.files[Path(report.fspath).resolve()], 0, "collect"] += 1
        elif report.skipped:
            self.collect_skipped += 1

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        """仅在进程内以 nodeid 关联多阶段事件。"""
        for item in session.items:
            source, line, _ = item.location
            if Path(source).resolve() != item.path.resolve():
                line = None
            self.items[item.nodeid] = (
                self.files[item.path.resolve()],
                0 if line is None else line + 1,
            )
        self.collected = self.missing = len(session.items)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """调用失败和前后置错误分别计数，同一位置的参数化失败聚合。"""
        location = self.items[report.nodeid]
        if report.when == "call" or (report.when == "setup" and not report.passed):
            self.missing -= 1
        if report.failed:
            self.locations[*location, report.when] += 1
        elif report.skipped and report.when == "teardown":
            self.teardown_skipped += 1
        elif report.skipped:
            self.skipped += 1
        elif report.when == "call":
            self.passed += 1
        if report.when == "teardown":
            del self.items[report.nodeid]


def main() -> int:
    """保留独立管道，丢弃 pytest 与库的普通输出，避免缓存与默认临时文件捕获。"""
    with os.fdopen(os.dup(1), "w") as pipe, Path(os.devnull).open("w") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
        os.environ.pop("PYTEST_ADDOPTS", None)
        os.environ.pop("PYTEST_PLUGINS", None)
        files = sys.argv[1:]
        index = _Index(files)
        args = ["--rootdir=.", "-p", "no:cacheprovider", "--capture=sys", "--tb=no", "-q", *files]
        code = pytest.main(args, plugins=[index])
        rows = [[*key, count] for key, count in index.locations.items()]
        json.dump(
            [
                index.collected,
                index.passed,
                index.skipped,
                index.missing,
                index.collect_skipped,
                index.teardown_skipped,
                rows,
            ],
            pipe,
        )
        return code


if __name__ == "__main__":
    sys.exit(main())
