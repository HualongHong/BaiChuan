#!/usr/bin/env bash
# 百川（Baichuan）依赖引导：无 pip 时经 get-pip.py 安装；venv 优先，--user 回退。
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"

if ! "$PY" -m pip --version >/dev/null 2>&1; then
  echo "[bootstrap] 未找到 pip，经 get-pip.py 引导..."
  curl -sSL https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py
  "$PY" /tmp/get-pip.py --user --break-system-packages 2>/dev/null \
    || "$PY" /tmp/get-pip.py --user \
    || "$PY" /tmp/get-pip.py
fi

if "$PY" -m venv .venv >/dev/null 2>&1; then
  echo "[bootstrap] 使用虚拟环境 .venv"
  ./.venv/bin/pip install -q -r requirements.txt
  echo "[bootstrap] 完成。运行示例：./.venv/bin/python -m pytest tests/"
else
  echo "[bootstrap] venv 不可用，回退 --user 安装"
  "$PY" -m pip install --user -q --break-system-packages -r requirements.txt \
    || "$PY" -m pip install --user -q -r requirements.txt
  echo "[bootstrap] 完成。运行示例：$PY -m pytest tests/"
fi
