import argparse
import hashlib
import json
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any, NoReturn, get_args

from soc_mcp import Source

DOCUMENTS = "documents/"
MANIFESTS = "manifests/"
SOURCES = get_args(Source)
FIELDS = ("chunk_key", "doc_id", "source", "version", "text", "text_sha256")
METADATA_KEYS = ("source", "doc_id", "chunk_key", "version", "text_sha256")
METADATA_LIMIT = 1024
TEXT_LIMIT = 50000
SAFE_KEY = re.compile(r"[0-9A-Za-z!_.*'()-]+")
SNAPSHOT_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}")


def metadata(row: dict[str, str], snapshot_id: str) -> bytes:
    values = {key: row[key] for key in METADATA_KEYS} | {"snapshot_id": snapshot_id}
    attributes = {
        key: {"value": {"type": "STRING", "stringValue": value}, "includeForEmbedding": False}
        for key, value in values.items()
    }
    return json.dumps({"metadataAttributes": attributes}, ensure_ascii=False).encode()


class Refused(ValueError):
    pass


def refuse_constant(name: str) -> NoReturn:
    raise Refused("{} is not valid JSON".format(name))


def unique_names(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, value in pairs:
        if name in found:
            raise Refused("name {!r} appears more than once in one object".format(name))
        found[name] = value
    return found


def read_rows(data: bytes) -> list[dict[str, str]]:
    lines = data.splitlines()
    if not lines:
        raise SystemExit("the chunk file is empty; a snapshot needs at least one chunk")
    rows = []
    for number, line in enumerate(lines, start=1):
        try:
            row: Any = json.loads(
                line.decode("utf-8"), parse_constant=refuse_constant, object_pairs_hook=unique_names
            )
        except RecursionError:
            raise SystemExit("line {}: nested too deeply to be read".format(number)) from None
        except Refused as error:
            raise SystemExit("line {}: {}".format(number, error)) from None
        except ValueError as error:
            message = "line {}: not a JSON object in UTF-8: {}".format(number, error)
            raise SystemExit(message) from None
        if not isinstance(row, dict):
            raise SystemExit("line {}: not a JSON object".format(number))
        for field in FIELDS:
            if not isinstance(row.get(field), str):
                raise SystemExit("line {}: {} must be a string".format(number, field))
        rows.append(row)
    return rows


def check(rows: list[dict[str, str]], snapshot_id: str) -> None:
    seen = set()
    for number, row in enumerate(rows, start=1):
        key = row["chunk_key"]
        if not SAFE_KEY.fullmatch(key) or ".." in key:
            raise SystemExit("chunk key {!r} is not a safe object name".format(key))
        if key.lower() in seen:
            raise SystemExit(
                "duplicate chunk key {!r} (keys are compared ignoring case)".format(key)
            )
        seen.add(key.lower())
        if row["source"] not in SOURCES:
            raise SystemExit("chunk {} has unknown source {!r}".format(key, row["source"]))
        if hashlib.sha256(row["text"].encode()).hexdigest() != row["text_sha256"]:
            raise SystemExit("chunk {} text does not match its text_sha256".format(key))
        if not row["text"].strip():
            raise SystemExit("line {}: the text of chunk {} is empty".format(number, key))
        if len(row["text"]) > TEXT_LIMIT:
            raise SystemExit(
                "line {}: the text of chunk {} is {} characters, over {}".format(
                    number, key, len(row["text"]), TEXT_LIMIT
                )
            )
        size = len(metadata(row, snapshot_id))
        if size > METADATA_LIMIT:
            raise SystemExit(
                "chunk {} metadata is {} bytes, over {}".format(key, size, METADATA_LIMIT)
            )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Turn a JSONL file of chunks into the files of the Knowledge Base bucket."
    )
    parser.add_argument("--chunks", type=Path, required=True)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    if not SNAPSHOT_ID.fullmatch(args.snapshot_id):
        raise SystemExit(
            "snapshot id {!r} must be 1 to 64 letters, digits, '.', '_' or '-', starting with "
            "a letter or digit".format(args.snapshot_id)
        )
    data = args.chunks.read_bytes()
    rows = read_rows(data)
    check(rows, args.snapshot_id)

    documents = args.out / DOCUMENTS / args.snapshot_id
    if documents.exists():
        shutil.rmtree(documents)
    documents.mkdir(parents=True)
    for row in rows:
        name = "{}.txt".format(row["chunk_key"])
        (documents / name).write_text(row["text"], encoding="utf-8")
        (documents / "{}.metadata.json".format(name)).write_bytes(metadata(row, args.snapshot_id))

    counts = Counter(row["source"] for row in rows)
    manifest = {
        "snapshot_id": args.snapshot_id,
        "chunk_count": len(rows),
        "source_counts": {source: counts[source] for source in SOURCES},
        "chunks_sha256": hashlib.sha256(data).hexdigest(),
    }
    manifests = args.out / MANIFESTS
    manifests.mkdir(exist_ok=True)
    (manifests / "{}.json".format(args.snapshot_id)).write_text(json.dumps(manifest))


if __name__ == "__main__":
    main()
