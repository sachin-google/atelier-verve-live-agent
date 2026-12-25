#!/usr/bin/env python3
"""CI hygiene scanner for public-repository safety and structured-logging discipline.

Checks tracked/workspace source files (excluding virtualenvs, build artifacts,
and gitignored local state) for:
- Hardcoded API keys, OAuth/GitHub tokens, and PEM private keys
- Non-public / internal endpoints and shortlinks
- Unstructured ``print()`` calls inside ``app/`` (via Python AST inspection)
- Accidentally present secret files (e.g., ``.env`` or ``*.tfstate`` when tracked)
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".terraform",
        ".data",
        ".adk",
        "eval_results",
        "dist",
        "build",
    }
)

_SKIP_SUFFIXES: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".ico",
        ".wav",
        ".mp3",
        ".mp4",
        ".pyc",
        ".pyo",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".lock",
    }
)

_SKIP_FILENAMES: frozenset[str] = frozenset(
    {
        ".env",
        "terraform.tfvars",
        "terraform.tfstate",
        "terraform.tfstate.backup",
        ".terraform.lock.hcl",
    }
)

_SELF_REL = "scripts/check_public_hygiene.py"
_REGEX_DEFINITION_ALLOWLIST: frozenset[str] = frozenset(
    {
        _SELF_REL,
        "app/observability/pii.py",
    }
)

_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("google_oauth_token", re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "private_key_block",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"),
    ),
)

_INTERNAL_URL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("internal_tld", re.compile(r"\b[a-z0-9-]+\.internal\b", re.IGNORECASE)),
    (
        "nonprod_api_endpoint",
        re.compile(
            r"\b(?:staging|sandbox|preprod)-[a-z0-9.-]+\.googleapis\.com\b",
            re.IGNORECASE,
        ),
    ),
    (
        "corp_subdomain",
        re.compile(r"\bcorp\.[a-z0-9-]+\.(?:com|net|org)\b", re.IGNORECASE),
    ),
    (
        "internal_shortlink",
        re.compile(r"(?<![A-Za-z0-9_./:-])go/[A-Za-z0-9][A-Za-z0-9_-]*"),
    ),
)

_FORBIDDEN_TRACKED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|/)\.env$"),
    re.compile(r"\.tfstate(\..+)?$"),
    re.compile(r"\.tfvars$"),
    re.compile(r"\.(pem|key)$"),
)


def _iter_candidate_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            if name in _SKIP_FILENAMES:
                continue
            if name.endswith((".tfstate", ".tfvars")) or ".tfstate." in name:
                continue
            path = base / name
            if path.suffix.lower() in _SKIP_SUFFIXES:
                continue
            if path.is_file():
                files.append(path)
    return files


def _check_print_calls(path: Path, rel: str, text: str) -> list[str]:
    findings: list[str] = []
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return [f"{rel}:{exc.lineno or 1}: syntax_error: {exc.msg}"]
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
        ):
            findings.append(
                f"{rel}:{node.lineno}: unstructured_print: use structlog get_logger() instead of print()"
            )
    return findings


def _check_tracked_files(root: Path) -> list[str]:
    if not (root / ".git").exists():
        return []
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    findings: list[str] = []
    for line in result.stdout.splitlines():
        rel = line.strip()
        if not rel or rel.endswith(".example"):
            continue
        for pat in _FORBIDDEN_TRACKED_PATTERNS:
            if pat.search(rel):
                findings.append(f"{rel}: forbidden_tracked_file")
                break
    return findings


def _check_lockfile_urls(root: Path) -> list[str]:
    """Ensures ``uv.lock`` references only public PyPI hosts (no private mirrors)."""
    lock_path = root / "uv.lock"
    if not lock_path.is_file():
        return []
    allowed_prefixes = ("https://pypi.org/", "https://files.pythonhosted.org/")
    url_re = re.compile(r'https?://[^\s"\']+')
    bad_hosts: set[str] = set()
    for match in url_re.finditer(lock_path.read_text(encoding="utf-8")):
        url = match.group(0)
        if not url.startswith(allowed_prefixes):
            host = url.split("/", 3)[:3]
            bad_hosts.add("/".join(host))
    return [f"uv.lock: non_public_package_index: {host}" for host in sorted(bad_hosts)]


def scan_repository(root: Path = REPO_ROOT) -> tuple[int, list[str]]:
    """Scans ``root`` and returns ``(scanned_file_count, findings)``."""
    findings = _check_tracked_files(root)
    findings.extend(_check_lockfile_urls(root))
    files = _iter_candidate_files(root)

    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        if rel.startswith("app/") and path.suffix == ".py":
            findings.extend(_check_print_calls(path, rel, text))

        if rel == _SELF_REL:
            continue

        lines = text.splitlines()
        for lineno, line in enumerate(lines, start=1):
            if rel not in _REGEX_DEFINITION_ALLOWLIST:
                for rule_name, pattern in _SECRET_RULES:
                    if pattern.search(line):
                        findings.append(f"{rel}:{lineno}: {rule_name}")
            for rule_name, pattern in _INTERNAL_URL_RULES:
                if pattern.search(line):
                    findings.append(f"{rel}:{lineno}: {rule_name}")

    return len(files), findings


def main() -> int:
    count, findings = scan_repository()
    if findings:
        sys.stderr.write(f"Public hygiene check FAILED ({len(findings)} finding(s)):\n")
        for item in findings:
            sys.stderr.write(f"  - {item}\n")
        return 1
    sys.stdout.write(f"OK: public hygiene check passed across {count} files.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
