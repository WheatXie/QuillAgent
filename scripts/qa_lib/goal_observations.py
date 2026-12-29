"""研究目标的运行与归档共用相同的观察协议。"""

import sys

from qa_lib.catalog import REPO_ROOT

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.goal_observations import ACTIONS, NOTE_HASHES, observe, verified, verified_native

__all__ = ["ACTIONS", "NOTE_HASHES", "observe", "verified", "verified_native"]
