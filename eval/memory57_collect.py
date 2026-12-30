"""Replay label-free #57 seeds through isolated product APIs with synthetic fixtures.

This validates the local product seams. It is not formal or independently reviewed
data collection; the fresh-input payload keeps its existing preparation schema.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def _deny_network(event: str, _args: tuple[object, ...]) -> None:
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
        raise RuntimeError("network_disabled")


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_field")
    return result


def _encode(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def _run(seeds: bytes, root: Path) -> tuple[bytes, bytes]:
    # Delay every product import until after binding SQLite and all filesystem paths.
    from eval.memory57_collect_session import Seeds, collect  # noqa: PLC0415

    from quill_agent import config  # noqa: PLC0415

    if (
        f"sqlite+aiosqlite:///{root / 'data' / 'quill.db'}" != config.DATABASE_URL
        or root / "projects" != config.PROJECTS_DIR
    ):
        raise ValueError("unbound_database")
    pack = Seeds.model_validate(json.loads(seeds, object_pairs_hook=_unique))
    payload, checks = asyncio.run(collect(pack))
    fresh = _encode(payload)
    audit = {
        "schema": "quill.memory57.collection-audit.v1",
        "evidence_kind": "synthetic_product_replay",
        "formal_collection": False,
        "independent_review_eligible": False,
        "seeds_sha256": sha256(seeds).hexdigest(),
        "fresh_sha256": sha256(fresh).hexdigest(),
        "collector_sha256": {
            f.name: sha256(f.read_bytes()).hexdigest()
            for f in sorted(Path(__file__).parent.glob("memory57_collect*.py"))
        },
        "cases": checks,
    }
    return fresh, _encode(audit)


def _collect(args: argparse.Namespace) -> None:
    if args.output.exists() or args.audit.exists() or args.output.resolve() == args.audit.resolve():
        raise FileExistsError
    with TemporaryDirectory(dir=os.environ["QUILL_DATA_DIR"]) as directory:
        root = Path(directory).resolve()
        (root / "home").mkdir()
        env = {
            "HOME": str(root / "home"),
            "QUILL_DATA_DIR": str(root / "data"),
            "QUILL_PROJECTS_DIR": str(root / "projects"),
            "PYTHON_DOTENV_DISABLED": "1",
            "TMPDIR": str(root),
        }
        with patch.dict(os.environ, env, clear=True):
            fresh, evidence = _run(args.seeds.read_bytes(), root)
    audit_created = False
    output_created = False
    try:
        with args.audit.open("xb") as audit:
            audit_created = True
            audit.write(evidence)
        with args.output.open("xb") as output:
            output_created = True
            output.write(fresh)
    except BaseException:
        if output_created:
            args.output.unlink(missing_ok=True)
        if audit_created:
            args.audit.unlink(missing_ok=True)
        raise


def main() -> int:
    """Standalone process only. Never log values, identifiers or exception text."""
    parser = argparse.ArgumentParser(
        description=(
            "Replay label-free #57 seeds through isolated product APIs using synthetic fixtures. "
            "This is not formal data collection or eligible for independent review."
        )
    )
    parser.add_argument(
        "--seeds", required=True, type=Path, help="Synthetic, label-free seed pack"
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Private fresh-input payload in the existing preparation schema",
    )
    parser.add_argument(
        "--audit", required=True, type=Path, help="Audit marked synthetic_product_replay"
    )
    args = parser.parse_args()
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    sys.addaudithook(_deny_network)
    try:
        _collect(args)
    except Exception as exc:  # noqa: BLE001  suppress private paths, input and SQL parameters
        code = str(exc) if type(exc).__name__ == "CollectionError" else type(exc).__name__
        print("collection_refused", code, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
