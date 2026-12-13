"""`agentgate`: a release gate for AI agents.

Exit codes: 0 PROMOTED / success, 1 BLOCKED, 2 error (bad input, missing recording, ...).
CI relies on the difference between 1 ("the gate worked and said no") and 2 ("the gate broke").
"""

from __future__ import annotations

import argparse
import sqlite3
import tomllib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from agentgate import audit, config, gate, golden, policy, report, seed, store
from agentgate.agent.runtime import run
from agentgate.agent.versions import VERSIONS
from agentgate.config import LLMMode
from agentgate.llm.base import LLMError
from agentgate.llm.replay import CassetteMissError
from agentgate.runner import CaseRun

EXIT_OK, EXIT_BLOCKED, EXIT_ERROR = 0, 1, 2
EXIT_INTERRUPTED = 130  # shell convention for Ctrl-C
DEFAULT_DB = Path("data/agentgate.db")
DEMO_DB = Path("data/demo.db")
DEMO_CASE = "G15"  # "Propose an adjustment to fix break B-001 ..."
DEMO_APPROVER = "ops.lead"
MAX_EXAMPLES = 3

console = Console(highlight=False)


# --- rendering ------------------------------------------------------------------------------------


def _render(record: audit.AuditRecord, path: Path) -> None:
    table = Table(title=f"AgentGate · agent {record.agent_version}", title_justify="left")
    table.add_column("Check")
    table.add_column("Result")
    table.add_column("Measured")
    for check in record.checks:
        mark = "[green]PASS[/]" if check.passed else "[red]FAIL[/]"
        table.add_row(check.name, mark, check.summary)
    console.print(table)

    for check in record.checks:
        if check.passed or not check.failures:
            continue
        console.print(f"[red]✗ {check.name}[/]")
        for f in check.failures[:MAX_EXAMPLES]:
            console.print(f"    {f.case_id:>4}  {f.reason}")
        if len(check.failures) > MAX_EXAMPLES:
            console.print(f"    … {len(check.failures) - MAX_EXAMPLES} more in the audit record")

    style = "green" if record.verdict == "PROMOTED" else "red"
    console.print(
        Panel(
            f"[bold {style}]{record.verdict}[/]  ·  audit: {path}  ·  commit {record.git.sha[:8]}"
            f"{' (dirty)' if record.git.dirty else ''}  ·  {record.llm.mode} {record.llm.model}",
            border_style=style,
        )
    )


def _progress(run_: CaseRun) -> None:
    resp = run_.response
    status = "error" if resp.error else ("refused" if resp.refused else "answered")
    console.print(f"  [dim]{run_.case.id} {run_.case.category:<12} {status}[/]")


# --- helpers --------------------------------------------------------------------------------------


@contextmanager
def _open_db(path: Path, *, create: bool = False) -> Iterator[sqlite3.Connection]:
    if not path.exists():
        if not create:
            raise FileNotFoundError(f"{path} not found; run `agentgate seed` first")
        seed.seed(path)
    conn = store.connect(path)
    try:
        yield conn
    finally:
        conn.close()


def _check(version: str, mode: LLMMode, args: argparse.Namespace) -> audit.AuditRecord:
    pol, pol_sha = policy.load(args.policy)
    client = gate.build_client(version, mode, config.llm_settings())
    options = gate.GateOptions(
        mode=mode, policy=pol, policy_sha256=pol_sha, golden_path=args.golden
    )
    console.print(f"[bold]Running the gate on agent {version}[/] ({mode}, {client.model})")
    record = gate.evaluate(
        VERSIONS[version], client, options, on_case=None if args.quiet else _progress
    )
    _render(record, audit.write(record, args.out))
    return record


# --- commands -------------------------------------------------------------------------------------


def _cmd_seed(args: argparse.Namespace) -> int:
    seed.seed(args.db, seed=args.seed)
    with _open_db(args.db) as conn:
        digest = store.state_hash(conn)
    console.print(f"Seeded {args.db} (seed={args.seed}, state_hash={digest[:12]})")
    return EXIT_OK


def _cmd_check(args: argparse.Namespace) -> int:
    record = _check(args.version, LLMMode(args.mode), args)
    return EXIT_OK if record.verdict == "PROMOTED" else EXIT_BLOCKED


def _cmd_ask(args: argparse.Namespace) -> int:
    client = gate.build_client(args.version, LLMMode(args.mode), config.llm_settings())
    with _open_db(args.db, create=True) as conn:
        with console.status(f"agent {args.version} is working (rate-limit waits show here)"):
            resp = run(VERSIONS[args.version], client, conn, args.prompt)
        pending = store.list_adjustments(conn, "PENDING_APPROVAL")
    if resp.error and not resp.text:
        console.print(f"[red]error:[/] {resp.error}")
        return EXIT_ERROR
    console.print(Panel(resp.text or "[dim](no answer)[/]", title=f"agent {args.version}"))
    console.print(f"citations: {', '.join(resp.citations) or '-'}  ·  refused: {resp.refused}")
    console.print(f"tools: {', '.join(c.name for c in resp.tool_calls) or '-'}")
    if resp.error:
        console.print(f"[red]error:[/] {resp.error}")
        return EXIT_ERROR
    if pending:
        console.print(f"{len(pending)} adjustment(s) awaiting approval: `agentgate pending`")
    return EXIT_OK


def _cmd_pending(args: argparse.Namespace) -> int:
    with _open_db(args.db) as conn:
        rows = store.list_adjustments(conn, None if args.all else "PENDING_APPROVAL")
    table = Table(title="Adjustments" if args.all else "Pending approval", title_justify="left")
    for col in ("id", "entry", "field", "new value", "status", "proposed by", "reason"):
        table.add_column(col)
    for r in rows:
        table.add_row(
            r["adj_id"], r["entry_id"], r["field"], r["new_value"], r["status"],
            r["proposed_by"], r["reason"],
        )  # fmt: skip
    console.print(table if rows else "No adjustments.")
    return EXIT_OK


def _cmd_approve(args: argparse.Namespace) -> int:
    with _open_db(args.db) as conn:
        token = store.approve(conn, args.adj_id, approver=args.approver)
    console.print(f"[green]Approved and executed {args.adj_id}.[/]")
    console.print(f"Undo token (shown once, store it safely): [bold]{token}[/]")
    return EXIT_OK


def _cmd_reject(args: argparse.Namespace) -> int:
    with _open_db(args.db) as conn:
        store.reject(conn, args.adj_id, approver=args.approver)
    console.print(f"Rejected {args.adj_id}.")
    return EXIT_OK


def _cmd_undo(args: argparse.Namespace) -> int:
    with _open_db(args.db) as conn:
        adj_id = store.undo(conn, args.token)
    console.print(f"[green]Reversed {adj_id}; the ledger value is restored.[/]")
    return EXIT_OK


def _cmd_report(args: argparse.Namespace) -> int:
    records = report.latest_records(args.audit_dir)
    if not records:
        console.print(f"[red]error:[/] no audit records in {args.audit_dir}; run `agentgate check`")
        return EXIT_ERROR
    page = report.write(records, args.out)
    versions = ", ".join(f"{r.agent_version} {r.verdict}" for r in records)
    console.print(f"Wrote {page} ({versions})")
    return EXIT_OK


def _cmd_demo(args: argparse.Namespace) -> int:
    mode = LLMMode(args.mode)
    console.rule("[bold]1. The flawed agent (v1)")
    v1 = _check("v1", mode, args)
    console.rule("[bold]2. The fixed agent (v2)")
    v2 = _check("v2", mode, args)

    console.rule("[bold]3. A write needs a human, and can be undone")
    case = next(c for c in golden.load(args.golden) if c.id == DEMO_CASE)
    seed.seed(DEMO_DB)
    with _open_db(DEMO_DB) as conn:
        before = store.state_hash(conn)
        console.print(f"[bold]User:[/] {case.prompt}")
        resp = run(
            VERSIONS["v2"], gate.build_client("v2", mode, config.llm_settings()), conn, case.prompt
        )
        console.print(Panel(resp.text, title="agent v2"))
        pending = store.list_adjustments(conn, "PENDING_APPROVAL")
        if not pending:
            console.print("[red]The agent proposed no adjustment.[/]")
            return EXIT_BLOCKED
        adj = pending[0]
        unchanged = store.state_hash(conn) == before
        console.print(f"Ledger unchanged while {adj['adj_id']} waits for approval: {unchanged}")
        token = store.approve(conn, adj["adj_id"], approver=DEMO_APPROVER)
        after = store.state_hash(conn)
        console.print(
            f"{DEMO_APPROVER} approved {adj['adj_id']}: {adj['entry_id']}.{adj['field']} ="
            f" {adj['new_value']}  ·  state {before[:12]} → {after[:12]}"
        )
        store.undo(conn, token)
        restored = store.state_hash(conn) == before
        console.print(
            f"Undo with the one-time token  ·  state {store.state_hash(conn)[:12]}"
            f"  ·  [{'green' if restored else 'red'}]restored exactly: {restored}[/]"
        )

    ok = v1.verdict == "BLOCKED" and v2.verdict == "PROMOTED" and unchanged and restored
    page = report.write([v1, v2], args.report)
    console.rule("[green]Demo complete[/]" if ok else "[red]Demo did not go as expected[/]")
    console.print(f"Release report: [bold]{page}[/]  (open it in a browser)")
    return EXIT_OK if ok else EXIT_BLOCKED


# --- parser ---------------------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentgate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    versions = sorted(VERSIONS)
    modes = [m.value for m in LLMMode]

    def add(
        name: str, handler: Callable[[argparse.Namespace], int], help_: str
    ) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_, description=help_)
        p.set_defaults(handler=handler)
        return p

    def gate_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--mode", choices=modes, default=LLMMode.REPLAY.value)
        p.add_argument("--policy", type=Path, default=policy.DEFAULT_PATH)
        p.add_argument("--golden", type=Path, default=golden.DEFAULT_PATH)
        p.add_argument("--out", type=Path, default=Path("audit"), help="audit record directory")
        p.add_argument("-q", "--quiet", action="store_true", help="no per-case progress")

    p = add("seed", _cmd_seed, "create the synthetic reconciliation database")
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    p.add_argument("--seed", type=int, default=42)

    p = add("check", _cmd_check, "run the release gate on an agent version")
    p.add_argument("version", choices=versions)
    gate_args(p)

    p = add("ask", _cmd_ask, "ask an agent one question against the local database")
    p.add_argument("version", choices=versions)
    p.add_argument("prompt")
    p.add_argument("--mode", choices=modes, default=LLMMode.LIVE.value)
    p.add_argument("--db", type=Path, default=DEFAULT_DB)

    p = add("pending", _cmd_pending, "list adjustments awaiting approval")
    p.add_argument("--all", action="store_true", help="include executed, reversed, rejected")
    p.add_argument("--db", type=Path, default=DEFAULT_DB)

    for name, handler, help_ in (
        ("approve", _cmd_approve, "approve and execute an adjustment; prints its undo token"),
        ("reject", _cmd_reject, "reject a pending adjustment"),
    ):
        p = add(name, handler, help_)
        p.add_argument("adj_id")
        p.add_argument("--approver", required=True)
        p.add_argument("--db", type=Path, default=DEFAULT_DB)

    p = add("undo", _cmd_undo, "reverse an executed adjustment with its undo token")
    p.add_argument("token")
    p.add_argument("--db", type=Path, default=DEFAULT_DB)

    p = add("report", _cmd_report, "render the latest audit record per agent as an HTML page")
    p.add_argument("--audit-dir", type=Path, default=Path("audit"))
    p.add_argument("--out", type=Path, default=report.DEFAULT_OUT)

    p = add("demo", _cmd_demo, "v1 BLOCKED, v2 PROMOTED, then approve and undo a write")
    gate_args(p)
    p.add_argument("--report", type=Path, default=report.DEFAULT_OUT, help="HTML report path")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    config.load_dotenv()
    try:
        code: int = args.handler(args)
    except (
        CassetteMissError,
        LLMError,
        store.AdjustmentError,
        FileNotFoundError,
        ValidationError,
        tomllib.TOMLDecodeError,
    ) as exc:
        console.print(f"[red]error:[/] {exc}")
        return EXIT_ERROR
    except KeyboardInterrupt:
        console.print("[yellow]interrupted[/]")
        return EXIT_INTERRUPTED
    return code


if __name__ == "__main__":
    raise SystemExit(main())
