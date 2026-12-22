import asyncio
import contextlib
import json
import sys

import boto3
import httpx2
import pytest
from botocore.stub import Stubber
from conftest import MANIFEST, QUERY, SNAPSHOT_ID
from mcp.client.streamable_http import streamable_http_client

from soc_mcp import server

ARN = "arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/SocMcpService-abcdefghij"
RESULT = {
    "content": {"text": "Revert the file from configuration management."},
    "score": 0.81,
    "location": {"type": "S3", "s3Location": {"uri": "s3://bucket/documents/2026-12-19/k1.txt"}},
    "metadata": {"chunk_key": "k1", "source": "playbook", "doc_id": "sshd-config-change.md"},
}
REQUEST = {
    "knowledgeBaseId": "KB12345678",
    "retrievalQuery": {"text": QUERY},
    "retrievalConfiguration": {
        "vectorSearchConfiguration": {
            "numberOfResults": 3,
            "filter": {
                "andAll": [
                    {"equals": {"key": "snapshot_id", "value": SNAPSHOT_ID}},
                    {"in": {"key": "source", "value": ["playbook"]}},
                ]
            },
        }
    },
}


def run_example(monkeypatch, respond, *arguments):
    from examples import call

    client = boto3.client(
        "bedrock-agent-runtime",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    with Stubber(client) as stubber:
        respond(stubber)
        mcp_server = server.build_server(client, "KB12345678", MANIFEST)

        @contextlib.asynccontextmanager
        async def in_process(**_):
            app = mcp_server.streamable_http_app(stateless_http=True)
            transport = httpx2.ASGITransport(app=app)
            async with (
                mcp_server.session_manager.run(),
                httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http,
                streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http) as streams,
            ):
                yield streams

        monkeypatch.setattr(call, "aws_iam_streamablehttp_client", in_process)
        monkeypatch.setattr(sys, "argv", ["call.py", "--runtime-arn", ARN, *arguments])
        asyncio.run(call.main())


def test_example_prints_answers(monkeypatch, capsys):
    run_example(
        monkeypatch,
        lambda stubber: stubber.add_response("retrieve", {"retrievalResults": [RESULT]}, REQUEST),
        "--max-results",
        "3",
        "--source-type",
        "playbook",
        QUERY,
    )

    out = capsys.readouterr().out
    printed = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    (status,) = [line for line in printed if "start_ms" in line]
    (answer,) = [line for line in printed if "query_index" in line]
    assert status["snapshot_id"] == SNAPSHOT_ID
    assert (answer["query"], answer["result_count"]) == (QUERY, 1)
    assert answer["results"][0]["text"] == RESULT["content"]["text"]


@pytest.mark.parametrize(
    ("respond", "query", "named"),
    [
        (
            lambda stubber: stubber.add_client_error(
                "retrieve", "ThrottlingException", "Rate exceeded", 429
            ),
            QUERY,
            "ThrottlingException",
        ),
        (lambda stubber: None, "ab", "query"),
    ],
    ids=["tool-error", "refused-argument"],
)
def test_example_failure_line(monkeypatch, respond, query, named):
    with pytest.raises(SystemExit) as stop:
        run_example(monkeypatch, respond, query)

    message = stop.value.code
    assert message.startswith("search_soc failed: ")
    assert len(message.splitlines()) == 1
    assert named in message
