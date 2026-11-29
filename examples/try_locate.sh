#!/usr/bin/env bash
# 沿街台账对照试跑：启动服务后执行本脚本
#   docker compose up -d --build
#   ./examples/try_locate.sh
set -euo pipefail

BASE="${BASE_URL:-http://127.0.0.1:8000}"

echo "== 1) 综合路线（图外进入 → 穿 L → 沿 L/M 共边折返 → 穿 M 出图）=="
curl -sS -X POST "${BASE}/locate" \
  -H "Content-Type: application/json" \
  --data-binary @examples/locate_request.json | python3 -m json.tool

echo
echo "== 2) 沿共边折返：北上 6m 再原路南下，折返另计、左右互换 =="
curl -sS -X POST "${BASE}/locate" \
  -H "Content-Type: application/json" \
  --data-binary @examples/locate_backtrack_request.json | python3 -m json.tool

echo
echo "== 3) 无效路线（所有点重合）应返回 422 并说明原因 =="
python3 - <<'PY'
import json, urllib.request, urllib.error

payload = json.load(open("examples/locate_request.json", encoding="utf-8"))
payload["route"] = {"type": "LineString", "coordinates": [[0.0, 0.0], [0.0, 0.0]]}
req = urllib.request.Request(
    "http://127.0.0.1:8000/locate",
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    urllib.request.urlopen(req)
except urllib.error.HTTPError as e:
    print("HTTP", e.code, "->", json.loads(e.read().decode("utf-8")))
PY
