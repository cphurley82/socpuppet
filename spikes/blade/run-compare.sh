#!/usr/bin/env bash
# The blade spike's second round (milestone M40): SIL Kit beside the
# socket in every scene the report has, and SoCs placed onto a budget of
# cores. Run it on a quiet machine; it appends to spikes/blade/results/
# under files named compare-*, and takes about five minutes on a machine
# of 24 cores (ten at most).
#
#   BLADE_PROGRAM=build/blade/spikes/blade/blade_spike \
#   BLADE_SILKIT_DIR=/path/to/silkit/install \
#     spikes/blade/run-compare.sh
#
# BLADE_PROGRAM must be built with SIL Kit (-DBLADE_SILKIT_DIR). The
# machine's first BLADE_FAST_CORES cores (8) are taken to be its fast ones
# (performance cores): every process's kernel goes on one of them, and its
# other threads on the cores after. BLADE_CLIENT_USER (boinc) is the user
# whose background processes the record of the machine's condition looks
# at. For a smoke test that writes elsewhere:
#
#   BLADE_RESULTS=/tmp/smoke BLADE_REPEATS=1 BLADE_SCALE=10 ...
#
# divides every scene's rounds by BLADE_SCALE and runs it once.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
program="${BLADE_PROGRAM:-build/blade/spikes/blade/blade_spike}"
silkit="${BLADE_SILKIT_DIR:?set BLADE_SILKIT_DIR to a SIL Kit install}"
results="${BLADE_RESULTS:-$here/results}"
repeats="${BLADE_REPEATS:-3}"
scale="${BLADE_SCALE:-1}"
fast="${BLADE_FAST_CORES:-8}"
client_user="${BLADE_CLIENT_USER:-boinc}"
python="$(uv run python -c 'import sys; print(sys.executable)')"
mkdir -p "$results"
failures=0
began=$SECONDS

# How many cores' worth of time the machine spent busy over one second.
busy_cores() {
  local a b
  a="$(head -1 /proc/stat | cut -d' ' -f3-)"
  sleep 1
  b="$(head -1 /proc/stat | cut -d' ' -f3-)"
  "$python" -c "
import os, sys
a, b = [list(map(int, x.split())) for x in sys.argv[1:3]]
d = [y - x for x, y in zip(a, b)]
idle = d[3] + d[4]
print(round((sum(d[:8]) - idle) / max(sum(d[:8]), 1) * os.cpu_count(), 2))
" "$a" "$b"
}

# 🩺 One line on the machine's condition: the load average, the
# background client's processes by state (T is stopped), and how busy the
# cores were for a second.
condition() {  # condition <when>
  local client="no such user" busy
  if id -u "$client_user" >/dev/null 2>&1; then
    client="$(ps -u "$client_user" -o stat= | sort | uniq -c |
      awk '{printf "%s %s; ", $1, $2}')"
  fi
  busy="$(busy_cores)"
  printf '{"when": "%s", "time": "%s", "load": "%s", "client": "%s", "busy_cores": %s}\n' \
    "$1" "$(date -Iseconds)" "$(cut -d' ' -f1-3 /proc/loadavg)" \
    "$client" "$busy" | tee -a "$results/compare-conditions.jsonl" >&2
  if "$python" -c "import sys; sys.exit(float(sys.argv[1]) <= 1.0)" "$busy"
  then
    echo "⚠️ the machine is not quiet: $busy cores busy" >&2
  fi
}

scene() {  # scene <results file> <label> <run.py arguments...>
  local file="$1" label="$2"
  shift 2
  for _ in $(seq "$repeats"); do
    "$python" "$here/run.py" --program "$program" \
      --results "$results/$file" --label "$label" --timeout 60 "$@" \
      >/dev/null || {
      echo "❌ failed: $label $*" >&2
      failures=$((failures + 1))
    }
  done
}

# Rounds for `every` turns of work between crossings: the pays table's
# 500, but 100 at the most work (as run-quiet.sh), where eight SoCs in one
# kernel would otherwise take 17 s.
rounds() {  # rounds <every>
  local n
  case "$1" in
    0 | 1000 | 10000) n=500 ;;
    *) n=100 ;;
  esac
  echo $(((n + scale - 1) / scale))
}

sk=(--wire silkit --silkit "$silkit")
tcp=(--silkit-tcp)
# Each process's kernel on a fast core of its own, its other threads on
# the cores after the fast ones; nothing sleeps that need not.
three=(--waiting stack --reading spins --spin-us 100000000 --pin 3
  --pin-threads --helper-cores-from "$fast")
two=(--pin 2 --pin-threads --helper-cores-from "$fast")
# 🧵 One thread a process: no reading thread, the waiting thread reads
# the wire, spins for 50 µs and then sleeps in poll().
one=(--reading none --waiting stack --spin-us 50)
step=(--pace step --step-us 1000 --reading spins --spin-us 100000000)
silkit_step=(--pace silkit --step-us 1000)

condition "before run-compare.sh"

# 🧪 Does it pay, every wire: N SoCs in a ring of N processes against one
# kernel, and one SoC alone, at the pays table's four amounts of work.
for every in 0 1000 10000 100000; do
  r=(--rounds "$(rounds "$every")" --every "$every")
  scene compare-pays.jsonl alone "${r[@]}" --socs 1 --cores 0 one
  for socs in 2 4 8; do
    n=("${r[@]}" --socs "$socs")
    scene compare-pays.jsonl one "${n[@]}" --cores 0 one
    scene compare-pays.jsonl socket "${n[@]}" "${three[@]}" ring
    scene compare-pays.jsonl socket-one-thread "${n[@]}" "${one[@]}" \
      --pin 1 ring
    scene compare-pays.jsonl silkit "${n[@]}" "${sk[@]}" --waiting stack \
      "${two[@]}" ring
    scene compare-pays.jsonl silkit-tcp "${n[@]}" "${sk[@]}" "${tcp[@]}" \
      --waiting stack "${two[@]}" ring
    scene compare-pays.jsonl socket-step "${n[@]}" "${step[@]}" \
      --pin 3 --pin-threads --helper-cores-from "$fast" ring
    scene compare-pays.jsonl silkit-step "${n[@]}" "${sk[@]}" \
      "${silkit_step[@]}" "${two[@]}" ring
  done
done

# 🧪 The pair, as the report's: a CPU and a scripted master crossing to
# each other 10,000 times each, waiting in the kernel, wires asleep.
pair=(--rounds "$(((10000 + scale - 1) / scale))")
scene compare-silkit.jsonl pair-socket "${pair[@]}" pair
scene compare-silkit.jsonl pair-silkit "${pair[@]}" "${sk[@]}" pair
scene compare-silkit.jsonl pair-silkit-tcp "${pair[@]}" "${sk[@]}" \
  "${tcp[@]}" pair
# How many cores a process wants with SIL Kit: its I/O thread beside the
# kernel's on one core, or on a core of its own.
scene compare-silkit.jsonl pair-silkit-one-core "${pair[@]}" "${sk[@]}" \
  --pin 1 pair
scene compare-silkit.jsonl pair-silkit-two-cores "${pair[@]}" "${sk[@]}" \
  "${two[@]}" pair
scene compare-silkit.jsonl pair-socket-one-thread "${pair[@]}" "${one[@]}" \
  --pin 1 pair
for every in 1000 10000; do
  r=(--rounds "$(rounds "$every")" --every "$every" --socs 8)
  scene compare-silkit.jsonl ring-silkit-one-core "${r[@]}" "${sk[@]}" \
    --waiting stack --pin 1 ring
done

# 🧪 1 MiB written and read back through the bridge, 20 times, two cores
# a process: every wire, and one thread over the socket.
bulk=(--masters "bulk,none" --pin 2 pair "bulk_count=20")
scene compare-silkit.jsonl bulk-socket "${bulk[@]}"
scene compare-silkit.jsonl bulk-silkit "${sk[@]}" "${bulk[@]}"
scene compare-silkit.jsonl bulk-silkit-tcp "${sk[@]}" "${tcp[@]}" "${bulk[@]}"
scene compare-silkit.jsonl bulk-socket-one-thread "${one[@]}" \
  --masters "bulk,none" --pin 1 pair "bulk_count=20"

# 🧪 In step, the pair at three step lengths: the spike's own marks over
# the socket, and SIL Kit's time synchronization driving each kernel.
for length in 100 1000 10000; do
  r=(--rounds "$(((1000 + scale - 1) / scale))" --step-us "$length")
  scene compare-silkit.jsonl "step-socket-$length" "${r[@]}" --pace step \
    --pin 1 pair
  scene compare-silkit.jsonl "step-silkit-$length" "${r[@]}" "${sk[@]}" \
    --pace silkit --pin 2 pair
done

# 🧪 Placement: 8 SoCs on a budget of K cores (the first K), at the pays
# table's four amounts of work. Eight processes of one thread sharing the
# K cores; the same SoCs grouped into K processes, a core each, the SoCs
# of a process joined in its kernel; and one kernel (compare-pays.jsonl).
for every in 0 1000 10000 100000; do
  r=(--rounds "$(rounds "$every")" --every "$every" --socs 8)
  for budget in 2 4 8; do
    scene compare-placement.jsonl "shared-$budget" "${r[@]}" "${one[@]}" \
      --budget "$budget" ring
    scene compare-placement.jsonl "grouped-$budget" "${r[@]}" "${one[@]}" \
      --processes "$budget" --pin 1 ring
  done
done

condition "after run-compare.sh"
echo "run-compare.sh: $((SECONDS - began)) s, $failures failed" >&2
[ "$failures" -eq 0 ]
