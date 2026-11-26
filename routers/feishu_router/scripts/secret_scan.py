#!/usr/bin/env python3
"""仓库密钥扫描（CI 与发布前门禁共用）。

用法：
    python scripts/secret_scan.py [仓库根目录]

扫描 git 已跟踪文件（无 git 时扫描工作区文件，跳过 .git/.venv/缓存目录），
命中疑似密钥模式即以非零码退出。占位符（<...>、xxx、REDACTED、example 等）不计命中。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

#: 单行必须整体匹配的强特征模式（占位符长度不足，不会误报）
HARD_PATTERNS = [
    ("feishu-base-token", re.compile(r"\bbascn[A-Za-z0-9]{16,}\b")),
    ("feishu-app-id", re.compile(r"\bcli_[A-Za-z0-9]{12,}\b")),
    ("feishu-tenant-token", re.compile(r"\bt-[A-Za-z0-9_-]{20,}\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

#: 形如 key = "value" 的疑似明文赋值
ASSIGN_PATTERN = re.compile(
    r"(?i)\b(app_secret|api[_-]?key|access[_-]?key|secret[_-]?key|password|passwd)"
    r"\s*[:=]\s*([\"\x27\s]{8,}[\"\x27])"
)

#: 占位符特征：命中这些即视为示例值，不算密钥
PLACEHOLDER = re.compile(
    r"(?i)(<[^>]*>|\{[^}]*\}|x{3,}|\.\.\.|…|redact|placeholder|example|your[-_ ]?|changeme|dummy|xxxx)"
)

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules"}
SKIP_SUFFIX = {".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".png", ".jpg", ".jpeg", ".gif", ".zip"}


def _tracked_files(root: Path) -> list[Path]:
    """优先用 git ls-files 拿到已跟踪文件；失败则退回遍历工作区。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if out.returncode == 0 and out.stdout.strip():
            return [root / p for p in out.stdout.split("\0") if p]
    except Exception:
        pass
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() in SKIP_SUFFIX:
            continue
        files.append(path)
    return files


def scan_file(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith("//"):
            continue
        for name, pattern in HARD_PATTERNS:
            if pattern.search(line):
                hits.append("%s:%d  [%s] %s" % (path, lineno, name, stripped[:120]))
        match = ASSIGN_PATTERN.search(line)
        if match:
            value = match.group(2)
            if not PLACEHOLDER.search(value):
                hits.append("%s:%d  [assigned-secret] %s" % (path, lineno, stripped[:120]))
    return hits


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path(__file__).resolve().parents[1]
    if not root.is_dir():
        print("secret-scan: 不是目录：%s" % root, file=sys.stderr)
        return 2
    hits: list[str] = []
    scanned = 0
    for path in _tracked_files(root):
        if not path.is_file():
            continue
        scanned += 1
        hits.extend(scan_file(path))
    if hits:
        print("secret-scan: 命中 %d 处疑似密钥：" % len(hits), file=sys.stderr)
        for hit in hits:
            print("  " + hit, file=sys.stderr)
        return 1
    print("secret-scan: 已扫描 %d 个文件，未命中任何密钥模式。" % scanned)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
