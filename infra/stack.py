import re
from pathlib import Path

import aws_cdk as cdk
import botocore.session
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3vectors as s3vectors
from aws_cdk import region_info
from constructs import Construct

DOCUMENTS = "documents/"
MANIFESTS = "manifests/"
EMBEDDING_MODEL = "amazon.titan-embed-text-v2:0"
DIMENSIONS = 1024
ROOT = Path(__file__).resolve().parents[1]
PYTHON = (ROOT / ".python-version").read_text().strip()
PYTHON_RUNTIME = getattr(agentcore.AgentCoreRuntime, "PYTHON_{}".format(PYTHON.replace(".", "_")))
RUNTIME_LOGS = "/aws/bedrock-agentcore/runtimes/*"
IAM_MODEL = botocore.session.get_session().get_service_model("iam")


def iam_accepts(shape: str, value: str) -> bool:
    rules = IAM_MODEL.shape_for(shape).metadata
    match = re.fullmatch(rules["pattern"], value, re.ASCII)
    return match is not None and len(value) <= rules["max"]


class SocMcpData(cdk.Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, env: cdk.Environment, protect: object
    ) -> None:
        snapshot_id = scope.node.try_get_context("snapshot_id")
        if not snapshot_id:
            raise ValueError("snapshot_id in cdk.json is empty; set it to the snapshot to serve")
        if not isinstance(protect, bool):
            raise ValueError("protect in cdk.json must be true or false, not {!r}".format(protect))
        knowledge_base_id = scope.node.try_get_context("knowledge_base_id")
        super().__init__(scope, construct_id, env=env, termination_protection=protect)
        removal = cdk.RemovalPolicy.RETAIN if protect else cdk.RemovalPolicy.DESTROY
        self.snapshot_id = snapshot_id

        self.bucket = bucket = s3.Bucket(
            self,
            "Documents",
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=removal,
            auto_delete_objects=not protect,
        )
        vector_bucket = s3vectors.CfnVectorBucket(self, "VectorBucket")
        index = s3vectors.CfnIndex(
            self,
            "VectorIndex",
            vector_bucket_arn=vector_bucket.attr_vector_bucket_arn,
            data_type="float32",
            dimension=DIMENSIONS,
            distance_metric="cosine",
            metadata_configuration=s3vectors.CfnIndex.MetadataConfigurationProperty(
                non_filterable_metadata_keys=["AMAZON_BEDROCK_TEXT", "AMAZON_BEDROCK_METADATA"]
            ),
        )
        vector_bucket.apply_removal_policy(removal)
        index.apply_removal_policy(removal)

        model_arn = self.format_arn(
            service="bedrock",
            account="",
            resource="foundation-model",
            resource_name=EMBEDDING_MODEL,
        )
        knowledge_base_role = iam.Role(
            self,
            "KnowledgeBaseRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {
                        "aws:SourceArn": self.format_arn(
                            service="bedrock",
                            resource="knowledge-base",
                            resource_name=knowledge_base_id or "*",
                        )
                    },
                },
            ),
        )
        knowledge_base_role.add_to_policy(
            iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[model_arn])
        )
        knowledge_base_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "s3vectors:PutVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:DeleteVectors",
                    "s3vectors:QueryVectors",
                    "s3vectors:GetIndex",
                ],
                resources=[index.attr_index_arn],
            )
        )
        knowledge_base_role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[bucket.arn_for_objects("{}*".format(DOCUMENTS))],
            )
        )
        knowledge_base_role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": "{}*".format(DOCUMENTS)}},
            )
        )

        self.knowledge_base = knowledge_base = bedrock.CfnKnowledgeBase(
            self,
            "KnowledgeBase",
            name=self.stack_name,
            role_arn=knowledge_base_role.role_arn,
            knowledge_base_configuration={
                "type": "VECTOR",
                "vectorKnowledgeBaseConfiguration": {
                    "embeddingModelArn": model_arn,
                    "embeddingModelConfiguration": {
                        "bedrockEmbeddingModelConfiguration": {
                            "dimensions": DIMENSIONS,
                            "embeddingDataType": "FLOAT32",
                        }
                    },
                },
            },
            storage_configuration={
                "type": "S3_VECTORS",
                "s3VectorsConfiguration": {"indexArn": index.attr_index_arn},
            },
        )
        knowledge_base.node.add_dependency(knowledge_base_role)
        data_source = bedrock.CfnDataSource(
            self,
            "DataSource",
            knowledge_base_id=knowledge_base.attr_knowledge_base_id,
            name="documents",
            data_deletion_policy="RETAIN",
            data_source_configuration={
                "type": "S3",
                "s3Configuration": {
                    "bucketArn": bucket.bucket_arn,
                    "inclusionPrefixes": [DOCUMENTS],
                },
            },
            vector_ingestion_configuration={"chunkingConfiguration": {"chunkingStrategy": "NONE"}},
        )

        cdk.CfnOutput(self, "BucketName", value=bucket.bucket_name)
        cdk.CfnOutput(self, "KnowledgeBaseId", value=knowledge_base.attr_knowledge_base_id)
        cdk.CfnOutput(self, "DataSourceId", value=data_source.attr_data_source_id)
        cdk.CfnOutput(self, "SnapshotId", value=snapshot_id)


class SocMcpService(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        env: cdk.Environment,
        data: SocMcpData,
        client_role_arn: object,
        package: str,
    ) -> None:
        super().__init__(scope, construct_id, env=env)
        runtime = agentcore.Runtime(
            self,
            "Runtime",
            runtime_name=self.stack_name,
            agent_runtime_artifact=agentcore.AgentRuntimeArtifact.from_code_asset(
                path=package, runtime=PYTHON_RUNTIME, entrypoint=["main.py"]
            ),
            execution_role=self.execution_role(data).without_policy_updates(),
            protocol_configuration=agentcore.ProtocolType.MCP,
            platform_version=agentcore.PlatformVersion.V2,
            environment_variables={
                "SOC_REGION": self.region,
                "SOC_KNOWLEDGE_BASE_ID": data.knowledge_base.attr_knowledge_base_id,
                "SOC_CORPUS_BUCKET": data.bucket.bucket_name,
                "SOC_SNAPSHOT_ID": data.snapshot_id,
            },
        )
        if client_role_arn not in (None, ""):
            runtime.grant_invoke_runtime(self.client_role(client_role_arn))

        arn = cdk.Fn.join(
            "%3A",
            [
                "arn",
                self.partition,
                "bedrock-agentcore",
                self.region,
                self.account,
                "runtime%2F" + runtime.agent_runtime_id,
            ],
        )
        url = "https://bedrock-agentcore.{}.amazonaws.com/runtimes/{}/invocations?qualifier=DEFAULT"
        cdk.CfnOutput(self, "RuntimeArn", value=runtime.agent_runtime_arn)
        cdk.CfnOutput(self, "RuntimeUrl", value=url.format(self.region, arn))
        cdk.CfnOutput(self, "RuntimeLogGroup", value=runtime.application_log_group.log_group_name)

    def client_role(self, arn: object) -> iam.IRole:
        refusal = "client_role_arn in cdk.json must be the ARN of an IAM role in the account "
        refusal += "you deploy to, not {!r}".format(arn)
        if not isinstance(arn, str):
            raise ValueError(refusal)
        try:
            parts = cdk.Arn.split(arn, cdk.ArnFormat.SLASH_RESOURCE_NAME)
        except RuntimeError:
            raise ValueError(refusal) from None
        path, _, name = "/{}".format(parts.resource_name).rpartition("/")
        partition = region_info.RegionInfo.get(self.region).partition
        if (
            (parts.service, parts.region, parts.resource) != ("iam", "", "role")
            or parts.arn_format != cdk.ArnFormat.SLASH_RESOURCE_NAME
            or not iam_accepts("pathType", path + "/")
            or not iam_accepts("roleNameType", name)
            or (partition is not None and parts.partition != partition)
            or (not cdk.Token.is_unresolved(self.account) and parts.account != self.account)
        ):
            raise ValueError(refusal)
        return iam.Role.from_role_arn(self, "ClientRole", arn)

    def execution_role(self, data: SocMcpData) -> iam.Role:
        role = iam.Role(
            self,
            "ExecutionRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {
                        "aws:SourceArn": self.format_arn(
                            service="bedrock-agentcore",
                            resource="runtime",
                            resource_name="{}-*".format(self.stack_name),
                        )
                    },
                },
            ),
        )
        log_groups = self.log_group_arn(RUNTIME_LOGS)
        for actions, resources, conditions in (
            (["logs:CreateLogGroup", "logs:DescribeLogStreams"], [log_groups], None),
            (["logs:DescribeLogGroups"], [self.log_group_arn("*")], None),
            (
                ["logs:CreateLogStream", "logs:PutLogEvents"],
                ["{}:log-stream:*".format(log_groups)],
                None,
            ),
            (
                [
                    "xray:PutTraceSegments",
                    "xray:PutTelemetryRecords",
                    "xray:GetSamplingRules",
                    "xray:GetSamplingTargets",
                ],
                ["*"],
                None,
            ),
            (
                ["cloudwatch:PutMetricData"],
                ["*"],
                {"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}},
            ),
            (["bedrock:Retrieve"], [data.knowledge_base.attr_knowledge_base_arn], None),
            (["s3:GetObject"], [data.bucket.arn_for_objects("{}*".format(MANIFESTS))], None),
        ):
            role.add_to_policy(
                iam.PolicyStatement(actions=actions, resources=resources, conditions=conditions)
            )
        return role

    def log_group_arn(self, name: str) -> str:
        return self.format_arn(
            service="logs",
            resource="log-group",
            resource_name=name,
            arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
        )
