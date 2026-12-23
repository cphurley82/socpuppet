"""What a crossing costs, by how many bytes it carries.

    uv run python spikes/faster-simulations/crossings.py

A script writes to a RAM on another SoC and reads it back, 20,000 times a
size (2,000 for the biggest), in one kernel and then with the RAM in a
process of its own: the microseconds each access took by the wall, and what
the bridge added.
"""

import json
import os
import pathlib
import subprocess
import sys

_ONE = r"""
import json, sys
import socpuppet as sp
from crossings_board import a_script_and_a_ram
size, count, cores = (int(word) for word in sys.argv[1:])
run = sp.run_on_cores(a_script_and_a_ram, cores=cores, size=size, count=count,
                      until=lambda transcript: bool(transcript.lines))
words = run.transcript.lines[0].text.split()
print(json.dumps({"write": float(words[1]), "read": float(words[3])}))
"""

if __name__ == "__main__":
    here = str(pathlib.Path(__file__).parent)
    environment = os.environ | {
        "PYTHONPATH": os.pathsep.join(
            [here, *os.environ.get("PYTHONPATH", "").split(os.pathsep)]
        )
    }
    print(
        f"{'bytes':>8} {'one kernel: write, read':>26} "
        f"{'two processes: write, read':>28}   (µs an access)"
    )
    for size in (4, 256, 4096, 65536, 1 << 20):
        count = 2_000 if size > 65536 else 20_000
        took = []
        for cores in (1, 2):
            out = subprocess.run(
                [sys.executable, "-c", _ONE, str(size), str(count), str(cores)],
                check=True,
                capture_output=True,
                text=True,
                env=environment,
            ).stdout
            took.append(json.loads(out.strip().splitlines()[-1]))
        print(
            f"{size:8} {took[0]['write']:13.2f} {took[0]['read']:12.2f} "
            f"{took[1]['write']:15.2f} {took[1]['read']:12.2f}"
        )
