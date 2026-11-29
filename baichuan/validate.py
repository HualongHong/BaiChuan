"""条目校验 CLI：python -m baichuan.validate [path ...]（默认 knowledge/ 与 candidates/）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import domains, load_config
from .paths import Layout, find_root
from .schema import validate_entry_file


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="baichuan.validate", description="校验 kb-v1 知识条目")
    ap.add_argument("paths", nargs="*", default=["knowledge", "candidates"],
                    help="待校验的文件或目录（相对仓库根）")
    ap.add_argument("--root", default=None, help="仓库根（默认向上查找 kb-config.yaml）")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else find_root()
    lay = Layout(root)
    cfg = load_config(root)
    known = set(domains(cfg))

    files: list[Path] = []
    for item in args.paths:
        p = (lay.runtime / item).resolve()
        if p.is_dir():
            files.extend(sorted(p.rglob("*.md")))
        elif p.is_file():
            files.append(p)
        else:
            print(f"[跳过] 路径不存在: {item}", file=sys.stderr)

    bad = 0
    for f in files:
        errs = validate_entry_file(f, known)
        rel = f.relative_to(lay.runtime) if f.is_relative_to(lay.runtime) else f
        if errs:
            bad += 1
            print(f"[FAIL] {rel}")
            for e in errs:
                print(f"    - {e}")
        else:
            print(f"[ OK ] {rel}")
    print(f"\n共 {len(files)} 个条目，失败 {bad} 个。")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
