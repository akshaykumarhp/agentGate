"""Synthesize the AgentGate stack and write its CloudFormation template to infra/synth/.

Run `python infra/app.py` (no AWS account or CDK CLI needed). CI re-runs it and fails if the
committed template differs, so the reviewed template is always the one the code produces.
`cdk synth` (via cdk.json) works too if the CDK CLI is installed.
"""

from __future__ import annotations

import json
from pathlib import Path

import aws_cdk as cdk
from agentgate_infra.stack import AgentGateStack

HERE = Path(__file__).resolve().parent
STACK_NAME = "AgentGateStack"


def build_app() -> tuple[cdk.App, AgentGateStack]:
    app = cdk.App(
        outdir=str(HERE / "cdk.out"),
        analytics_reporting=False,
        context={"aws:cdk:enable-path-metadata": False},
    )
    stack = AgentGateStack(
        app,
        STACK_NAME,
        model_id=app.node.try_get_context("agentModelId") or "amazon.nova-pro-v1:0",
        github_owner=app.node.try_get_context("githubOwner") or "akshaykumarhp",
        github_repo=app.node.try_get_context("githubRepo") or "agentGate",
    )
    return app, stack


def main() -> None:
    app, _ = build_app()
    template = app.synth().get_stack_by_name(STACK_NAME).template
    out = HERE / "synth" / f"{STACK_NAME}.template.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(template, indent=1, sort_keys=True) + "\n")
    print(f"wrote {out.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
