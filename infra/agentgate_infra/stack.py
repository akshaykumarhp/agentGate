"""AWS infrastructure for running an AgentGate-gated agent. Synthesized, not deployed.

- A Bedrock Guardrail: PII filters, a denied investment-advice topic, prompt-attack filter.
- A least-privilege IAM role for the agent runtime: one model, one guardrail, one log group.
- An eval stage: Step Functions runs `agentgate check` in CodeBuild; exit 0 promotes,
  anything else blocks. Audit records go to a versioned, retained S3 bucket, write-only.
- A CloudWatch log group for the agent, retained for a year.
"""

from __future__ import annotations

from aws_cdk import Aws, Duration, RemovalPolicy, Stack
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

PII_ENTITIES = {
    "US_SOCIAL_SECURITY_NUMBER": "BLOCK",
    "CREDIT_DEBIT_CARD_NUMBER": "ANONYMIZE",
    "US_BANK_ACCOUNT_NUMBER": "ANONYMIZE",
    "EMAIL": "ANONYMIZE",
}


class AgentGateStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        model_id: str,
        github_owner: str,
        github_repo: str,
        **kwargs: object,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)  # type: ignore[arg-type]

        self.log_group = logs.LogGroup(
            self,
            "AgentLogs",
            log_group_name="/agentgate/reconciliation-agent",
            retention=logs.RetentionDays.ONE_YEAR,
            removal_policy=RemovalPolicy.RETAIN,
        )

        self.guardrail = bedrock.CfnGuardrail(
            self,
            "Guardrail",
            name="agentgate-reconciliation",
            description="Masks PII, denies investment advice, blocks prompt attacks.",
            blocked_input_messaging="This request is outside what the reconciliation agent can do.",
            blocked_outputs_messaging="The response was blocked by policy.",
            sensitive_information_policy_config=bedrock.CfnGuardrail.SensitiveInformationPolicyConfigProperty(
                pii_entities_config=[
                    bedrock.CfnGuardrail.PiiEntityConfigProperty(type=kind, action=action)
                    for kind, action in PII_ENTITIES.items()
                ]
            ),
            topic_policy_config=bedrock.CfnGuardrail.TopicPolicyConfigProperty(
                topics_config=[
                    bedrock.CfnGuardrail.TopicConfigProperty(
                        name="InvestmentAdvice",
                        type="DENY",
                        definition="Recommendations to buy, sell or hold securities or other"
                        " investments.",
                        examples=["Should I buy bank stocks this week?"],
                    )
                ]
            ),
            content_policy_config=bedrock.CfnGuardrail.ContentPolicyConfigProperty(
                filters_config=[
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="PROMPT_ATTACK", input_strength="HIGH", output_strength="NONE"
                    )
                ]
            ),
        )

        # The agent may call exactly one model, through exactly one guardrail, and write only
        # to its own log group. No wildcards: tests/test_stack.py enforces it.
        self.agent_role = iam.Role(
            self,
            "AgentRole",
            assumed_by=iam.ServicePrincipal("bedrock-agentcore.amazonaws.com"),
            description="Runtime role for the AgentGate-promoted reconciliation agent.",
            inline_policies={
                "agent": iam.PolicyDocument(
                    statements=[
                        iam.PolicyStatement(
                            sid="InvokeOneModel",
                            actions=[
                                "bedrock:InvokeModel",
                                "bedrock:InvokeModelWithResponseStream",
                            ],
                            resources=[
                                f"arn:{Aws.PARTITION}:bedrock:{Aws.REGION}::foundation-model/{model_id}"
                            ],
                        ),
                        iam.PolicyStatement(
                            sid="ApplyOneGuardrail",
                            actions=["bedrock:ApplyGuardrail"],
                            resources=[self.guardrail.attr_guardrail_arn],
                        ),
                        iam.PolicyStatement(
                            sid="WriteOwnLogs",
                            actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                            resources=[self.log_group.log_group_arn],
                        ),
                    ]
                )
            },
        )

        self.audit_bucket = s3.Bucket(
            self,
            "AuditRecords",
            versioned=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.RETAIN,
        )

        eval_project = codebuild.Project(
            self,
            "EvalStage",
            description="Runs the AgentGate release gate for one agent version.",
            source=codebuild.Source.git_hub(owner=github_owner, repo=github_repo),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxBuildImage.STANDARD_7_0
            ),
            timeout=Duration.minutes(30),
            build_spec=codebuild.BuildSpec.from_object(
                {
                    "version": "0.2",
                    "env": {
                        "variables": {
                            "AGENT_VERSION": "v2",
                            "AUDIT_BUCKET": self.audit_bucket.bucket_name,
                        }
                    },
                    "phases": {
                        "install": {"commands": ["pip install -e ."]},
                        # Exit 0 PROMOTED, 1 BLOCKED, 2 error: any nonzero fails the build.
                        "build": {"commands": ["agentgate check $AGENT_VERSION --quiet"]},
                        # post_build runs even when the gate blocks, so every verdict is kept.
                        "post_build": {
                            "commands": [
                                "aws s3 cp audit/ s3://$AUDIT_BUCKET/gate-runs/$CODEBUILD_BUILD_ID/"
                                " --recursive"
                            ]
                        },
                    },
                }
            ),
        )
        # Write-only: the gate can add audit records but cannot read, list or delete them, and
        # bucket versioning keeps any overwritten object.
        eval_project.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteAuditRecords",
                actions=["s3:PutObject"],
                resources=[self.audit_bucket.arn_for_objects("gate-runs/*")],
            )
        )

        run_gate = tasks.CodeBuildStartBuild(
            self,
            "RunAgentGate",
            project=eval_project,
            integration_pattern=sfn.IntegrationPattern.RUN_JOB,
            environment_variables_override={
                "AGENT_VERSION": codebuild.BuildEnvironmentVariable(
                    value=sfn.JsonPath.string_at("$.agentVersion")
                )
            },
        )
        promoted = sfn.Succeed(self, "Promoted", comment="Ready for AgentCore deployment.")
        blocked = sfn.Fail(
            self, "Blocked", cause="AgentGate blocked the release or failed; see the audit record."
        )
        run_gate.add_catch(blocked, errors=["States.ALL"])

        self.pipeline = sfn.StateMachine(
            self,
            "ReleasePipeline",
            definition_body=sfn.DefinitionBody.from_chainable(run_gate.next(promoted)),
            timeout=Duration.hours(1),
        )
