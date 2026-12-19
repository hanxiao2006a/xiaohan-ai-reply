#!/bin/bash
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv 2>/dev/null || true
fi
if [ -x .venv/bin/python ]; then
  .venv/bin/pip install -q -r requirements.txt 2>/dev/null || true
  PY=.venv/bin/python
else
  PY=python3
fi
echo "启动晓寒AI回复系统… 浏览器打开 http://127.0.0.1:8765/"
open http://127.0.0.1:8765/ 2>/dev/null || true
$PY app.py --port 8765
