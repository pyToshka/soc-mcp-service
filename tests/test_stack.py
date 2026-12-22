import fnmatch
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template
from conftest import ACCOUNT, REGION, ROOT, copy_project

from soc_mcp import server

CLIENT_ROLE_ARN = "arn:aws:iam::111122223333:role/soc-client"
CONTEXT = json.loads((ROOT / "cdk.json").read_text())["context"]
INVOKE = "bedrock-agentcore:InvokeAgentRuntime"
DATA_TYPES = {
    "AWS::S3::Bucket",
    "AWS::S3Vectors::VectorBucket",
    "AWS::S3Vectors::Index",
    "AWS::Bedrock::KnowledgeBase",
    "AWS::Bedrock::DataSource",
}


def package(folder):
    path = folder / "package"
    path.mkdir(parents=True)
    (path / "main.py").write_text("")
    return str(path)


def synth(folder, protect=False, client_role_arn=None, account=ACCOUNT, region=REGION, **context):
    from infra import stack

    app = cdk.App(context={**CONTEXT, "snapshot_id": "2026-12-19", **context})
    env = cdk.Environment(account=account, region=region)
    data = stack.SocMcpData(app, "SocMcpData", env=env, protect=protect)
    service = stack.SocMcpService(
        app,
        "SocMcpService",
        env=env,
        data=data,
        client_role_arn=client_role_arn,
        package=package(folder),
    )
    return SimpleNamespace(
        data=data,
        service=service,
        data_template=Template.from_stack(data),
        template=Template.from_stack(service),
        assembly=app.synth(),
    )


@pytest.fixture(scope="module")
def default(tmp_path_factory):
    return synth(tmp_path_factory.mktemp("default"))


@pytest.fixture(scope="module")
def protected(tmp_path_factory):
    return synth(
        tmp_path_factory.mktemp("protected"),
        protect=True,
        client_role_arn=CLIENT_ROLE_ARN,
        knowledge_base_id="KB12345678",
    )


def resolve(value, soc):
    if isinstance(value, list):
        return [resolve(item, soc) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"Fn::ImportValue"}:
        (output,) = [
            output
            for output in soc.data_template.to_json()["Outputs"].values()
            if output.get("Export", {}).get("Name") == value["Fn::ImportValue"]
        ]
        return output["Value"]
    return {key: resolve(item, soc) for key, item in value.items()}


def logical_id(template, resource_type):
    (found,) = template.find_resources(resource_type)
    return found


def statements(template, role_logical_id=None):
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = policy["Properties"].get("Roles", [])
        if role_logical_id and {"Ref": role_logical_id} not in roles:
            continue
        yield from policy["Properties"]["PolicyDocument"]["Statement"]


def as_list(value):
    return value if isinstance(value, list) else [value]


def actions(statement):
    return as_list(statement["Action"])


def grants(found, soc):
    return Counter(
        (
            action,
            json.dumps(resolve(resource, soc), sort_keys=True),
            json.dumps(statement.get("Condition"), sort_keys=True),
        )
        for statement in found
        for action in actions(statement)
        for resource in as_list(statement["Resource"])
    )


def created_after_its_policies(template, resource, role):
    policies = {
        name
        for name, policy in template.find_resources("AWS::IAM::Policy").items()
        if {"Ref": role} in policy["Properties"]["Roles"]
    }
    return bool(policies) and policies <= set(resource["DependsOn"])


def runtime_of(soc):
    (runtime,) = soc.template.find_resources("AWS::BedrockAgentCore::Runtime").values()
    return runtime


def package_asset(soc):
    assets = json.loads(Path(soc.assembly.directory, "SocMcpService.assets.json").read_text())
    assert not assets.get("dockerImages")
    (found,) = [f for f in assets["files"].values() if f["source"]["packaging"] == "zip"]
    (destination,) = found["destinations"].values()
    return destination


def test_runtime_properties(default):
    properties = runtime_of(default)["Properties"]
    destination = package_asset(default)
    knowledge_base = logical_id(default.data_template, "AWS::Bedrock::KnowledgeBase")
    bucket = logical_id(default.data_template, "AWS::S3::Bucket")

    assert properties["AgentRuntimeName"] == "SocMcpService"
    assert properties["ProtocolConfiguration"] == "MCP"
    assert properties["PlatformVersion"] == "V2"
    assert "AuthorizerConfiguration" not in properties
    assert properties["AgentRuntimeArtifact"] == {
        "CodeConfiguration": {
            "Code": {
                "S3": {"Bucket": destination["bucketName"], "Prefix": destination["objectKey"]}
            },
            "EntryPoint": ["main.py"],
            "Runtime": "PYTHON_3_13",
        }
    }
    assert "CpuConfigurations" not in json.dumps(properties)
    assert resolve(properties["EnvironmentVariables"], default) == {
        "SOC_REGION": REGION,
        "SOC_KNOWLEDGE_BASE_ID": {"Fn::GetAtt": [knowledge_base, "KnowledgeBaseId"]},
        "SOC_CORPUS_BUCKET": {"Ref": bucket},
        "SOC_SNAPSHOT_ID": "2026-12-19",
    }


def test_runtime_role(default, protected):
    for soc in (default, protected):
        runtime = runtime_of(soc)
        role = runtime["Properties"]["RoleArn"]["Fn::GetAtt"][0]
        knowledge_base = logical_id(soc.data_template, "AWS::Bedrock::KnowledgeBase")
        bucket = logical_id(soc.data_template, "AWS::S3::Bucket")
        logs = "arn:aws:logs:{}:{}:log-group:".format(REGION, ACCOUNT)
        groups = "{}/aws/bedrock-agentcore/runtimes/*".format(logs)
        namespace = {"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}}
        expected = [
            ("logs:CreateLogGroup", groups, None),
            ("logs:DescribeLogStreams", groups, None),
            ("logs:DescribeLogGroups", "{}*".format(logs), None),
            ("logs:CreateLogStream", "{}:log-stream:*".format(groups), None),
            ("logs:PutLogEvents", "{}:log-stream:*".format(groups), None),
            ("xray:PutTraceSegments", "*", None),
            ("xray:PutTelemetryRecords", "*", None),
            ("xray:GetSamplingRules", "*", None),
            ("xray:GetSamplingTargets", "*", None),
            ("cloudwatch:PutMetricData", "*", namespace),
            ("bedrock:Retrieve", {"Fn::GetAtt": [knowledge_base, "KnowledgeBaseArn"]}, None),
            (
                "s3:GetObject",
                {"Fn::Join": ["", [{"Fn::GetAtt": [bucket, "Arn"]}, "/manifests/*"]]},
                None,
            ),
        ]
        properties = soc.template.find_resources("AWS::IAM::Role")[role]["Properties"]

        found = list(statements(soc.template, role))

        assert {s["Effect"] for s in found} == {"Allow"}
        assert grants(found, soc) == Counter(
            (action, json.dumps(resource, sort_keys=True), json.dumps(condition, sort_keys=True))
            for action, resource, condition in expected
        )
        assert not {"ManagedPolicyArns", "Policies"} & set(properties)
        assert not soc.template.find_resources("AWS::IAM::ManagedPolicy")
        assert properties["AssumeRolePolicyDocument"]["Statement"] == [
            {
                "Action": "sts:AssumeRole",
                "Effect": "Allow",
                "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": ACCOUNT},
                    "ArnLike": {
                        "aws:SourceArn": "arn:aws:bedrock-agentcore:{}:{}:runtime/{}".format(
                            REGION, ACCOUNT, "SocMcpService-*"
                        )
                    },
                },
            }
        ]
        assert created_after_its_policies(soc.template, runtime, role)


def run_app(tmp_path, context, **environment):
    project = copy_project(tmp_path / "project")
    package(project / "build")
    out = tmp_path / "out"
    inherited = {name: value for name, value in os.environ.items() if not name.startswith("CDK_")}
    result = subprocess.run(
        [sys.executable, "infra/app.py"],
        cwd=project,
        env={
            **inherited,
            **environment,
            "CDK_OUTDIR": str(out),
            "CDK_CONTEXT_JSON": json.dumps(context),
        },
        capture_output=True,
        text=True,
    )
    return result, out


def test_app_settings(tmp_path):
    context = {**CONTEXT, "snapshot_id": "s1", "protect": True, "client_role_arn": CLIENT_ROLE_ARN}

    result, out = run_app(
        tmp_path, context, CDK_DEFAULT_ACCOUNT=ACCOUNT, CDK_DEFAULT_REGION="eu-west-1"
    )

    assert result.returncode == 0, result.stderr
    artifacts = json.loads((out / "manifest.json").read_text())["artifacts"]
    environment = "aws://{}/eu-west-1".format(ACCOUNT)
    for name in ("SocMcpData", "SocMcpService"):
        assert artifacts[name]["environment"] == environment
    assert artifacts["SocMcpData"]["properties"]["terminationProtection"] is True
    assert INVOKE in (out / "SocMcpService.template.json").read_text()


@pytest.mark.parametrize(
    ("key", "value"),
    [("snapshot_id", None), ("snapshot_id", ""), ("protect", None), ("protect", "false")],
    ids=["snapshot-absent", "snapshot-empty", "protect-absent", "protect-string"],
)
def test_bad_settings_refused(tmp_path, key, value):
    context = {**CONTEXT, key: value}
    if value is None:
        del context[key]

    result, _ = run_app(tmp_path, context)

    assert result.returncode != 0
    assert re.search(r"^ValueError: .*\b{}\b".format(key), result.stderr, re.MULTILINE)


@pytest.mark.parametrize(
    "arn",
    [
        "soc-client",
        "arn:aws:iam::111122223333:user/bob",
        "arn:aws:sts::111122223333:assumed-role/soc-client/session",
        "arn:aws:sts::111122223333:role/soc-client",
        "arn:aws:iam::444455556666:role/soc-client",
        "arn:aws:iam::111122223333:role",
        "arn:aws:iam::111122223333:role/",
        "arn:aws:iam:us-east-1:111122223333:role/soc-client",
        "arn:aws:iam::111122223333:role:soc-client",
        "arn:aws:iam::111122223333:role//soc-client",
        "arn:aws:iam::111122223333:role/soc client",
        "arn:aws:iam::111122223333:role/" + "n" * 65,
        "arn:aws:iam::111122223333:role/\u0440\u043e\u043b\u044c",
        "arn:aws-cn:iam::111122223333:role/soc-client",
        True,
        False,
    ],
)
def test_client_role_refused(tmp_path, arn):
    with pytest.raises(ValueError, match="client_role_arn"):
        synth(tmp_path, client_role_arn=arn)


def invoke_roles(soc):
    return [
        policy["Properties"]["Roles"]
        for template in (soc.data_template, soc.template)
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        if INVOKE in actions(statement)
    ]


def test_invoke_grant(default, protected, tmp_path):
    unknown = synth(tmp_path, client_role_arn=CLIENT_ROLE_ARN, account=None, region=None)
    empty = synth(tmp_path / "empty", client_role_arn="")

    assert invoke_roles(default) == invoke_roles(empty) == []
    assert invoke_roles(protected) == invoke_roles(unknown) == [["soc-client"]]


def test_role_path_granted(tmp_path):
    soc = synth(tmp_path, client_role_arn="arn:aws:iam::111122223333:role/ops/soc-client")

    assert invoke_roles(soc) == [["soc-client"]]


def test_longest_role_name_granted(tmp_path):
    name = "n" * 64
    soc = synth(tmp_path, client_role_arn="arn:aws:iam::111122223333:role/" + name)

    assert invoke_roles(soc) == [[name]]


def test_partition_from_region(tmp_path):
    gov = "arn:aws-us-gov:iam::111122223333:role/soc-client"
    soc = synth(tmp_path, client_role_arn=gov, region="us-gov-west-1")

    assert invoke_roles(soc) == [["soc-client"]]
    with pytest.raises(ValueError, match="client_role_arn"):
        synth(tmp_path / "aws", client_role_arn=CLIENT_ROLE_ARN, region="us-gov-west-1")


def test_knowledge_base_role(default, protected):
    for soc, knowledge_base_id in ((default, "*"), (protected, "KB12345678")):
        template = soc.data_template
        (knowledge_base,) = template.find_resources("AWS::Bedrock::KnowledgeBase").values()
        role = knowledge_base["Properties"]["RoleArn"]["Fn::GetAtt"][0]
        bucket_arn = {"Fn::GetAtt": [logical_id(template, "AWS::S3::Bucket"), "Arn"]}
        index = logical_id(template, "AWS::S3Vectors::Index")
        model = knowledge_base["Properties"]["KnowledgeBaseConfiguration"][
            "VectorKnowledgeBaseConfiguration"
        ]["EmbeddingModelArn"]
        properties = template.find_resources("AWS::IAM::Role")[role]["Properties"]

        granted = sorted(
            (
                json.dumps(sorted(actions(s))),
                json.dumps(s["Resource"]),
                json.dumps(s.get("Condition")),
            )
            for s in statements(template, role)
        )

        (trust,) = properties["AssumeRolePolicyDocument"]["Statement"]
        assert trust["Principal"] == {"Service": "bedrock.amazonaws.com"}
        assert trust["Condition"] == {
            "StringEquals": {"aws:SourceAccount": ACCOUNT},
            "ArnLike": {
                "aws:SourceArn": "arn:aws:bedrock:{}:{}:knowledge-base/{}".format(
                    REGION, ACCOUNT, knowledge_base_id
                )
            },
        }
        assert granted == sorted(
            (json.dumps(sorted(a)), json.dumps(r), json.dumps(c))
            for a, r, c in (
                (["bedrock:InvokeModel"], model, None),
                (
                    [
                        "s3vectors:PutVectors",
                        "s3vectors:GetVectors",
                        "s3vectors:DeleteVectors",
                        "s3vectors:QueryVectors",
                        "s3vectors:GetIndex",
                    ],
                    {"Fn::GetAtt": [index, "IndexArn"]},
                    None,
                ),
                (["s3:GetObject"], {"Fn::Join": ["", [bucket_arn, "/documents/*"]]}, None),
                (["s3:ListBucket"], bucket_arn, {"StringLike": {"s3:prefix": "documents/*"}}),
            )
        )
        assert not {"ManagedPolicyArns", "Policies"} & set(properties)
        assert created_after_its_policies(template, knowledge_base, role)


def test_document_bucket(default, protected):
    for soc in (default, protected):
        template = soc.data_template
        bucket_arn = {"Fn::GetAtt": [logical_id(template, "AWS::S3::Bucket"), "Arn"]}
        (properties,) = [
            b["Properties"] for b in template.find_resources("AWS::S3::Bucket").values()
        ]
        (rule,) = properties["BucketEncryption"]["ServerSideEncryptionConfiguration"]
        (bucket_policy,) = template.find_resources("AWS::S3::BucketPolicy").values()

        assert properties["PublicAccessBlockConfiguration"] == {
            "BlockPublicAcls": True,
            "BlockPublicPolicy": True,
            "IgnorePublicAcls": True,
            "RestrictPublicBuckets": True,
        }
        assert rule["ServerSideEncryptionByDefault"] == {"SSEAlgorithm": "AES256"}
        assert {
            "Action": "s3:*",
            "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            "Effect": "Deny",
            "Principal": {"AWS": "*"},
            "Resource": [bucket_arn, {"Fn::Join": ["", [bucket_arn, "/*"]]}],
        } in bucket_policy["Properties"]["PolicyDocument"]["Statement"]


def test_data_source(default):
    (data_source,) = default.data_template.find_resources("AWS::Bedrock::DataSource").values()
    properties = data_source["Properties"]

    assert properties["DataSourceConfiguration"]["S3Configuration"]["InclusionPrefixes"] == [
        "documents/"
    ]
    assert properties["VectorIngestionConfiguration"]["ChunkingConfiguration"] == {
        "ChunkingStrategy": "NONE"
    }
    assert properties["DataDeletionPolicy"] == "RETAIN"


def test_vector_store(default):
    template = default.data_template
    index = logical_id(template, "AWS::S3Vectors::Index")
    vector_bucket = logical_id(template, "AWS::S3Vectors::VectorBucket")
    (knowledge_base,) = template.find_resources("AWS::Bedrock::KnowledgeBase").values()
    configuration = knowledge_base["Properties"]["KnowledgeBaseConfiguration"]
    vector = configuration["VectorKnowledgeBaseConfiguration"]
    model = "arn:aws:bedrock:{}::foundation-model/amazon.titan-embed-text-v2:0".format(REGION)

    assert template.to_json()["Resources"][index]["Properties"] == {
        "DataType": "float32",
        "Dimension": 1024,
        "DistanceMetric": "cosine",
        "MetadataConfiguration": {
            "NonFilterableMetadataKeys": ["AMAZON_BEDROCK_TEXT", "AMAZON_BEDROCK_METADATA"]
        },
        "VectorBucketArn": {"Fn::GetAtt": [vector_bucket, "VectorBucketArn"]},
    }
    assert vector["EmbeddingModelArn"] == model
    assert vector["EmbeddingModelConfiguration"] == {
        "BedrockEmbeddingModelConfiguration": {"Dimensions": 1024, "EmbeddingDataType": "FLOAT32"}
    }
    assert knowledge_base["Properties"]["StorageConfiguration"] == {
        "Type": "S3_VECTORS",
        "S3VectorsConfiguration": {"IndexArn": {"Fn::GetAtt": [index, "IndexArn"]}},
    }


def test_protect_retains_data(default, protected):
    for soc, data_types in (
        (protected, {"AWS::S3::Bucket", "AWS::S3Vectors::VectorBucket", "AWS::S3Vectors::Index"}),
        (default, set()),
    ):
        for stack, template, expected in (
            (soc.data, soc.data_template, data_types),
            (soc.service, soc.template, set()),
        ):
            retained = {
                resource["Type"]
                for resource in template.to_json()["Resources"].values()
                if resource.get("DeletionPolicy") == "Retain"
            }
            assert retained == expected
            assert stack.termination_protection == bool(expected)
        auto_delete = soc.data_template.find_resources("Custom::S3AutoDeleteObjects")
        assert bool(auto_delete) != bool(data_types)


def test_prefixes_agree(default, tmp_path):
    from scripts import build_documents

    snapshot_id = default.data_template.to_json()["Outputs"]["SnapshotId"]["Value"]
    out = tmp_path / "out"
    chunks = str(ROOT / "examples/chunks.jsonl")
    build_documents.main(["--chunks", chunks, "--snapshot-id", snapshot_id, "--out", str(out)])
    (data_source,) = default.data_template.find_resources("AWS::Bedrock::DataSource").values()
    configuration = data_source["Properties"]["DataSourceConfiguration"]["S3Configuration"]
    (prefix,) = configuration["InclusionPrefixes"]

    class Storage:
        def get_object(self, **request):
            self.key = request["Key"]
            return {"Body": io.BytesIO((out / self.key).read_bytes())}

    storage = Storage()
    manifest = server.load_manifest(storage, "documents", snapshot_id)
    role = runtime_of(default)["Properties"]["RoleArn"]["Fn::GetAtt"][0]
    readable = [
        resource["Fn::Join"][1][-1].lstrip("/")
        for statement in statements(default.template, role)
        if "s3:GetObject" in actions(statement)
        for resource in as_list(statement["Resource"])
    ]
    documents = [
        path.relative_to(out).as_posix()
        for path in out.rglob("*")
        if path.name.endswith((".txt", ".txt.metadata.json"))
    ]

    assert manifest["snapshot_id"] == snapshot_id
    assert any(fnmatch.fnmatchcase(storage.key, pattern) for pattern in readable)
    assert documents and all(name.startswith(prefix) for name in documents)


def test_logical_ids_kept(default):
    expected = {
        "Documents7E5B2978": "AWS::S3::Bucket",
        "VectorBucket": "AWS::S3Vectors::VectorBucket",
        "VectorIndex": "AWS::S3Vectors::Index",
        "KnowledgeBase": "AWS::Bedrock::KnowledgeBase",
        "DataSource": "AWS::Bedrock::DataSource",
    }

    resources = default.data_template.to_json()["Resources"]

    assert {name: resources[name]["Type"] for name in expected} == expected


def rendered(value, known):
    if isinstance(value, str):
        return value
    if "Fn::Join" in value:
        separator, parts = value["Fn::Join"]
        return separator.join(rendered(part, known) for part in parts)
    return known[json.dumps(value)]


def test_runtime_url(default):
    from examples.call import endpoint

    url = default.template.to_json()["Outputs"]["RuntimeUrl"]["Value"]
    runtime = logical_id(default.template, "AWS::BedrockAgentCore::Runtime")
    runtime_id = "SocMcpService-abcdefghij"
    arn = "arn:aws:bedrock-agentcore:{}:{}:runtime/{}".format(REGION, ACCOUNT, runtime_id)
    known = {
        json.dumps({"Ref": "AWS::Partition"}): "aws",
        json.dumps({"Ref": "AWS::Region"}): REGION,
        json.dumps({"Ref": "AWS::AccountId"}): ACCOUNT,
        json.dumps({"Fn::GetAtt": [runtime, "AgentRuntimeId"]}): runtime_id,
    }

    assert rendered(url, known) == endpoint(arn)


def test_runtime_log_group(default):
    value = default.template.to_json()["Outputs"]["RuntimeLogGroup"]["Value"]
    runtime = logical_id(default.template, "AWS::BedrockAgentCore::Runtime")
    known = {json.dumps({"Fn::GetAtt": [runtime, "AgentRuntimeId"]}): "SocMcpService-abcdefghij"}

    expected = "/aws/bedrock-agentcore/runtimes/SocMcpService-abcdefghij-DEFAULT"
    assert rendered(value, known) == expected


def test_two_stacks(default):
    data_types = {r["Type"] for r in default.data_template.to_json()["Resources"].values()}
    service_types = {r["Type"] for r in default.template.to_json()["Resources"].values()}

    assert DATA_TYPES <= data_types
    assert "AWS::BedrockAgentCore::Runtime" not in data_types
    assert "AWS::BedrockAgentCore::Runtime" in service_types
    assert not DATA_TYPES & service_types
    assert default.data in default.service.dependencies
    assert default.service not in default.data.dependencies


def test_stack_outputs(default, protected):
    for soc in (default, protected):
        data = soc.data_template.to_json()["Outputs"]
        outputs = {**data, **soc.template.to_json()["Outputs"]}

        assert {"BucketName", "KnowledgeBaseId", "DataSourceId", "SnapshotId"} <= set(data)
        assert {"RuntimeArn", "RuntimeUrl", "RuntimeLogGroup"} <= set(outputs)
        assert not {"Protect", "ClientRoleArn"} & set(outputs)
