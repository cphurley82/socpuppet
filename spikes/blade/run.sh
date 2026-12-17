#!/usr/bin/env bash
# Runs the blade spike's scenes (milestone M40) and appends what they print
# to spikes/blade/results/. Takes about an hour on a machine of 24
# cores. SIL Kit's scenes run only if BLADE_SILKIT_DIR names its install,
# and QBox's only if BLADE_QBOX_PROGRAM names a blade_spike built with it.
#
#   BLADE_PROGRAM=build/blade/spikes/blade/blade_spike \
#   BLADE_SILKIT_DIR=/path/to/silkit/install \
#   BLADE_QBOX_PROGRAM=build/blade-qbox/spikes/blade/blade_spike \
#     spikes/blade/run.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
program="${BLADE_PROGRAM:-build/blade/spikes/blade/blade_spike}"
bench="$(dirname "$program")/blade_wire_bench"
results="$here/results"
repeats="${BLADE_REPEATS:-3}"
mkdir -p "$results"

scene() {  # scene <results file> <label> <run.py arguments...>
  local file="$1" label="$2"
  shift 2
  for _ in $(seq "$repeats"); do
    uv run python "$here/run.py" --program "${PROGRAM:-$program}" \
      --results "$results/$file" --label "$label" --timeout 300 "$@" \
      >/dev/null || echo "failed: $label $*" >&2
  done
}

# 🧪 How long a sleeping thread takes to wake, on two performance cores,
# two efficient ones, and wherever the scheduler puts them.
wake="$(dirname "$program")/blade_wake_bench"
if [ -x "$wake" ]; then
  for cores in "0 1" "2 3" "8 9" "12 13" "-1 -1"; do
    # shellcheck disable=SC2086 # Two cores, as two arguments.
    "$wake" $cores 1000 |
      sed "s/^{/{\"load\": $(cut -d' ' -f1 /proc/loadavg), /" \
        >>"$results/wake.jsonl"
  done
fi

# 🧪 The floor: a round trip between two processes with nothing between.
if [ -x "$bench" ]; then
  for how in socket socket-spin shm-spin; do
    for bytes in 64 4096 65536 1048576; do
      count=20000
      [ "$bytes" -ge 65536 ] && count=2000
      "$bench" "$how" "$count" "$bytes" >>"$results/wire-floor.jsonl"
      taskset -c 0,4 "$bench" "$how" "$count" "$bytes" |
        sed 's/^{/{"pinned": true, /' >>"$results/wire-floor.jsonl"
    done
  done
fi

# 🧪 A pair: a CPU in one process, a hammer in the other, each crossing to
# the other's RAM 10000 times there and back, free-running.
pair=(--rounds 10000)
scene pairs.jsonl one-kernel "${pair[@]}" --socs 2 --masters cpu,hammer one
scene pairs.jsonl kernel-sleeps "${pair[@]}" pair
scene pairs.jsonl kernel-sleeps-pinned "${pair[@]}" --pin 1 pair
scene pairs.jsonl kernel-spins-pinned "${pair[@]}" --pin 2 --reading spins \
  --spin-us 200 pair
scene pairs.jsonl stack-spins-pinned "${pair[@]}" --pin 2 --waiting stack \
  --reading spins pair
scene pairs.jsonl idle-far-end-pinned "${pair[@]}" --pin 1 \
  --masters cpu,none pair
scene pairs.jsonl idle-far-end-spins-pinned "${pair[@]}" --pin 2 \
  --reading spins --spin-us 200 --masters cpu,none pair
if [ -n "${BLADE_SILKIT_DIR:-}" ]; then
  scene pairs.jsonl silkit "${pair[@]}" --wire silkit \
    --silkit "$BLADE_SILKIT_DIR" pair
  scene pairs.jsonl silkit-pinned "${pair[@]}" --wire silkit \
    --silkit "$BLADE_SILKIT_DIR" --pin 2 pair
fi
if [ -n "${BLADE_QBOX_PROGRAM:-}" ]; then
  PROGRAM="$BLADE_QBOX_PROGRAM" scene pairs.jsonl qbox-one-kernel \
    "${pair[@]}" --cpu qbox_cpu --socs 2 --masters cpu,hammer one
  PROGRAM="$BLADE_QBOX_PROGRAM" scene pairs.jsonl qbox-kernel-sleeps-pinned \
    "${pair[@]}" --cpu qbox_cpu --pin 1 pair
  PROGRAM="$BLADE_QBOX_PROGRAM" scene pairs.jsonl qbox-stack-spins-pinned \
    "${pair[@]}" --cpu qbox_cpu --pin 2 --waiting stack --reading spins pair
fi

# 🧪 In step: the same pair, fewer rounds, at three step lengths. Each
# crossing waits for the end of its step.
for step in 100 1000 10000; do
  scene in-step.jsonl "step-$step" --rounds 1000 --pace step \
    --step-us "$step" --pin 1 pair
done

# 🧪 Does it pay: N CPUs in a ring of N processes against the same N in
# one kernel, with `every` countdown loops of work between crossings, and
# one SoC alone (the ideal) on a performance core and on an efficient one.
# The ring's processes have three cores each, a thread to a core, and
# nothing in them sleeps. (pays-first.jsonl is the first attempt, which
# let threads share cores and sleep.)
for every in 0 1000 10000 100000; do
  scene pays.jsonl alone-p --rounds 500 --every "$every" --socs 1 \
    --cores 0 one
  scene pays.jsonl alone-e --rounds 500 --every "$every" --socs 1 \
    --cores 12 one
  for socs in 2 4 8; do
    common=(--rounds 500 --every "$every" --socs "$socs")
    scene pays.jsonl one "${common[@]}" --cores 0 one
    scene pays.jsonl free "${common[@]}" --pin 3 --pin-threads \
      --waiting stack --reading spins --spin-us 100000000 ring
    scene pays.jsonl step-1ms "${common[@]}" --pin 3 --pin-threads \
      --pace step --step-us 1000 --reading spins --spin-us 100000000 ring
  done
done
