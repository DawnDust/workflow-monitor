"""Runtime build identity for source checkouts and frozen distributions."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

BUILD_INPUT_PATHS = (
    "project_hooks", "scripts", "tests", ".github/workflows", ".githooks",
    "requirements-dev.txt", "requirements-docs.txt", "mkdocs.yml",
    ".coveragerc", ".gitattributes", ".gitignore",
    "maintenance/PHYSICS_RESEARCH_ROADMAP.md",
    "maintenance/RESEARCH_UNDERSTANDING_GUIDE.md", "TEST_BUILD_NOTES.md",
)
# Compatibility import for callers that use the old public constant.
SOFTWARE_SOURCE_PATHS = BUILD_INPUT_PATHS


def _git(root: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args], cwd=root, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def _untracked_paths(root: Path) -> list[str]:
    try:
        completed = subprocess.run(
            [
                "git", "ls-files", "--others", "--exclude-standard", "-z", "--",
                *BUILD_INPUT_PATHS,
            ],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return [
        raw_path.decode("utf-8", errors="surrogateescape")
        for raw_path in completed.stdout.split(b"\0")
        if raw_path
    ]


def _untracked_digests(root: Path, untracked_paths: list[str] | None = None) -> list[str]:
    paths = _untracked_paths(root) if untracked_paths is None else untracked_paths
    values: list[str] = []
    for relative in paths:
        path = root / relative
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "non-file"
        except OSError:
            digest = "unreadable"
        values.append(f"{relative}\0{digest}")
    return sorted(values)


_BINARY_EXTENSIONS = frozenset({
    ".png", ".ico", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".cur", ".icns",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".pdf", ".zip", ".gz", ".bz2", ".xz", ".7z", ".tar",
    ".exe", ".dll", ".pyd", ".so", ".dylib", ".whl", ".pyc", ".pyo",
    ".sqlite", ".sqlite3", ".db", ".bin", ".dat",
})


def _normalize_build_input_bytes(relative: str, content: bytes) -> bytes:
    """Normalize CRLF -> LF for UTF-8 text build inputs while keeping binaries raw."""
    if Path(relative).suffix.lower() in _BINARY_EXTENSIONS:
        return content
    if b"\x00" in content or b"\r\n" not in content:
        return content
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return content
    return content.replace(b"\r\n", b"\n")


def _build_input_fingerprint(
    root: Path,
    untracked_paths: list[str] | None = None,
    *,
    normalize_eol: bool = True,
) -> str:
    """Hash build-input paths by content, independently of the current commit."""
    tracked = _git(root, "ls-files", "-z", "--", *BUILD_INPUT_PATHS)
    relative_paths = set(tracked.split("\0")) if tracked is not None else set()
    relative_paths.discard("")
    relative_paths.update(_untracked_paths(root) if untracked_paths is None else untracked_paths)
    digest = hashlib.sha256()
    for relative in sorted(relative_paths):
        path = root / relative
        digest.update(relative.encode("utf-8", errors="surrogateescape") + b"\0")
        try:
            if path.is_file():
                content = path.read_bytes()
                if normalize_eol:
                    content = _normalize_build_input_bytes(relative, content)
            else:
                content = b"<missing>"
        except OSError:
            content = b"<unreadable>"
        digest.update(hashlib.sha256(content).digest())
    return digest.hexdigest()


def repository_source_identity(root: Path, *, include_legacy: bool = False) -> dict:
    """Fingerprint the current Git worktree, including untracked file contents."""
    root = root.resolve()
    commit = _git(root, "rev-parse", "HEAD")
    status = _git(
        root, "status", "--porcelain=v1", "--untracked-files=all", "--",
        *BUILD_INPUT_PATHS,
    )
    untracked_paths = _untracked_paths(root)
    build_inputs = _build_input_fingerprint(root, untracked_paths)
    result = {
        "source_commit": commit,
        "build_input_fingerprint": build_inputs,
        "source_tree": build_inputs,
        "source_tree_algorithm": "build-input-content-v4",
        "dirty": bool(status),
    }
    if include_legacy:
        diff = _git(root, "diff", "--binary", "HEAD", "--", *BUILD_INPUT_PATHS) or ""
        legacy_material = f"{commit or 'unknown'}\n{status or ''}\n{diff}"
        legacy_tree = hashlib.sha256(legacy_material.encode("utf-8")).hexdigest()
        material = legacy_material + "\nuntracked-content-v2\n" + "\n".join(
            _untracked_digests(root, untracked_paths)
        )
        result["legacy_source_tree"] = legacy_tree
        result["worktree_v2_source_tree"] = hashlib.sha256(
            material.encode("utf-8", errors="surrogateescape")
        ).hexdigest()
    return result


def exe_matches_repository(root: Path, identity: dict | None = None) -> bool | None:
    """Compare an embedded EXE source snapshot with a software source checkout."""
    tracked_source = _git(root, "ls-files", "--error-unmatch", "project_hooks/__init__.py")
    if tracked_source is None:
        return None
    executable = identity or build_identity()
    expected = executable.get("build_input_fingerprint") or executable.get("source_tree")
    if not expected:
        return None
    algorithm = executable.get("source_tree_algorithm")
    if algorithm == "build-input-content-v4" or (
        algorithm is None and executable.get("build_input_fingerprint")
    ):
        actual = _build_input_fingerprint(root.resolve(), normalize_eol=True)
    elif algorithm == "build-input-content-v3":
        actual = _build_input_fingerprint(root.resolve(), normalize_eol=False)
    else:
        repository = repository_source_identity(root, include_legacy=True)
        if algorithm == "git-worktree-v2":
            actual = repository["worktree_v2_source_tree"]
        else:
            actual = repository["legacy_source_tree"]
    return str(expected) == str(actual)


def _embedded_path() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))
    return base / "build-info.json"


@lru_cache(maxsize=1)
def build_identity() -> dict:
    path = _embedded_path()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if value.get("build_id"):
            return value
    except (OSError, ValueError):
        pass
    root = Path(__file__).resolve().parents[3]
    repository = repository_source_identity(root)
    tree = repository["source_tree"]
    return {
        "build_id": f"source-{tree[:12]}",
        "source_commit": repository["source_commit"],
        "build_input_fingerprint": repository["build_input_fingerprint"],
        "source_tree": tree,
        "source_tree_algorithm": repository["source_tree_algorithm"],
        "built_at": None,
        "dirty": repository["dirty"],
        "mode": "source",
        "channel": "source",
    }


def display_version(application_version: str, identity: dict | None = None) -> str:
    """Return a human-readable label without changing the executable filename."""
    identity = identity or build_identity()
    channel = identity.get("channel") or (
        "source" if identity.get("mode") == "source" else "stable"
    )
    if channel not in {"test", "source"}:
        return application_version
    build_id = str(identity.get("build_id") or "unknown")[:8]
    built_at = str(identity.get("built_at") or "")
    date = built_at[:10].replace("-", "") if len(built_at) >= 10 else "undated"
    return f"{application_version}-{channel}.{date}.{build_id}"


def build_warning(
    project_build_id: str | None,
    project_build_input_fingerprint: str | None = None,
) -> str | None:
    current = build_identity()["build_id"]
    if project_build_id and project_build_id != current:
        current_inputs = build_identity().get("build_input_fingerprint")
        if project_build_input_fingerprint and project_build_input_fingerprint == current_inputs:
            return f"等价源码的不同构建：当前 {current}，项目记录 {project_build_id}"
        return f"同一版本检测到不同构建：当前 {current}，项目记录 {project_build_id}"
    return None
