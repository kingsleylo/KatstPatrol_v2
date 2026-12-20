#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || python3 -m venv .venv
if ! .venv/bin/python -c "import fastapi, uvicorn, websockets, numpy, cv2, PIL, httpx, laspy, trimesh, openpyxl, reportlab" >/dev/null 2>&1; then
    .venv/bin/python -m pip install -r requirements.txt
fi
exec .venv/bin/python run.py "$@"