"""What each process's bridges did in one run, from the counters' patch.

With `counters-and-knobs.patch` applied and built (`git apply
spikes/faster-simulations/counters-and-knobs.patch`), each process writes
what its bridges did as it ends, and this runs one layout of `measure.py`
and adds them up:

    uv run python spikes/faster-simulations/counts.py grid:8x8:8
"""

import glob
import json
import os
import pathlib
import sys
import tempfile

import measure

if __name__ == "__main__":
    for name in sys.argv[1:]:
        with tempfile.TemporaryDirectory() as directory:
            os.environ["SOCPUPPET_BRIDGE_COUNTS"] = f"{directory}/counts"
            run = measure.one(measure.parse(name, "tensor parallel"))
            each = []
            for path in sorted(glob.glob(f"{directory}/counts.*")):
                counts: dict = {}
                for line in pathlib.Path(path).read_text().splitlines():
                    counts |= json.loads(line)
                each.append(counts)
        total: dict = {}
        for counts in each:
            for key, value in counts.items():
                if isinstance(value, list):
                    total[key] = [
                        a + b
                        for a, b in zip(
                            total.get(key, [0] * len(value)), value, strict=True
                        )
                    ]
                else:
                    total[key] = total.get(key, 0) + value
        print(f"== {name}: {run['wall']:.3f} s, {len(each)} processes")
        for key, value in total.items():
            print(f"  {key:26} {value}")
        crossings = max(total.get("crossings", 0), 1)
        print(
            f"  a crossing waits         "
            f"{1000 * total['cross_wait_ms'] / crossings:.1f} us"
        )
        print(
            f"  a look takes             "
            f"{1000 * total['look_ms'] / max(total['looks'], 1):.2f} us"
        )
        busiest = max(each, key=lambda counts: counts["crossings"])
        print(f"  the busiest process      {busiest}")
