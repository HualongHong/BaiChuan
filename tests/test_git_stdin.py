"""BUG-001 回归守卫：git 子进程必须统一走 gitutil.run_git（stdin 断开 + 超时）。"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

import baichuan
from baichuan.gitutil import run_git

PKG = Path(baichuan.__file__).parent


def _is_subprocess_call(func: ast.expr) -> bool:
    return (isinstance(func, ast.Attribute) and func.attr in ("run", "Popen")
            and isinstance(func.value, ast.Name) and func.value.id == "subprocess")


def _argv_starts_with_git(call: ast.Call) -> bool:
    """subprocess.run(["git", ...], ...) 形态（argv 首元素为 "git" 字面量）。"""
    if not call.args:
        return False
    first = call.args[0]
    if isinstance(first, ast.List) and first.elts:
        head = first.elts[0]
        return isinstance(head, ast.Constant) and head.value == "git"
    return False


def test_git_subprocess_only_in_gitutil():
    """baichuan/ 下凡是 argv[0]=="git" 的 subprocess 调用只允许出现在 gitutil.py。

    gitutil.run_git 是唯一入口（stdin=DEVNULL + timeout），散点调用曾导致
    MCP 服务端内 git 继承 JSON-RPC 管道而挂死（BUG-001）。
    """
    offenders = []
    for path in sorted(PKG.rglob("*.py")):
        if path.name == "gitutil.py":
            continue  # run_git 是唯一入口，其内部实现不参与本守卫
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_subprocess_call(node.func) \
                    and _argv_starts_with_git(node):
                offenders.append(f"{path.relative_to(PKG)}:{node.lineno}")
    assert not offenders, f"git 子进程绕过了 gitutil.run_git: {offenders}"


def test_run_git_disconnects_stdin_and_times_out(monkeypatch):
    r = run_git(["version"])
    assert r.returncode == 0 and "git version" in r.stdout
    with pytest.raises(RuntimeError, match="失败"):
        run_git(["rev-parse", "--verify", "nonexistent-ref-for-test"])

    def _hang(*a, **k):
        raise subprocess.TimeoutExpired(cmd="git", timeout=k.get("timeout"))

    monkeypatch.setattr(subprocess, "run", _hang)
    with pytest.raises(RuntimeError, match="超时"):
        run_git(["status"])
