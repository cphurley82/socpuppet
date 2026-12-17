#!/usr/bin/env bash
# The blade spike across two machines (milestone M40): SoCs in processes on
# this machine and on a second one, joined by SIL Kit over the network,
# with SIL Kit's registry here. Run it with both machines quiet; it
# appends to spikes/blade/results/compare-two-machines.jsonl and records
# both machines' condition in compare-conditions.jsonl. About four
# minutes (ten at most).
#
#   BLADE_PROGRAM=build/blade/spikes/blade/blade_spike \
#   BLADE_SILKIT_DIR=/path/to/silkit/install \
#   BLADE_REMOTE=second-machine.local \
#   BLADE_REMOTE_SHELL='distrobox enter socpuppet-dev -- bash -c {}' \
#   BLADE_REMOTE_DIR=code/socpuppet-blade-spike \
#     spikes/blade/run-two-machines.sh
#
# The second machine needs the same branch built in BLADE_REMOTE_DIR
# (build/blade, with SIL Kit), ssh without a password, and TCP on high
# ports open both ways. BLADE_REMOTE_CORES lists the cores of its first
# four processes, the kernel's first ("0,6;1,7;2,8;3,9": a core each
# and its second hardware thread for SIL Kit's). As run-compare.sh,
# BLADE_RESULTS, BLADE_REPEATS and BLADE_SCALE make a smoke test.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
program="${BLADE_PROGRAM:-build/blade/spikes/blade/blade_spike}"
silkit="${BLADE_SILKIT_DIR:?set BLADE_SILKIT_DIR to a SIL Kit install}"
remote="${BLADE_REMOTE:?set BLADE_REMOTE to the second machine}"
remote_shell="${BLADE_REMOTE_SHELL:-bash -c {\}}"
remote_dir="${BLADE_REMOTE_DIR:-}"
remote_cores="${BLADE_REMOTE_CORES:-0,6;1,7;2,8;3,9}"
results="${BLADE_RESULTS:-$here/results}"
repeats="${BLADE_REPEATS:-3}"
scale="${BLADE_SCALE:-1}"
fast="${BLADE_FAST_CORES:-8}"
client_user="${BLADE_CLIENT_USER:-boinc}"
python="$(uv run python -c 'import sys; print(sys.executable)')"
mkdir -p "$results"
failures=0
began=$SECONDS

# A machine's load average and how many cores' worth of time it spent
# busy over one second, as JSON fields, from a shell there.
# shellcheck disable=SC2016 # Expanded by the shell that runs it.
measure='a=$(head -1 /proc/stat); sleep 1; b=$(head -1 /proc/stat)
echo "$a $b $(nproc) $(cut -d" " -f1-3 /proc/loadavg)" | awk "{
  for (i = 2; i <= 9; i++) { d = \$(i + 11) - \$i; all += d
    if (i == 5 || i == 6) idle += d }
  printf \"\\\"load\\\": \\\"%s %s %s\\\", \\\"busy_cores\\\": %.2f\",
    \$24, \$25, \$26, (all - idle) / all * \$23 }"'

# 🩺 Both machines' condition: here, also the background client's
# processes by state (T is stopped); there, its containers' states.
condition() {  # condition <when>
  local client="no such user" there containers
  if id -u "$client_user" >/dev/null 2>&1; then
    client="$(ps -u "$client_user" -o stat= | sort | uniq -c |
      awk '{printf "%s %s; ", $1, $2}')"
  fi
  printf '{"when": "%s", "machine": "here", "time": "%s", "client": "%s", %s}\n' \
    "$1" "$(date -Iseconds)" "$client" "$(sh -c "$measure")" |
    tee -a "$results/compare-conditions.jsonl" >&2
  there="$(ssh -o BatchMode=yes "$remote" "$measure")"
  containers="$(ssh -o BatchMode=yes "$remote" \
    "podman ps -a --format '{{.Names}} {{.Status}}' 2>/dev/null |
      tr '\n' ';'" || true)"
  printf '{"when": "%s", "machine": "there", "time": "%s", "containers": "%s", %s}\n' \
    "$1" "$(date -Iseconds)" "$containers" "$there" |
    tee -a "$results/compare-conditions.jsonl" >&2
}

scene() {  # scene <label> <run.py arguments...>
  local label="$1"
  shift
  for _ in $(seq "$repeats"); do
    "$python" "$here/run.py" --program "$program" \
      --results "$results/compare-two-machines.jsonl" --label "$label" \
      --timeout 90 --wire silkit --silkit "$silkit" "$@" >/dev/null || {
      echo "❌ failed: $label $*" >&2
      failures=$((failures + 1))
    }
  done
}

rounds() {  # rounds <count>: divided by BLADE_SCALE
  echo $((($1 + scale - 1) / scale))
}

# The remote processes' first n core lists.
remote_cores_for() {  # remote_cores_for <n>
  echo "$remote_cores" | cut -d';' -f1-"$1"
}

there=(--remote "$remote" --remote-shell "$remote_shell"
  --remote-dir "$remote_dir")
# Here, each kernel on a fast core of its own and SIL Kit's threads on
# the cores after; there, as BLADE_REMOTE_CORES says.
cores=(--pin 2 --pin-threads --helper-cores-from "$fast")

condition "before run-two-machines.sh"

# 🧪 The pair split across the machines, free-running and in step, and
# 1 MiB through the bridge across the network.
scene pair-across --rounds "$(rounds 1000)" "${there[@]}" --remote-from 1 \
  --remote-cores "$(remote_cores_for 1)" "${cores[@]}" pair
scene pair-across-step --rounds "$(rounds 250)" --pace silkit \
  --step-us 1000 "${there[@]}" --remote-from 1 \
  --remote-cores "$(remote_cores_for 1)" "${cores[@]}" pair
scene bulk-across "${there[@]}" --remote-from 1 \
  --remote-cores "$(remote_cores_for 1)" "${cores[@]}" \
  --masters "bulk,none" pair "bulk_count=20"

# 🧪 A ring of 8 SoCs, four here and four there, placed three ways: a
# process each (8, four on each machine), two a process (4), four a
# process (2: one kernel on each machine, joined by a bridge each way).
# Free-running at the pays table's amounts of work; the same placements
# all here (8 processes is compare-pays.jsonl's silkit row).
for every in 0 1000 10000 100000; do
  n=500
  [ "$every" -eq 100000 ] && n=100
  r=(--rounds "$(rounds "$n")" --every "$every" --socs 8 --waiting stack)
  for processes in 8 4 2; do
    half=$((processes / 2))
    scene "ring-across-$processes" "${r[@]}" --processes "$processes" \
      "${there[@]}" --remote-from "$half" \
      --remote-cores "$(remote_cores_for "$half")" "${cores[@]}" ring
  done
  for processes in 4 2; do
    scene "ring-here-$processes" "${r[@]}" --processes "$processes" \
      "${cores[@]}" ring
  done
done

# 🧪 In step at 1 ms, SIL Kit's time synchronization across the network,
# beside the same placements all here: wall time, and whether every
# crossing happens at the same simulated moment with the same data.
r=(--rounds "$(rounds 100)" --every 10000 --socs 8 --pace silkit
  --step-us 1000)
for processes in 8 4 2; do
  half=$((processes / 2))
  scene "step-across-$processes" "${r[@]}" --processes "$processes" \
    "${there[@]}" --remote-from "$half" \
    --remote-cores "$(remote_cores_for "$half")" "${cores[@]}" ring
  scene "step-here-$processes" "${r[@]}" --processes "$processes" \
    "${cores[@]}" ring
done

condition "after run-two-machines.sh"
echo "run-two-machines.sh: $((SECONDS - began)) s, $failures failed" >&2
[ "$failures" -eq 0 ]
