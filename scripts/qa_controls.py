"""离线负控复核。用法 python -B scripts/qa_controls.py <summary.json>。"""

import json
import sys
from pathlib import Path

from qa_lib.attachments import read_attachments
from qa_lib.control_evidence import verify_controls


def main(argv: list[str]) -> int:
    """0 仅表示负控未阻断，1 为阻断，2 为无法读取或调用错误。"""
    if len(argv) != 1:
        issue = "invalid_arguments"
    else:
        try:
            summary, details = read_attachments(Path(argv[0]))
        except ValueError as exc:
            issue = str(exc)
        else:
            result = verify_controls(summary, details)
            print(json.dumps(result))
            return int(result["blocked"])
    print(json.dumps({"blocked": True, "issues": [issue], "records": []}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
