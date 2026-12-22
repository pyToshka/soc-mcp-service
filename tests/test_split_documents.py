import hashlib
import json
import os
import subprocess
import sys

import pytest
from conftest import ROOT


def split(tmp_path, *args):
    from examples import split_documents

    out = tmp_path / "build" / "chunks" / "playbook.jsonl"
    split_documents.main(["--source", "playbook", "--version", "1", "--out", str(out), *args])
    return [json.loads(line) for line in out.read_text().splitlines()]


SSH = "First step.\n\nSecond step.\n"
PHISHING = "Report the message.\n"


@pytest.mark.parametrize(
    ("files", "texts"),
    [
        (
            {"ir/ssh.md": SSH, "phishing.md": PHISHING},
            {"ir/ssh.md": ["First step.\n\nSecond step."], "phishing.md": ["Report the message."]},
        ),
        ({"ir/ssh.md": SSH}, {"ssh.md": ["First step.\n\nSecond step."]}),
    ],
    ids=["two-files", "one-file"],
)
def test_chunk_rows(tmp_path, files, texts):
    docs = tmp_path / "docs"
    (docs / "ir").mkdir(parents=True)
    for name, content in files.items():
        (docs / name).write_text(content)

    rows = split(tmp_path, *(str(docs / name) for name in files))

    by_doc: dict[str, list[str]] = {}
    for row in rows:
        assert set(row) == {"chunk_key", "doc_id", "source", "version", "text", "text_sha256"}
        assert (row["source"], row["version"]) == ("playbook", "1")
        assert row["text_sha256"] == hashlib.sha256(row["text"].encode()).hexdigest()
        by_doc.setdefault(row["doc_id"], []).append(row["text"])
    assert by_doc == texts


@pytest.mark.parametrize(
    ("cwd", "files", "doc_ids"),
    [
        ("work", ["x.md"], ["x.md"]),
        ("work", ["x.md", "ir/p.md"], ["x.md", "ir/p.md"]),
        ("work", ["./x.md"], ["x.md"]),
        ("work/ir", ["../x.md"], ["x.md"]),
        ("work", ["./ir/p.md", "../work/x.md"], ["ir/p.md", "x.md"]),
        ("work", ["link/s.md"], ["s.md"]),
        ("work", ["link/../x.md"], ["x.md"]),
        ("work", ["link/../sub2/z.md", "y.md"], ["sub2/z.md", "y.md"]),
        ("work", ["X.MD"], ["X.MD"]),
        ("work", ["/System/Volumes/Data{cwd}/x.md"], ["x.md"]),
    ],
    ids=[
        "name",
        "file-and-subfolder",
        "dot",
        "dot-dot-from-subfolder",
        "dot-segments",
        "link",
        "link-then-dot-dot",
        "folder-only-behind-link",
        "other-case",
        "firmlink",
    ],
)
def test_path_forms(tmp_path, monkeypatch, cwd, files, doc_ids):
    for name in ("real/x.md", "real/sub/s.md", "real/sub2/z.md", "work/x.md", "work/y.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("Text of {}.\n".format(name))
    (tmp_path / "work" / "ir").mkdir()
    (tmp_path / "work" / "ir" / "p.md").write_text("Text of work/ir/p.md.\n")
    (tmp_path / "work" / "link").symlink_to(tmp_path / "real" / "sub")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path / cwd)
    files = [name.format(cwd=os.getcwd()) for name in files]
    for name in files:
        if not os.path.exists(name):
            pytest.skip("{} names no file: case-sensitive file system or not macOS".format(name))
    expected = []
    for name, doc_id in zip(files, doc_ids, strict=True):
        with open(name, encoding="utf-8") as file:
            expected.append((doc_id, file.read().strip()))

    rows = split(tmp_path, *files)

    assert sorted((row["doc_id"], row["text"]) for row in rows) == sorted(expected)


@pytest.mark.parametrize(
    ("files", "doc_ids"),
    [
        (["home/alice/docs/a.md", "home/alice/b.md"], {"docs/a.md", "b.md"}),
        (["home/bob/a.md", "home/carol/b.md"], {"bob/a.md", "carol/b.md"}),
        (["home/alice/a.md", "home/bob/b.md"], None),
        (["a.md", "/etc/hosts"], None),
        (["home/alice/docs/a.md", "home/bob/b.md"], None),
    ],
    ids=[
        "inside-home",
        "beside-home",
        "home-below-shared-folder",
        "only-root-shared",
        "home-in-the-middle",
    ],
)
def test_home_root_kept_out(tmp_path, monkeypatch, capsys, files, doc_ids):
    monkeypatch.setenv("HOME", str(tmp_path / "home" / "alice"))
    paths = [tmp_path / name for name in files]
    for path in paths:
        if path.is_relative_to(tmp_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Step.\n")

    if doc_ids is None:
        with pytest.raises(SystemExit):
            split(tmp_path, *map(str, paths))
        assert "doc_id" in capsys.readouterr().err
        assert not (tmp_path / "build").exists()
    else:
        assert {row["doc_id"] for row in split(tmp_path, *map(str, paths))} == doc_ids


@pytest.mark.parametrize(
    ("home", "files"),
    [
        ("link/alice", ["home/alice/a.md", "home/bob/b.md"]),
        ("home/alice", ["link/alice/a.md", "link/bob/b.md"]),
    ],
    ids=["home-through-link", "files-through-link"],
)
def test_home_link_refused(tmp_path, monkeypatch, capsys, home, files):
    (tmp_path / "home" / "alice").mkdir(parents=True)
    (tmp_path / "home" / "bob").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "home")
    monkeypatch.setenv("HOME", str(tmp_path / home))
    for name in files:
        (tmp_path / name).write_text("Step.\n")

    with pytest.raises(SystemExit):
        split(tmp_path, *(str(tmp_path / name) for name in files))

    assert "doc_id" in capsys.readouterr().err
    assert not (tmp_path / "build").exists()


@pytest.mark.parametrize(
    ("home", "files"),
    [
        ("{tmp}/home/ALICE", ["{tmp}/home/alice/a.md", "{tmp}/home/bob/b.md"]),
        ("{tmp}/home/alice", ["{tmp}/home/ALICE/a.md", "{tmp}/home/bob/b.md"]),
        ("/System/Volumes/Data{tmp}/home/alice", ["{tmp}/home/alice/a.md", "{tmp}/home/bob/b.md"]),
        (
            "{tmp}/home/alice",
            [
                "/System/Volumes/Data{tmp}/home/alice/a.md",
                "/System/Volumes/Data{tmp}/home/bob/b.md",
            ],
        ),
    ],
    ids=[
        "home-in-other-case",
        "files-in-other-case",
        "home-through-firmlink",
        "files-through-firmlink",
    ],
)
def test_home_spelling_refused(tmp_path, monkeypatch, capsys, home, files):
    for name in ("home/alice/a.md", "home/bob/b.md"):
        (tmp_path / name).parent.mkdir(parents=True)
        (tmp_path / name).write_text("Step.\n")
    home, *files = (template.format(tmp=tmp_path) for template in (home, *files))
    for path in (home, *files):
        if not os.path.exists(path):
            pytest.skip("{} names no folder: case-sensitive file system or not macOS".format(path))
    monkeypatch.setenv("HOME", home)

    with pytest.raises(SystemExit):
        split(tmp_path, *files)

    assert "doc_id" in capsys.readouterr().err
    assert not (tmp_path / "build").exists()


@pytest.mark.parametrize(
    ("text", "limit", "chunks"),
    [
        (
            "First step.\n\nSecond step.\n\n\nThird step.\n",
            2000,
            ["First step.\n\nSecond step.\n\nThird step."],
        ),
        ("a" * 25 + "\n\nbb\n\ncc\n", 10, ["a" * 10, "a" * 10, "aaaaa\n\nbb", "cc"]),
        ("aaaa\n\nbbbb\n\ncc\n", 10, ["aaaa\n\nbbbb", "cc"]),
        ("aaaa\n\nbbbbb\n", 10, ["aaaa", "bbbbb"]),
        ("First step.\n  \t\nSecond step.\n", 12, ["First step.", "Second step."]),
        (
            "Stop the service.\nRestore the file.\n\nStart it again.\n",
            40,
            ["Stop the service.\nRestore the file.", "Start it again."],
        ),
    ],
    ids=[
        "blank-lines",
        "long-paragraph-cut",
        "exact-fill",
        "break-counts",
        "spaces-on-blank-line",
        "single-line-break",
    ],
)
def test_paragraph_packing(tmp_path, text, limit, chunks):
    source = tmp_path / "doc.md"
    source.write_text(text)

    rows = split(tmp_path, "--max-chars", str(limit), str(source))

    assert [row["text"] for row in rows] == chunks


@pytest.mark.parametrize("limit", ["0", "-5"])
def test_limit_below_one_refused(tmp_path, capsys, limit):
    source = tmp_path / "doc.md"
    source.write_text("Step.\n")

    with pytest.raises(SystemExit):
        split(tmp_path, "--max-chars", limit, str(source))

    assert "--max-chars" in capsys.readouterr().err
    assert not (tmp_path / "build").exists()


def test_limit_of_one_accepted(tmp_path):
    source = tmp_path / "doc.md"
    source.write_text("Ab\n")

    rows = split(tmp_path, "--max-chars", "1", str(source))

    assert [row["text"] for row in rows] == ["A", "b"]


def test_cut_paragraph_reported(tmp_path, capsys):
    source = tmp_path / "doc.md"
    source.write_text("\n\n" + "a" * 10 + "\n\n" + "b" * 11 + "\n")

    rows = split(tmp_path, "--max-chars", "10", str(source))

    assert [row["text"] for row in rows] == ["a" * 10, "b" * 10, "b"]
    assert capsys.readouterr().err.splitlines() == [
        "doc.md: paragraph 2 has 11 characters and is cut into pieces of 10"
    ]


def test_shell_split_then_build(tmp_path):
    texts = {"ir/ssh.md": "Вернуть файл.", "phishing.md": "Сообщить о письме."}
    (tmp_path / "ir").mkdir()
    for name, text in texts.items():
        (tmp_path / name).write_text(text + "\n", encoding="utf-8")
    chunks, out = tmp_path / "chunks.jsonl", tmp_path / "out"
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "PYTHONUTF8": "0"}
    split = ["examples/split_documents.py", "--source", "mitre", "--version", "1"]
    build = ["scripts/build_documents.py", "--chunks", str(chunks), "--snapshot-id", "s1"]

    for script, *args in (
        [*split, "--out", str(chunks), *(str(tmp_path / name) for name in texts)],
        [*build, "--out", str(out)],
    ):
        result = subprocess.run(
            [sys.executable, str(ROOT / script), *args], env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

    written = chunks.read_text(encoding="utf-8")
    assert "Вернуть файл." in written
    keys = [json.loads(line)["chunk_key"] for line in written.splitlines()]
    assert len({key.lower() for key in keys}) == len(keys) == 2
    documents = (out / "documents" / "s1").glob("*.txt")
    assert sorted(path.read_text(encoding="utf-8") for path in documents) == sorted(texts.values())
