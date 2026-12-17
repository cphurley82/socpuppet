#!/usr/bin/env bash
# SIL Kit's part of the blade spike (milestone M40), on its own: the cost
# of a step kept in step, in each configuration worth trying, and a free
# round trip by size. Appends JSON lines to spikes/blade/results/.
#
#   spikes/blade/silkit/run.sh SILKIT_INSTALL BENCH
#
# SILKIT_INSTALL is a SIL Kit install (README.md says how to make one),
# BENCH the silkit_bench program built from silkit_bench.cpp.
set -euo pipefail
silkit="$1"
bench="$2"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
results="$here/../results/silkit-steps.jsonl"
cores=(0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16)
steps() {
  uv run python "$here/steps.py" --bench "$bench" --silkit "$silkit" \
    --participants 2 3 5 9 17 --work 0 100 1000 "$@" | tee -a "$results"
}
tcp=$'Middleware:\n  EnableDomainSockets: false\n  TcpQuickAck: true\n'
aggregated=$'Experimental:\n  TimeSynchronization:\n    EnableMessageAggregation: On\n'

steps --label default
steps --label default --pin "${cores[@]}"
steps --label default --async
steps --label default --async --pin "${cores[@]}"
steps --label tcp-quickack --async --pin "${cores[@]}" --config "$tcp"
steps --label aggregation-on --async --pin "${cores[@]}" --config "$aggregated"
steps --label aggregation-on --pin "${cores[@]}" --config "$aggregated"

# Free-running round trips, as the first benchmark had them, then pinned.
export LD_LIBRARY_PATH="$silkit/lib"
"$silkit/bin/sil-kit-registry" --listen-uri silkit://localhost:8512 \
  > /dev/null 2>&1 &
registry=$!
sleep 0.5
for pin in "" "taskset -c 0" ; do
  for bytes in 64 4096 65536 1048576; do
    $pin "$bench" pong silkit://localhost:8512 > /dev/null 2>&1 &
    pong=$!
    line="$(${pin/0/4} "$bench" ping silkit://localhost:8512 5000 "$bytes")"
    wait "$pong" || true
    printf '{"label": "round-trip", "pinned": %s, "result": "%s"}\n' \
      "$([[ -n "$pin" ]] && echo true || echo false)" "$line" |
      tee -a "$here/../results/silkit-round-trip.jsonl"
  done
done
kill "$registry"
