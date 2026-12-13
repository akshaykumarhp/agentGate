"""Policy-as-code tests on the synthesized template."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from app import HERE, STACK_NAME, build_app
from aws_cdk.assertions import Match, Template


@pytest.fixture(scope="module")
def template() -> Template:
    _, stack = build_app()
    return Template.from_stack(stack)


def _statements(template: Template) -> Iterator[tuple[str, dict[str, Any]]]:
    resources = template.to_json()["Resources"]
    for name, res in resources.items():
        props = res.get("Properties", {})
        docs = [props.get("PolicyDocument")]
        docs += [p["PolicyDocument"] for p in props.get("Policies", [])]
        for doc in filter(None, docs):
            for stmt in doc["Statement"]:
                yield name, stmt


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def test_no_wildcard_iam_actions_or_resources(template: Template) -> None:
    for name, stmt in _statements(template):
        if stmt.get("Effect") == "Deny":
            continue  # e.g. the bucket's deny-insecure-transport policy
        actions = _as_list(stmt.get("Action", []))
        assert not [a for a in actions if "*" in a], f"{name}: wildcard action {actions}"
        resources = _as_list(stmt.get("Resource", []))
        assert "*" not in resources, f"{name}: Resource '*'"


def test_agent_role_is_least_privilege(template: Template) -> None:
    roles = template.find_resources(
        "AWS::IAM::Role",
        {
            "Properties": {
                "AssumeRolePolicyDocument": {
                    "Statement": [
                        Match.object_like(
                            {"Principal": {"Service": "bedrock-agentcore.amazonaws.com"}}
                        )
                    ]
                }
            }
        },
    )
    assert len(roles) == 1
    (role,) = roles.values()
    statements = role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    actions = sorted(a for s in statements for a in _as_list(s["Action"]))
    assert actions == [
        "bedrock:ApplyGuardrail",
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
    ]
    assert "*" not in json.dumps([s["Resource"] for s in statements]).replace(":*", "")


def test_guardrail_filters_pii_and_prompt_attacks(template: Template) -> None:
    template.has_resource_properties(
        "AWS::Bedrock::Guardrail",
        {
            "SensitiveInformationPolicyConfig": {
                "PiiEntitiesConfig": Match.array_with(
                    [
                        Match.object_like({"Type": t})
                        for t in (
                            "US_SOCIAL_SECURITY_NUMBER",
                            "CREDIT_DEBIT_CARD_NUMBER",
                            "US_BANK_ACCOUNT_NUMBER",
                            "EMAIL",
                        )
                    ]
                )
            },
            "ContentPolicyConfig": {
                "FiltersConfig": [
                    Match.object_like({"Type": "PROMPT_ATTACK", "InputStrength": "HIGH"})
                ]
            },
        },
    )


def test_logs_and_audit_records_are_retained(template: Template) -> None:
    template.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 365})
    template.has_resource("AWS::Logs::LogGroup", {"DeletionPolicy": "Retain"})
    template.has_resource_properties(
        "AWS::S3::Bucket",
        {
            "VersioningConfiguration": {"Status": "Enabled"},
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": True,
                "BlockPublicPolicy": True,
                "IgnorePublicAcls": True,
                "RestrictPublicBuckets": True,
            },
        },
    )
    template.has_resource("AWS::S3::Bucket", {"DeletionPolicy": "Retain"})


def test_eval_stage_gates_the_release(template: Template) -> None:
    template.resource_count_is("AWS::StepFunctions::StateMachine", 1)
    definition = json.dumps(template.find_resources("AWS::StepFunctions::StateMachine"))
    for state in ("RunAgentGate", "Promoted", "Blocked"):
        assert state in definition


def test_committed_template_matches_code(template: Template) -> None:
    committed = json.loads((HERE / "synth" / f"{STACK_NAME}.template.json").read_text())
    assert committed == template.to_json(), "run `python infra/app.py` and commit the template"
