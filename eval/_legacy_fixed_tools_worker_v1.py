"""Private worker for the versioned synthetic fixed-catalog rehearsal."""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

if (
    __name__ != "__main__"
    or os.environ.get("PYTHON_DOTENV_DISABLED") != "1"
    or os.environ.get("QUILL_LEGACY_FIXED_TOOLS_WORKER_V1") != "1"
    or os.environ.get("QUILL_DATA_DIR") != os.environ.get("HOME")
    or os.environ.get("QUILL_PROJECTS_DIR") != os.environ.get("HOME")
    or os.environ.get("TMPDIR") != os.environ.get("HOME")
    or Path(os.environ.get("HOME", "/")).resolve() != Path.cwd()
    or os.environ.get("QUILL_DATABASE_URL") != "sqlite+aiosqlite:///:memory:"
):
    raise SystemExit(2)

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "backend" / "src"))

from legacy_fixed_tools_v1 import fixed_tools_plan  # noqa: E402
from quill_agent.agent import routing  # noqa: E402

with patch.object(routing, "plan", fixed_tools_plan):
    runpy.run_path(str(HERE / "pilot35_native.py"), run_name="__main__")
