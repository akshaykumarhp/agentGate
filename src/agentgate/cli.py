"""`agentgate` command line.

Exit codes: 0 success / PROMOTED, 1 BLOCKED, 2 error.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from agentgate import seed as seed_mod
from agentgate import store

DEFAULT_DB = Path("data/agentgate.db")


def _cmd_seed(args: argparse.Namespace) -> int:
    seed_mod.seed(args.db, seed=args.seed)
    conn = store.connect(args.db)
    try:
        digest = store.state_hash(conn)
    finally:
        conn.close()
    print(f"Seeded {args.db} (seed={args.seed}, state_hash={digest[:12]})")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentgate", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_seed = sub.add_parser("seed", help="create the synthetic reconciliation database")
    p_seed.add_argument("--db", type=Path, default=DEFAULT_DB)
    p_seed.add_argument("--seed", type=int, default=42)
    p_seed.set_defaults(handler=_cmd_seed)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    code: int = args.handler(args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
