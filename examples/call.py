import argparse
import asyncio
import json
import time
from typing import Any
from urllib.parse import quote

from mcp import ClientSession
from mcp.types import TextContent
from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client

URL = "https://bedrock-agentcore.{}.amazonaws.com/runtimes/{}/invocations?qualifier=DEFAULT"


class Failed(Exception):
    pass


def endpoint(runtime_arn: str) -> str:
    return URL.format(runtime_arn.split(":")[3], quote(runtime_arn, safe=""))


async def call_tool(session: ClientSession, name: str, arguments: dict[str, Any]) -> Any:
    result = await session.call_tool(name, arguments)
    text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
    if result.is_error:
        raise Failed("{} failed: {}".format(name, " ".join(text.splitlines())))
    return json.loads(text)


async def ask(session: ClientSession, args: argparse.Namespace) -> None:
    started = time.monotonic()
    await session.initialize()
    status = await call_tool(session, "get_corpus_status", {})
    print(json.dumps({"start_ms": round((time.monotonic() - started) * 1000), **status}))
    for index, query in enumerate(args.queries):
        arguments: dict[str, Any] = {"query": query, "max_results": args.max_results}
        if args.source_types:
            arguments["source_types"] = args.source_types
        started = time.monotonic()
        answer = await call_tool(session, "search_soc", arguments)
        duration_ms = round((time.monotonic() - started) * 1000)
        print(json.dumps({"query_index": index, "duration_ms": duration_ms, **answer}))


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Call the deployed SOC MCP server through mcp-proxy-for-aws."
    )
    parser.add_argument("--runtime-arn", required=True)
    parser.add_argument("--max-results", type=int, default=5)
    parser.add_argument("--source-type", action="append", dest="source_types")
    parser.add_argument("queries", nargs="+")
    args = parser.parse_args()

    client = aws_iam_streamablehttp_client(
        endpoint=endpoint(args.runtime_arn),
        aws_service="bedrock-agentcore",
        aws_region=args.runtime_arn.split(":")[3],
        terminate_on_close=False,
    )
    failure = ""
    async with client as (read, write), ClientSession(read, write) as session:
        try:
            await ask(session, args)
        except Failed as error:
            failure = str(error)
    if failure:
        raise SystemExit(failure)


if __name__ == "__main__":
    asyncio.run(main())
