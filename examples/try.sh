#!/usr/bin/env bash
# Try the verifier API. Start the service first:
#   docker compose up --build
# or locally:
#   uvicorn app.main:app --reload --port 8000
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "== health =="
curl -sS "${BASE_URL}/health"
echo

echo "== 1) all 41 offsets should pass =="
curl -sS -X POST "${BASE_URL}/api/v1/verify" \
  -H 'Content-Type: application/json' \
  --data @"${DIR}/request_pass.json" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({k:d[k] for k in ("all_offsets_pass","offset_count","pass_count","miss_offsets_us")}, ensure_ascii=False, indent=2))'

echo "== 2) threshold: offsets -20..15 pass, 16..20 miss =="
curl -sS -X POST "${BASE_URL}/api/v1/verify" \
  -H 'Content-Type: application/json' \
  --data @"${DIR}/request_offset_threshold.json" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("pass:",d["pass_offsets_us"]); print("miss:",d["miss_offsets_us"]); print(json.dumps(d["results"][-1]["first_miss"], ensure_ascii=False, indent=2))'

echo "== 3) build-up: first miss is frame 3 / period 3 =="
curl -sS -X POST "${BASE_URL}/api/v1/verify" \
  -H 'Content-Type: application/json' \
  --data @"${DIR}/request_build_up_miss.json" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); m=d["results"][0]["first_miss"]; print(json.dumps({"frame_no":m["frame_no"],"period_no":m["period_no"],"deadline":m["deadline"],"hop1":m["hop1"],"hop2":m["hop2"],"late_by_us":m["late_by_us"]}, ensure_ascii=False, indent=2))'

echo "== 4) capture window: in-progress-at-start and crossing-end sends =="
curl -sS -X POST "${BASE_URL}/api/v1/verify" \
  -H 'Content-Type: application/json' \
  --data @"${DIR}/request_window_capture.json" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); w=d["window"]; print("hop",w["hop"],"window_us",[w["start_us"],w["end_us"]],"count",w["count"]); [print(e["frame_no"],e["frame_id"],"enqueue_period_no",e["period_no"],"local",e["start_local_us"],"->",e["finish_local_us"]) for e in w["transmissions"]]'

echo "== 5) far future: 100 million periods, constant-time cycle jump =="
time curl -sS -X POST "${BASE_URL}/verify" \
  -H 'Content-Type: application/json' \
  --data @"${DIR}/request_window_far_future.json" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); w=d["window"]; print("count",w["count"]); [print(e["frame_id"],"enqueue_period_no",e["period_no"],"local",e["start_local_us"],"->",e["finish_local_us"]) for e in w["transmissions"]]'

echo "== 6) failed verification with a window: original report only =="
curl -sS -X POST "${BASE_URL}/api/v1/verify" \
  -H 'Content-Type: application/json' \
  --data '{
    "period_us": 1000, "deadline_us": 300, "clock_offset_us": 0,
    "hop1_gate": { "open_us": 0, "close_us": 400 },
    "hop2_gate": { "open_us": 0, "close_us": 150 },
    "frames": [{ "id": "cam-trigger", "enqueue_offset_us": 0, "hop1_tx_us": 100, "hop2_tx_us": 100 }],
    "window": { "hop": 1, "start_us": 0, "end_us": 2000 }
  }' \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); m=d["results"][0]["first_miss"]; print("all_offsets_pass:",d["all_offsets_pass"],"| window key present:","window" in d,"| first_miss:",m["frame_no"],"period",m["period_no"])'
