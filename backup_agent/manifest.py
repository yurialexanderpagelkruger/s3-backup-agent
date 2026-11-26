import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class FileEntry:
    path: str
    size: int
    sha256: str


@dataclass
class Manifest:
    backup_id: str
    agent: str
    host: str
    created_at: str
    archive_key: str
    archive_sha256: str
    archive_bytes: int
    files: list[FileEntry] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "Manifest":
        data = json.loads(raw)
        data["files"] = [FileEntry(**item) for item in data["files"]]
        return cls(**data)


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect_files(paths: list[Path], root: Path) -> list[FileEntry]:
    """Walk the configured paths and describe every regular file relative to root."""
    entries: list[FileEntry] = []
    for path in paths:
        path = path.resolve()
        if path.is_file():
            candidates = [path]
        elif path.is_dir():
            candidates = sorted(p for p in path.rglob("*") if p.is_file())
        else:
            raise FileNotFoundError(f"Path does not exist: {path}")

        for item in candidates:
            relative = item.relative_to(root.resolve()).as_posix()
            entries.append(
                FileEntry(path=relative, size=item.stat().st_size, sha256=sha256_file(item))
            )
    return entries
