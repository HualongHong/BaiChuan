#!/usr/bin/env python3
"""不落盘凭据注入运行器：凭据经 stdin 管道进入子进程环境，全程不写入磁盘。

用法：
    <产生 JSON 的管道> | python3 scripts/live_inject.py [-- 命令...]

stdin 为一行 JSON 对象，键值均为字符串（通常由远端的 Windows 凭据管理器
经 ssh 管道直接传入，本机没有任何文件环节）：
    {"FEISHU_APP_ID": "cli_...", "FEISHU_APP_SECRET": "...", ...}

未给出命令时默认执行 `python3 scripts/live_check.py`（百川侧飞书实机联调）。

保障（防御目标：磁盘持久化与跨用户可见性；同用户内存检视不在防御范围）：
- 凭据只存在于本进程与子进程内存（环境变量），不创建或修改任何文件；
- 子进程的 HOME / TMPDIR / XDG_CACHE_HOME / XDG_CONFIG_HOME / XDG_DATA_HOME
  全部重定向到私有目录，运行结束即删，任何库想写缓存/配置也只能落在那里。
  目录按平台分级：Linux 用 /dev/shm（tmpfs，只驻留内存，严格保证）；
  macOS / Windows 无 tmpfs，回退系统临时目录并即时擦除（弱保证：数据可能
  短暂经过 SSD，磨损均衡使其不可可靠清除）；`--strict` 可拒绝这种回退；
- PYTHONDONTWRITEBYTECODE=1，不产生 .pyc；
- 子进程 stdout/stderr 合并后逐行过滤，所有凭据值及其 URL 编码形态一律
  替换为 ***，防止转录/日志带走秘密；
- 任一凭据值出现在子进程 argv 里会直接拒绝启动（argv 对本机所有用户可见）；
- 含换行的凭据值会被拒绝（过滤按行进行）；
- 子进程退出码原样透传。

注意：若子命令是 pytest，请自带 `-p no:cacheprovider`（pytest 缓存写在
cwd 下，与本运行器无关）。
"""
from __future__ import annotations

import gc
import json
import os
import shutil
import subprocess
import sys
import urllib.parse

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CMD = [sys.executable, os.path.join(REPO_ROOT, "scripts", "live_check.py")]
MASK = "***"


def private_dir(strict: bool = False) -> tuple[str, bool]:
    """选私有目录，返回 (路径, 是否内存级保证)。

    Linux 用 /dev/shm（tmpfs）；其余平台回退系统临时目录（弱保证）。
    strict=True 时拒绝回退，直接退出。
    """
    if os.path.isdir("/dev/shm"):
        return os.path.join("/dev/shm", f"baichuan-live-{os.getpid()}"), True
    if strict:
        raise SystemExit("[live_inject] 本平台无 /dev/shm，--strict 拒绝回退到磁盘临时目录")
    import tempfile

    return tempfile.mkdtemp(prefix=f"baichuan-live-{os.getpid()}-"), False


def _load_secrets() -> dict[str, str]:
    # utf-8-sig：Windows PowerShell 5.1 把 $OutputEncoding=[Text.Encoding]::UTF8
    # 的 BOM 前缀写进管道首行，消费端必须容忍（文档推荐的客户端注入方式之一）
    raw = sys.stdin.buffer.read().decode("utf-8-sig")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SystemExit(f"[live_inject] stdin 不是合法 JSON: {e}")
    if not isinstance(payload, dict):
        raise SystemExit("[live_inject] stdin JSON 必须是对象")
    secrets: dict[str, str] = {}
    for k, v in payload.items():
        if not isinstance(k, str) or not k or "=" in k or "\x00" in k:
            raise SystemExit(f"[live_inject] 非法环境变量名: {k!r}")
        if not isinstance(v, str):
            raise SystemExit(f"[live_inject] {k} 的值必须是字符串")
        if "\n" in v or "\r" in v:
            raise SystemExit(f"[live_inject] {k} 的值含换行，拒绝（按行脱敏会失效）")
        secrets[k] = v
    del raw, payload
    return secrets


def _maskers(secrets: dict[str, str]) -> list[tuple[bytes, bytes]]:
    needles: set[bytes] = set()
    for v in secrets.values():
        if not v:
            continue
        needles.add(v.encode("utf-8"))
        needles.add(urllib.parse.quote(v, safe="").encode("utf-8"))
    return [(n, MASK.encode()) for n in sorted(needles, key=len, reverse=True)]


def _mask(data: bytes, maskers: list[tuple[bytes, bytes]]) -> bytes:
    for needle, repl in maskers:
        if needle in data:
            data = data.replace(needle, repl)
    return data


def main() -> int:
    argv = sys.argv[1:]
    strict = "--strict" in argv
    argv = [a for a in argv if a != "--strict"]
    if argv and argv[0] == "--":
        argv = argv[1:]
    cmd = argv or DEFAULT_CMD

    secrets = _load_secrets()
    # argv 对本机所有用户可见：凭据绝不允许出现在命令行里
    leaked = [k for k, v in secrets.items() if v and any(v in a for a in cmd)]
    if leaked:
        raise SystemExit(f"[live_inject] 凭据值出现在子进程 argv，拒绝启动: {leaked}")

    shm, in_memory = private_dir(strict)
    if not in_memory:
        print(f"[live_inject] 警告: 本平台无 /dev/shm，私有目录回退到 {shm}"
              "（弱保证，结束后立即擦除）", file=sys.stderr)
    os.makedirs(shm, mode=0o700, exist_ok=True)
    os.chmod(shm, 0o700)

    env = dict(os.environ)
    env.update(secrets)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["HOME"] = shm
    env["TMPDIR"] = shm
    env["XDG_CACHE_HOME"] = shm
    env["XDG_CONFIG_HOME"] = shm
    env["XDG_DATA_HOME"] = shm
    env["BAICHUAN_LIVE_INJECTED"] = "1"

    print(f"[live_inject] 注入 {len(secrets)} 个变量 -> {' '.join(cmd)}", file=sys.stderr)
    # 此后本进程不再需要明文，尽早释放引用
    maskers = _maskers(secrets)
    del secrets
    gc.collect()

    proc = subprocess.Popen(cmd, env=env, cwd=REPO_ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            sys.stdout.buffer.write(_mask(line, maskers))
            sys.stdout.buffer.flush()
        return proc.wait()
    finally:
        proc.stdout.close()
        shutil.rmtree(shm, ignore_errors=True)
        del env, maskers
        gc.collect()


if __name__ == "__main__":
    sys.exit(main())
