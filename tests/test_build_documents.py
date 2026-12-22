import hashlib
import json
import shutil

import pytest

FIELDS = ("chunk_key", "doc_id", "source", "version", "text", "text_sha256")


def row(key, source="playbook", text="Revert the file.", **changes):
    return {
        "chunk_key": key,
        "doc_id": "{}/{}.md".format(source, key),
        "chunk": 0,
        "source": source,
        "title": "Title",
        "url": "https://example.invalid/doc",
        "version": "v1",
        "indicators": [],
        "text": text,
        "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        **changes,
    }


def lines(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows).encode()


def build(tmp_path, data, snapshot_id="2026-12-19"):
    from scripts import build_documents

    chunks = tmp_path / "chunks.jsonl"
    chunks.write_bytes(data)
    out = tmp_path / "out"
    snapshot = "--snapshot-id={}".format(snapshot_id)
    build_documents.main(["--chunks", str(chunks), snapshot, "--out", str(out)])
    return chunks, out


def files(out):
    return {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}


def test_bucket_layout(tmp_path):
    rows = [row("a1"), row("b2", source="mitre", text="Command interpreter. Ünïcode.")]

    chunks, out = build(tmp_path, lines(*rows))

    assert files(out) == {
        "documents/2026-12-19/a1.txt",
        "documents/2026-12-19/a1.txt.metadata.json",
        "documents/2026-12-19/b2.txt",
        "documents/2026-12-19/b2.txt.metadata.json",
        "manifests/2026-12-19.json",
    }
    assert (out / "documents/2026-12-19/b2.txt").read_text(encoding="utf-8") == rows[1]["text"]
    metadata = json.loads((out / "documents/2026-12-19/b2.txt.metadata.json").read_bytes())
    assert metadata == {
        "metadataAttributes": {
            key: {"value": {"type": "STRING", "stringValue": value}, "includeForEmbedding": False}
            for key, value in {
                "source": "mitre",
                "doc_id": "mitre/b2.md",
                "chunk_key": "b2",
                "version": "v1",
                "text_sha256": rows[1]["text_sha256"],
                "snapshot_id": "2026-12-19",
            }.items()
        }
    }
    assert json.loads((out / "manifests/2026-12-19.json").read_bytes()) == {
        "snapshot_id": "2026-12-19",
        "chunk_count": 2,
        "source_counts": {"wazuh-docs": 0, "mitre": 1, "misp": 0, "playbook": 1},
        "chunks_sha256": hashlib.sha256(chunks.read_bytes()).hexdigest(),
    }


NOT_CHUNKS = [
    "",
    "{",
    "[]",
    "1",
    '"a2"',
    "null",
    *(json.dumps({k: v for k, v in row("a2").items() if k != field}) for field in FIELDS),
    json.dumps({**row("a2"), "text": None}),
    json.dumps({**row("a2"), "source": 1}),
]
CP1251 = json.dumps({**row("a2"), "doc_id": "файл"}, ensure_ascii=False).encode("cp1251")
NOT_NUMBERS = [("NaN", float("nan")), ("Infinity", float("inf")), ("-Infinity", float("-inf"))]
REPEATED = [
    (json.dumps({**row("a2"), "text": None})[:-1] + ', "text": "Revert the file."}', "text"),
    (json.dumps(row("a2"))[:-1] + ', "extra": {"a": 1, "a": 1}}', "a"),
    (json.dumps(row("a2"))[:-1] + ', "\\u0074ext": "Revert the file."}', "text"),
]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (lines(row("a..b")), r"\.\."),
        (lines(row("a b")), "safe object name"),
        (lines(row("a#b")), "safe object name"),
        (lines(row("")), "safe object name"),
        (lines(row("a/b")), "key"),
        (lines(row("Ab1"), row("aB1")), "duplicate"),
        (lines(row("a1"), row("a2", text="")), "line 2: .*a2.* empty"),
        (lines(row("a1", text=" \n")), "line 1: .*empty"),
        (lines(row("a1"), row("a2", text="x" * 50001)), "line 2: .*50001 characters, over 50000"),
        (lines(row("a1", text_sha256="0" * 64)), "sha256"),
        (lines(row("a1", source="blog")), "source"),
        (lines(row("a1", doc_id="d" * 1100)), "1024"),
        (b"", "empty"),
        (lines(row("a1")) + CP1251 + b"\n", "line 2"),
        *((lines(row("a1")) + line.encode() + b"\n", "line 2") for line in NOT_CHUNKS),
        *(
            (lines(row("a1"), row("a2", chunk=value)), "line 2: {} is not valid JSON".format(name))
            for name, value in NOT_NUMBERS
        ),
        *(
            (
                lines(row("a1")) + line.encode() + b"\n",
                "line 2: name '{}' appears more than once in one object".format(name),
            )
            for line, name in REPEATED
        ),
    ],
)
def test_bad_input_refused(tmp_path, data, message):
    with pytest.raises(SystemExit, match=message):
        build(tmp_path, data)

    assert not (tmp_path / "out").exists()


TOO_DEEP = 100000
NESTED = [
    "[" * TOO_DEEP + "]" * TOO_DEEP,
    '{"a":' * TOO_DEEP + "1" + "}" * TOO_DEEP,
    json.dumps(row("a2"))[:-1] + ', "extra": ' + "[" * TOO_DEEP + "]" * TOO_DEEP + "}",
]


@pytest.mark.parametrize("line", NESTED, ids=["array", "object", "extra-field"])
def test_nesting_too_deep_refused(tmp_path, line):
    with pytest.raises(SystemExit, match="line 2: nested too deeply"):
        build(tmp_path, lines(row("a1")) + line.encode() + b"\n")

    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("key", "text", "snapshot_id"),
    [
        ("Aa0!_.*'()-z", "Revert the file.", "2026-12-19"),
        ("a1", "é" * 50000, "2026-12-19"),
        ("a1", "Revert the file.", "a" * 64),
        ("a1", "Revert the file.", "Z9._-aZ"),
    ],
    ids=["every-safe-character", "longest-text", "longest-snapshot-id", "snapshot-id-characters"],
)
def test_limits_accepted(tmp_path, key, text, snapshot_id):
    _, out = build(tmp_path, lines(row(key, text=text)), snapshot_id)

    document = out / "documents" / snapshot_id / "{}.txt".format(key)
    assert document.read_text(encoding="utf-8") == text
    assert (out / "manifests" / "{}.json".format(snapshot_id)).exists()


def test_metadata_limit(tmp_path):
    _, out = build(tmp_path, lines(row("a1", doc_id="")), snapshot_id="s")
    (written,) = out.rglob("a1.txt.metadata.json")
    letters, odd = divmod(1024 - len(written.read_bytes()), 2)
    doc_id = "д" * letters + "d" * odd
    shutil.rmtree(out)

    _, out = build(tmp_path, lines(row("a1", doc_id=doc_id)), snapshot_id="s")

    (written,) = out.rglob("a1.txt.metadata.json")
    data = written.read_bytes()
    assert len(data) == 1024
    assert doc_id.encode() in data
    with pytest.raises(SystemExit, match="1024"):
        build(tmp_path, lines(row("a1", doc_id=doc_id + "d")), snapshot_id="s")


def test_snapshot_prefixes(tmp_path):
    _, out = build(tmp_path, lines(row("a1"), row("a2")), snapshot_id="A")
    build(tmp_path, lines(row("a1", text="Changed.")), snapshot_id="B")

    assert files(out) == {
        "documents/A/a1.txt",
        "documents/A/a1.txt.metadata.json",
        "documents/A/a2.txt",
        "documents/A/a2.txt.metadata.json",
        "documents/B/a1.txt",
        "documents/B/a1.txt.metadata.json",
        "manifests/A.json",
        "manifests/B.json",
    }
    assert (out / "documents/A/a1.txt").read_text(encoding="utf-8") == "Revert the file."

    build(tmp_path, lines(row("a2", text="Rebuilt.")), snapshot_id="A")

    assert files(out) == {
        "documents/A/a2.txt",
        "documents/A/a2.txt.metadata.json",
        "documents/B/a1.txt",
        "documents/B/a1.txt.metadata.json",
        "manifests/A.json",
        "manifests/B.json",
    }
    assert (out / "documents/A/a2.txt").read_text(encoding="utf-8") == "Rebuilt."
    assert (out / "documents/B/a1.txt").read_text(encoding="utf-8") == "Changed."


@pytest.mark.parametrize("snapshot_id", ["", "-a", ".a", "_a", "a/b", "a b", "ä1", "a" * 65])
def test_bad_snapshot_id_refused(tmp_path, snapshot_id):
    with pytest.raises(SystemExit, match="snapshot"):
        build(tmp_path, lines(row("a1")), snapshot_id=snapshot_id)

    assert not (tmp_path / "out").exists()
