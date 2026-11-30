"""Fail closed when private runtime state is about to enter the public repository."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple


class Issue(NamedTuple):
    path: str
    kind: str
    message: str


PRIVATE_ROOTS = {
    ".tmp-tests",
    ".venv",
    ".work",
    "backups",
    "data",
    "deliveries",
    "integrations",
}
PRIVATE_ROOT_FILES = {
    "AGENTS.md",
    "CHANGELOG.md",
    "CURRENT_STATUS.md",
    "DECISIONS.md",
    "KNOWN_ISSUES.md",
    "NEXT_CHAT_PROMPT.md",
    "NEXT_TASK.md",
    "PROJECT_HANDOFF.md",
    "VALIDATION.md",
    "settings.json",
}
PRIVATE_SUFFIXES = {".bak", ".db", ".log", ".onnx", ".sqlite", ".sqlite3"}
TEXT_SUFFIXES = {
    ".cmd",
    ".css",
    ".html",
    ".js",
    ".json",
    ".md",
    ".mjs",
    ".ps1",
    ".py",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
}
SECRET_PATTERNS = (
    re.compile(r"gh[oprsu]_[A-Za-z0-9_]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{40,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{24,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{24,}", re.IGNORECASE),
)


def _private_reason(path: str) -> str | None:
    normalized = path.replace("\\", "/").lstrip("./")
    parts = normalized.split("/")
    if not normalized or ".." in parts:
        return "invalid tracked path"
    if parts[0] in PRIVATE_ROOTS:
        return f"private runtime directory: {parts[0]}"
    if normalized in PRIVATE_ROOT_FILES:
        return "private local project file"
    if parts[0] == "docs" and (len(parts) < 2 or parts[1] != "public"):
        return "internal project report"
    if Path(normalized).suffix.lower() in PRIVATE_SUFFIXES:
        return "runtime, backup, database, model, or log file"
    if Path(normalized).name.startswith(".env") and Path(normalized).name not in {
        ".env.example",
    }:
        return "environment secrets file"
    return None


def audit_paths(root: Path, tracked: list[str]) -> list[Issue]:
    root = Path(root)
    issues: list[Issue] = []
    for value in tracked:
        normalized = value.replace("\\", "/").lstrip("./")
        reason = _private_reason(normalized)
        if reason:
            issues.append(Issue(normalized, "private_path", reason))
            continue
        candidate = root / normalized
        if not candidate.is_file() or candidate.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if any(pattern.search(text) for pattern in SECRET_PATTERNS):
            issues.append(Issue(normalized, "secret", "credential-like value"))
    return issues


def tracked_paths(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True
    )
    return [part.decode("utf-8") for part in result.stdout.split(b"\0") if part]


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    try:
        tracked = tracked_paths(root)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"public audit could not read tracked files: {error}", file=sys.stderr)
        return 2
    issues = audit_paths(root, tracked)
    for issue in issues:
        print(f"{issue.kind}: {issue.path}: {issue.message}", file=sys.stderr)
    if issues:
        print(f"public audit failed with {len(issues)} issue(s)", file=sys.stderr)
        return 1
    print(f"public audit passed for {len(tracked)} tracked file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
