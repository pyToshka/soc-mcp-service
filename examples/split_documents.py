import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import get_args

from soc_mcp import Source

PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


def pieces(text: str, limit: int, doc_id: str) -> list[str]:
    result = []
    paragraphs = filter(None, (paragraph.strip() for paragraph in PARAGRAPH_BREAK.split(text)))
    for number, paragraph in enumerate(paragraphs, 1):
        if len(paragraph) > limit:
            message = "{}: paragraph {} has {} characters and is cut into pieces of {}"
            print(message.format(doc_id, number, len(paragraph), limit), file=sys.stderr)
        result += [paragraph[i : i + limit] for i in range(0, len(paragraph), limit)]
    return result


def chunks(text: str, limit: int, doc_id: str) -> list[str]:
    result: list[str] = []
    for piece in pieces(text, limit, doc_id):
        if result and len(result[-1]) + 2 + len(piece) <= limit:
            result[-1] += "\n\n" + piece
        else:
            result.append(piece)
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Split text files into paragraph chunks and write them as a chunk file."
    )
    parser.add_argument("--source", choices=get_args(Source), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--max-chars", type=int, default=2000)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args(argv)
    if args.max_chars < 1:
        parser.error("--max-chars must be at least 1, not {}".format(args.max_chars))

    files = [(path, Path(os.path.abspath(path))) for path in args.files]
    base = Path(os.path.commonpath([absolute.parent for _, absolute in files]))
    home = Path.home()
    if base == base.parent:
        parser.error(
            "the files share no folder but {}, so doc_id would be the absolute path; "
            "run the script once per folder and join the outputs with cat".format(base)
        )
    below_base = {
        folder for _, absolute in files for folder in absolute.parents if base in folder.parents
    }
    if home.exists() and any(
        os.path.exists(folder) and folder.samefile(home) for folder in below_base
    ):
        parser.error(
            "the files share only {}, which holds your home folder, so doc_id would carry it; "
            "run the script once per folder and join the outputs with cat".format(base)
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as out:
        for path, absolute in files:
            doc_id = absolute.relative_to(base).as_posix()
            prefix = hashlib.sha256(doc_id.encode()).hexdigest()[:12]
            content = path.read_text(encoding="utf-8")
            for number, text in enumerate(chunks(content, args.max_chars, doc_id)):
                row = {
                    "chunk_key": "{}-{}-{:04d}".format(args.source, prefix, number),
                    "doc_id": doc_id,
                    "source": args.source,
                    "version": args.version,
                    "text": text,
                    "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                }
                out.write(json.dumps(row, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
