#!/usr/bin/env bash
# The blade spike's figures that wait for a quiet machine (milestone M40):
# run it with nothing else busy, and it appends to spikes/blade/results/
# under files named quiet-*. About three minutes on a machine of 24 cores.
#
#   BLADE_PROGRAM=build/blade/spikes/blade/blade_spike spikes/blade/run-quiet.sh
#
# The report's figures were taken beside a background job at the lowest
# priority on most cores; these are the same measurements without it:
# how long a sleeping thread takes to wake, the pair of 2000 rounds
# pinned and not, and whether a process for each SoC pays at the most
# work between crossings.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
program="${BLADE_PROGRAM:-build/blade/spikes/blade/blade_spike}"
wake="$(dirname "$program")/blade_wake_bench"
results="$here/results"
mkdir -p "$results"

scene() {  # scene <results file> <label> <run.py arguments...>
  local file="$1" label="$2"
  shift 2
  for _ in 1 2 3; do
    uv run python "$here/run.py" --program "$program" \
      --results "$results/$file" --label "$label" --timeout 120 "$@" \
      >/dev/null || echo "failed: $label $*" >&2
  done
}

echo "load average: $(cut -d' ' -f1-3 /proc/loadavg)" >&2

# 🧪 Wake-ups, as in run.sh: 1000 of them a pair of cores, 2 ms apart.
for cores in "0 1" "8 9" "12 13" "-1 -1"; do
  # shellcheck disable=SC2086 # Two cores, as two arguments.
  "$wake" $cores 1000 |
    sed "s/^{/{\"load\": $(cut -d' ' -f1 /proc/loadavg), /" \
      >>"$results/quiet-wake.jsonl"
done

# 🧪 The pair: a CPU and a scripted master crossing to each other.
pair=(--rounds 2000)
scene quiet-pairs.jsonl one-kernel "${pair[@]}" --socs 2 \
  --masters cpu,hammer --cores 0 one
scene quiet-pairs.jsonl kernel-sleeps "${pair[@]}" pair
scene quiet-pairs.jsonl kernel-sleeps-pinned "${pair[@]}" --pin 1 pair
scene quiet-pairs.jsonl stack-spins-pinned "${pair[@]}" --pin 2 \
  --pin-threads --waiting stack --reading spins --spin-us 100000000 pair

# 🧪 Does it pay, at the most work between crossings (5.5 ms of the
# interpreter's a round), with fewer rounds than run.sh.
common=(--rounds 100 --every 100000)
scene quiet-pays.jsonl alone-p "${common[@]}" --socs 1 --cores 0 one
for socs in 2 4 8; do
  scene quiet-pays.jsonl one "${common[@]}" --socs "$socs" --cores 0 one
  scene quiet-pays.jsonl free "${common[@]}" --socs "$socs" --pin 3 \
    --pin-threads --waiting stack --reading spins --spin-us 100000000 ring
  scene quiet-pays.jsonl free-sleeps "${common[@]}" --socs "$socs" --pin 3 \
    --pin-threads ring
done
echo "load average: $(cut -d' ' -f1-3 /proc/loadavg)" >&2
