"""真调全部契约用例，冻结/校验 golden 基线。

用法：
  python3 -m baichuan.contract.dump_golden            # 再生并 diff cases/golden.json
  python3 -m baichuan.contract.dump_golden --freeze   # 首次冻结 golden.json
  python3 -m baichuan.contract.dump_golden --stdout   # 只打印基线（JSON）

退出码：0 = 无漂移；1 = 漂移或错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from baichuan.contract import CASES_DIR, load_golden
from baichuan.contract.fixtures import run_cases

GOLDEN = CASES_DIR / "golden.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--freeze", action="store_true", help="写冻结文件 golden.json（首次）")
    ap.add_argument("--stdout", action="store_true", help="基线打印到 stdout")
    args = ap.parse_args(argv)

    data = run_cases()
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    if args.stdout:
        sys.stdout.write(text)
        return 0

    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    if args.freeze or not GOLDEN.exists():
        GOLDEN.write_text(text, encoding="utf-8")
        print("frozen ->", GOLDEN)
    if load_golden() != data:
        print("DRIFT: 用例响应与 golden 基线不一致，请 review 后 --freeze", file=sys.stderr)
        return 1
    print("cases:", len(data["cases"]), "no drift")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
