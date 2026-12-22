import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PROJECT = (
    "main.py",
    "pyproject.toml",
    ".python-version",
    "uv.lock",
    "cdk.json",
    "infra",
    "scripts",
    "examples",
    "soc_mcp",
)
REGION = "us-east-1"
ACCOUNT = "111122223333"
SNAPSHOT_ID = "2026-12-19"
MANIFEST = {
    "snapshot_id": SNAPSHOT_ID,
    "chunk_count": 3,
    "source_counts": {"wazuh-docs": 1, "mitre": 1, "misp": 0, "playbook": 1},
    "chunks_sha256": "a" * 64,
}
QUERY = "revert sshd_config after an unexpected change"


def copy_project(target: Path) -> Path:
    target.mkdir()
    for name in PROJECT:
        source = ROOT / name
        if source.is_dir():
            shutil.copytree(source, target / name, ignore=shutil.ignore_patterns("__pycache__"))
        elif source.exists():
            shutil.copy(source, target / name)
    return target
