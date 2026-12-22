import io
import json
import logging
import re
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from botocore.stub import Stubber
from conftest import MANIFEST, QUERY, SNAPSHOT_ID
from mcp import Client
from uvicorn import Server

from soc_mcp import __version__, server

KNOWLEDGE_BASE_ID = "KB12345678"
RESULT = {
    "content": {"text": "Revert the file from configuration management."},
    "score": 0.81,
    "location": {"type": "S3", "s3Location": {"uri": "s3://bucket/documents/k1.txt"}},
    "metadata": {"chunk_key": "k1", "source": "playbook", "doc_id": "sshd-config-change.md"},
}
ENDPOINT = "https://bedrock-agent-runtime"


def retrieve_request(source_filter=None):
    snapshot = {"equals": {"key": "snapshot_id", "value": SNAPSHOT_ID}}
    filter_ = {"andAll": [snapshot, source_filter]} if source_filter else snapshot
    return {
        "knowledgeBaseId": KNOWLEDGE_BASE_ID,
        "retrievalQuery": {"text": QUERY},
        "retrievalConfiguration": {
            "vectorSearchConfiguration": {"numberOfResults": 3, "filter": filter_}
        },
    }


def aws_client(service="bedrock-agent-runtime", **options):
    return boto3.client(
        service,
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
        **options,
    )


def raising(error):
    client = aws_client(config=Config(retries={"total_max_attempts": 1}))

    def fail(**_):
        raise error

    client.meta.events.register("before-send.bedrock-agent-runtime.Retrieve", fail)
    return client


def answering(response):
    client = aws_client()
    stubber = Stubber(client)
    stubber.add_response("retrieve", response)
    stubber.activate()
    return client


def serve(client, manifest=MANIFEST):
    return server.build_server(client, KNOWLEDGE_BASE_ID, manifest)


@pytest.fixture
def agent_runtime():
    client = aws_client()
    with Stubber(client) as stubber:
        yield client, stubber
        stubber.assert_no_pending_responses()


def log_lines(capsys):
    found = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    return [(line["tool"], line["result_count"], line["error_class"]) for line in found]


async def call(mcp_server, name, arguments):
    async with Client(mcp_server) as client:
        return await client.call_tool(name, arguments)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("arguments", "source_filter"),
    [
        ({}, None),
        (
            {"source_types": ["playbook", "mitre"]},
            {"in": {"key": "source", "value": ["playbook", "mitre"]}},
        ),
        ({"snapshot_id": "other", "filter": {}}, None),
    ],
    ids=["all-sources", "some-sources", "extra-arguments"],
)
async def test_search_answer_and_log(agent_runtime, capsys, caplog, arguments, source_filter):
    client, stubber = agent_runtime
    stubber.add_response(
        "retrieve", {"retrievalResults": [RESULT]}, retrieve_request(source_filter)
    )
    caplog.set_level(logging.DEBUG)

    result = await call(
        serve(client), "search_soc", {"query": QUERY, "max_results": 3, **arguments}
    )

    assert not result.is_error
    assert json.loads(result.content[0].text) == {
        "query": QUERY,
        "snapshot_id": SNAPSHOT_ID,
        "result_count": 1,
        "results": [
            {
                "rank": 1,
                "score": 0.81,
                "text": "Revert the file from configuration management.",
                "chunk_id": "k1",
                "source_type": "playbook",
                "source_reference": "sshd-config-change.md",
                "location": RESULT["location"],
            }
        ],
    }
    out = capsys.readouterr().out
    (line,) = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    assert isinstance(line.pop("duration_ms"), int)
    assert line == {
        "tool": "search_soc",
        "snapshot_id": SNAPSHOT_ID,
        "result_count": 1,
        "error_class": None,
    }
    assert "sshd_config" not in out + caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "arguments",
    [
        {"query": "  ab  "},
        {"query": "x" * 1001},
        {"query": QUERY, "max_results": 0},
        {"query": QUERY, "max_results": 21},
        {"query": QUERY, "max_results": True},
        {"query": QUERY, "source_types": []},
        {"query": QUERY, "source_types": ["blog"]},
    ],
)
async def test_limits_refused_early(arguments):
    client = aws_client()
    with Stubber(client) as stubber:
        stubber.add_response("retrieve", {"retrievalResults": []})

        result = await call(serve(client), "search_soc", arguments)

        assert result.is_error
        with pytest.raises(AssertionError, match="1 responses remaining"):
            stubber.assert_no_pending_responses()


@pytest.mark.anyio
async def test_schema_and_instructions():
    async with Client(serve(aws_client())) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        instructions = client.instructions

    properties = tools["search_soc"].input_schema["properties"]
    query = {"type": "string", "minLength": 3, "maxLength": 1000}
    max_results = {"type": "integer", "minimum": 1, "maximum": 20, "default": 5}
    assert properties["query"].items() >= query.items()
    assert properties["max_results"].items() >= max_results.items()
    sources, _ = properties["source_types"]["anyOf"]
    assert sources == {
        "type": "array",
        "minItems": 1,
        "items": {"type": "string", "enum": ["wazuh-docs", "mitre", "misp", "playbook"]},
    }
    for text in (instructions, tools["search_soc"].description):
        assert re.search(r"\bdata\b.*\bnot (as )?instructions\b", text)
    assert set(tools) == {"search_soc", "get_corpus_status"}
    for tool in tools.values():
        hints = tool.annotations.model_dump(by_alias=True)
        assert hints["readOnlyHint"] is True
        assert hints["openWorldHint"] is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "error_class", "message"),
    [
        (
            ClientError(
                {"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}}, "Retrieve"
            ),
            "ThrottlingException",
            "knowledge base request failed: ThrottlingException",
        ),
        (
            ReadTimeoutError(endpoint_url=ENDPOINT),
            "ReadTimeoutError",
            "knowledge base did not answer in time",
        ),
        (
            ConnectTimeoutError(endpoint_url=ENDPOINT),
            "ConnectTimeoutError",
            "knowledge base did not answer in time",
        ),
    ],
    ids=["throttling", "read-timeout", "connect-timeout"],
)
async def test_aws_errors(capsys, error, error_class, message):
    result = await call(serve(raising(error)), "search_soc", {"query": QUERY})

    assert result.is_error
    assert result.content[0].text.endswith(message)
    assert log_lines(capsys) == [("search_soc", None, error_class)]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("client", "error_class"),
    [
        (
            partial(raising, EndpointConnectionError(endpoint_url=ENDPOINT)),
            "EndpointConnectionError",
        ),
        (partial(answering, {"retrievalResults": [{"content": {"text": "x"}}]}), "KeyError"),
    ],
    ids=["lost-connection", "passage-without-metadata"],
)
async def test_other_errors_propagate(capsys, client, error_class):
    result = await call(serve(client()), "search_soc", {"query": QUERY})

    assert (result.is_error, result.content[0].text) == (True, "Error executing tool search_soc")
    assert log_lines(capsys) == [("search_soc", None, error_class)]


class Retrieve(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.attempts += 1
        answers = self.server.answers
        delay, status, body = answers[min(self.server.attempts, len(answers)) - 1]
        if self.server.released.wait(delay):
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@pytest.fixture
def endpoint():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Retrieve)
    httpd.daemon_threads = True
    httpd.attempts, httpd.answers, httpd.released = 0, [], threading.Event()
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.released.set()
    httpd.shutdown()
    httpd.server_close()


ANSWER = json.dumps({"retrievalResults": [RESULT]}).encode()
BUSY = json.dumps({"__type": "ServiceUnavailableException", "message": "busy"}).encode()
TIMED_OUT = json.dumps({"__type": "RequestTimeoutException", "message": "slow"}).encode()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answers", "attempts", "outcome"),
    [
        ([(12, 200, ANSWER), (0, 200, ANSWER)], 2, '"result_count": 1'),
        ([(0, 503, BUSY)], 3, "knowledge base request failed: ServiceUnavailableException"),
        ([(0, 400, TIMED_OUT)], 3, "knowledge base request failed: RequestTimeoutException"),
    ],
    ids=["slow-first-answer", "busy", "request-timeout"],
)
async def test_timeouts_and_retries(endpoint, answers, attempts, outcome):
    endpoint.answers = answers
    url = "http://127.0.0.1:{}".format(endpoint.server_port)
    client = aws_client(endpoint_url=url, config=server.CONFIG)

    result = await call(serve(client), "search_soc", {"query": QUERY})

    assert endpoint.attempts == attempts
    assert outcome in result.content[0].text


COUNTS = {"wazuh-docs": 7, "mitre": 5, "misp": 0, "playbook": 11}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("arguments", "counts", "documents"),
    [
        ({}, COUNTS, 23),
        ({"source_types": ["playbook"]}, COUNTS, 11),
        ({"source_types": ["playbook", "playbook"]}, COUNTS, 11),
        ({"source_types": ["misp"]}, COUNTS, 0),
        ({}, {"wazuh-docs": 0, "mitre": 0, "misp": 4, "playbook": 0}, 4),
    ],
)
async def test_no_passages(agent_runtime, capsys, arguments, counts, documents):
    client, stubber = agent_runtime
    stubber.add_response("retrieve", {"retrievalResults": []})
    counted = {**MANIFEST, "chunk_count": sum(counts.values()), "source_counts": counts}

    result = await call(serve(client, counted), "search_soc", {"query": QUERY, **arguments})

    text = result.content[0].text
    if documents:
        assert result.is_error
        assert SNAPSHOT_ID in text
        assert re.search(r"\b{}\b".format(documents), text)
        assert log_lines(capsys) == [("search_soc", None, "NoResults")]
    else:
        assert json.loads(text)["result_count"] == 0
        assert log_lines(capsys) == [("search_soc", 0, None)]


@pytest.mark.anyio
async def test_corpus_status(capsys):
    result = await call(serve(aws_client()), "get_corpus_status", {})

    assert json.loads(result.content[0].text) == {
        "snapshot_id": SNAPSHOT_ID,
        "chunk_count": 3,
        "source_counts": MANIFEST["source_counts"],
        "chunks_sha256": "a" * 64,
        "service_version": __version__,
    }
    assert log_lines(capsys) == [("get_corpus_status", None, None)]


@pytest.fixture
def s3():
    client = aws_client("s3")
    with Stubber(client) as stubber:
        yield client, stubber


def manifest_body(**changes):
    return {"Body": io.BytesIO(json.dumps({**MANIFEST, **changes}).encode())}


def test_start_reads_manifest(s3):
    client, stubber = s3
    stubber.add_response(
        "get_object",
        manifest_body(),
        {"Bucket": "docs", "Key": "manifests/{}.json".format(SNAPSHOT_ID)},
    )

    assert server.load_manifest(client, "docs", SNAPSHOT_ID) == MANIFEST


@pytest.mark.parametrize(
    ("respond", "refusal", "message"),
    [
        (
            lambda stubber: stubber.add_client_error(
                "get_object", "NoSuchKey", http_status_code=404
            ),
            ClientError,
            "NoSuchKey",
        ),
        (
            lambda stubber: stubber.add_response("get_object", manifest_body(snapshot_id="other")),
            ValueError,
            "snapshot",
        ),
        (
            lambda stubber: stubber.add_response("get_object", manifest_body(chunk_count=4)),
            ValueError,
            "sum",
        ),
    ],
    ids=["missing", "other-snapshot", "counts-do-not-sum"],
)
def test_bad_manifest_refused(s3, respond, refusal, message):
    client, stubber = s3
    respond(stubber)

    with pytest.raises(refusal, match=message):
        server.load_manifest(client, "docs", SNAPSHOT_ID)


def test_no_access_log(monkeypatch):
    s3 = aws_client("s3")
    clients = {"s3": s3, "bedrock-agent-runtime": aws_client()}
    monkeypatch.setattr(boto3, "client", lambda service, **_: clients[service])
    for name, value in {
        "SOC_REGION": "us-east-1",
        "SOC_CORPUS_BUCKET": "docs",
        "SOC_SNAPSHOT_ID": SNAPSHOT_ID,
        "SOC_KNOWLEDGE_BASE_ID": KNOWLEDGE_BASE_ID,
    }.items():
        monkeypatch.setenv(name, value)
    configs = []

    async def stop_before_binding(self, sockets=None):
        configs.append(self.config)

    monkeypatch.setattr(Server, "serve", stop_before_binding)
    loggers = [logging.getLogger("uvicorn{}".format(n)) for n in ("", ".error", ".access", ".asgi")]
    saved = [(lg, lg.level, lg.handlers[:], lg.propagate) for lg in loggers]
    try:
        with Stubber(s3) as stubber:
            stubber.add_response("get_object", manifest_body())
            server.main()
        access = logging.getLogger("uvicorn.access")
        request_line_is_written = access.isEnabledFor(logging.INFO) and configs[0].access_log
    finally:
        for lg, level, handlers, propagate in saved:
            lg.setLevel(level)
            lg.handlers[:] = handlers
            lg.propagate = propagate

    assert len(configs) == 1
    assert not request_line_is_written


def test_log_line_flushed(monkeypatch):
    class Output(io.StringIO):
        unsent = False

        def write(self, text):
            self.unsent = True
            return super().write(text)

        def flush(self):
            self.unsent = False

    output = Output()
    monkeypatch.setattr("sys.stdout", output)

    server.log_call("search_soc", SNAPSHOT_ID, 0.0, 1, None)

    assert output.getvalue() and not output.unsent


def test_server_start(monkeypatch, s3):
    client, stubber = s3
    stubber.add_response("get_object", manifest_body())
    clients, runs = {}, []

    def make_client(service, region_name=None, config=None):
        clients[service] = (region_name, config)
        return client

    monkeypatch.setattr(boto3, "client", make_client)
    monkeypatch.setattr(server.MCPServer, "run", lambda self, **options: runs.append(options))
    monkeypatch.setenv("SOC_REGION", "eu-west-1")
    monkeypatch.setenv("SOC_CORPUS_BUCKET", "docs")
    monkeypatch.setenv("SOC_SNAPSHOT_ID", SNAPSHOT_ID)
    monkeypatch.setenv("SOC_KNOWLEDGE_BASE_ID", KNOWLEDGE_BASE_ID)

    server.main()

    assert clients == {
        "s3": ("eu-west-1", server.CONFIG),
        "bedrock-agent-runtime": ("eu-west-1", server.CONFIG),
    }
    assert runs == [
        {"transport": "streamable-http", "host": "0.0.0.0", "port": 8000, "stateless_http": True}
    ]


@pytest.mark.anyio
async def test_ping_healthy():
    (route,) = [r for r in serve(aws_client()).streamable_http_app().routes if r.path == "/ping"]

    response = await route.endpoint(None)

    assert route.methods >= {"GET"}
    assert (response.status_code, json.loads(response.body)) == (200, {"status": "Healthy"})
