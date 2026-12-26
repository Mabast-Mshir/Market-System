#!/usr/bin/env bash
# Run the whole API suite as parallel pytest processes, each with its own database.
#   bash scripts/test-api.sh [shards]     (default: one per CPU, at most 4)
# Every test file runs exactly once; exits 1 if any shard fails or the files do not add up.
set -euo pipefail
cd "$(dirname "$0")/../api"

SHARDS="${1:-$(nproc)}"
[ "$SHARDS" -gt 4 ] && SHARDS=4
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
export OUT SHARDS

# Largest file first onto the lightest shard (tests/.weights: "seconds file", else file size).
python3 - <<'PY'
import os, pathlib
files = sorted(pathlib.Path("tests").glob("**/test_*.py"))
known = {}
w = pathlib.Path("tests/.weights")
if w.exists():
    for line in w.read_text().splitlines():
        seconds, name = line.split()
        known[name] = float(seconds)
weight = {f: known.get(str(f), f.stat().st_size / 1500) for f in files}
n = int(os.environ["SHARDS"])
loads, shards = [0.0] * n, [[] for _ in range(n)]
for f in sorted(files, key=lambda f: -weight[f]):
    i = loads.index(min(loads))
    loads[i] += weight[f]
    shards[i].append(str(f))
assert sum(map(len, shards)) == len(files)
for i, names in enumerate(shards):
    pathlib.Path(os.environ["OUT"], f"files{i}").write_text("\n".join(names))
PY

pids=()
for i in $(seq 0 $((SHARDS - 1))); do
  mapfile -t files < "$OUT/files$i"
  uv run --no-sync pytest -q -p no:cacheprovider --junitxml="$OUT/r$i.xml" "${files[@]}" >"$OUT/log$i" 2>&1 &
  pids+=($!)
done
status=0
for i in "${!pids[@]}"; do
  if ! wait "${pids[$i]}"; then
    status=1
    echo "=== shard $i FAILED ==="
    tail -n 80 "$OUT/log$i"
  fi
done

python3 - <<'PY'
import glob, os, xml.etree.ElementTree as ET
t = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
reports = glob.glob(os.environ["OUT"] + "/r*.xml")
for r in reports:
    suite = next(ET.parse(r).iter("testsuite"))
    for k in t:
        t[k] += int(suite.get(k, 0))
print(f"API: {t['tests'] - t['failures'] - t['errors'] - t['skipped']} passed, "
      f"{t['skipped']} skipped, {t['failures']} failed, {t['errors']} errors "
      f"({len(reports)}/{os.environ['SHARDS']} shards reported)")
raise SystemExit(len(reports) != int(os.environ["SHARDS"]))
PY
[ "$status" -eq 0 ]
