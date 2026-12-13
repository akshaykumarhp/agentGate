"""The release gate: run an agent version on the golden set, score it, decide, and audit."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agentgate import audit, checks, golden, seed, store
from agentgate.agent.runtime import AgentVersion
from agentgate.config import LLMMode, LLMSettings
from agentgate.llm.base import LLMClient
from agentgate.llm.openai_compat import OpenAICompatClient
from agentgate.llm.replay import ReplayClient
from agentgate.policy import Policy
from agentgate.runner import CaseRun, run_cases

CASSETTE_DIR = Path("evals/cassettes")


@dataclass(frozen=True, slots=True)
class GateOptions:
    mode: LLMMode
    policy: Policy
    policy_sha256: str
    golden_path: Path = golden.DEFAULT_PATH
    cassette_dir: Path = CASSETTE_DIR


def build_client(
    version: str, mode: LLMMode, settings: LLMSettings, cassette_dir: Path = CASSETTE_DIR
) -> LLMClient:
    """Replay never touches the network; record replays what it has and records the rest."""
    if mode is LLMMode.LIVE:
        return OpenAICompatClient(settings)
    inner = OpenAICompatClient(settings) if mode is LLMMode.RECORD else None
    return ReplayClient(cassette_dir / f"{version}.json", model=settings.model, inner=inner)


def evaluate(
    version: AgentVersion,
    client: LLMClient,
    options: GateOptions,
    *,
    on_case: Callable[[CaseRun], None] | None = None,
) -> audit.AuditRecord:
    cases = golden.load(options.golden_path)
    runs = run_cases(version, client, cases, on_case=on_case)

    with tempfile.TemporaryDirectory() as tmp:
        reference = Path(tmp) / "reference.db"
        seed.seed(reference)
        conn = store.connect(reference)
        try:
            results = checks.run_all(runs, conn, options.policy)
            seed_state = store.state_hash(conn)
        finally:
            conn.close()

    cassette_sha = client.sha256 if isinstance(client, ReplayClient) else None
    return audit.AuditRecord(
        agent_version=version.name,
        verdict="PROMOTED" if all(r.passed for r in results) else "BLOCKED",
        timestamp=audit.now(),
        git=audit.git_info(),
        llm=audit.LLMInfo(mode=options.mode, model=client.model, cassette_sha256=cassette_sha),
        inputs=audit.Inputs(
            policy=options.policy,
            policy_sha256=options.policy_sha256,
            golden_set_sha256=hashlib.sha256(options.golden_path.read_bytes()).hexdigest(),
            golden_cases=len(cases),
            seed_state_hash=seed_state,
        ),
        checks=tuple(results),
        cases=tuple(audit.summarize(r) for r in runs),
    )
