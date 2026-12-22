"""🐧 A program in the vLLM guest: the fabric up, then vLLM serves a prompt.

    python3 /program MODEL --prompt "The puppet show begins" --tensor-parallel 4

The guest's init (tools/vllm_guest/init) runs it once the card's driver
has bound each card, with the arguments the kernel's command line gives
it. It plays the two parts a blade's software has, one after the other:

- **the operator**: brings the fabric up with the fabric manager, each
  card through its driver and the switch's management function through
  sysfs, and records it (`socpuppet_vllm.accel.the_fabric_up`);
- **vLLM**, as it is: `python -m socpuppet_vllm.generate` with the
  arguments, told where the cards are, so that vLLM's platform plugin
  serves from them, each of its workers a rank with a card of its own.

vLLM prints its answer as a line of JSON. Then the program says what each
card sent across the scale-up link, and ends as vLLM ended:

    guest: across the link card0 432 writes of 29812416 bytes, ...
"""

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from socpuppet_vllm import cards
from socpuppet_vllm.accel import devices, the_fabric_up

#: Where the operator records the fabric, for vLLM's workers.
RECORD = Path("/run/socpuppet")
#: The first accelerator ID the operator gives: the cards' are this and
#: the next, in their order.
FIRST_ID = 0x10


def main(arguments: Sequence[str]) -> int:
    """Bring the fabric up, have vLLM serve, and say what crossed the link."""
    RECORD.mkdir(parents=True, exist_ok=True)
    ids = [FIRST_ID + rank for rank in range(len(devices()))]
    with the_fabric_up(RECORD, ids) as fabric:
        print(f"guest: fabric of {len(ids)} cards up", flush=True)
        served = subprocess.run(
            [sys.executable, "-m", "socpuppet_vllm.generate", *arguments],
            env={**os.environ, cards.WHERE: f"accel:{RECORD}"},
            check=False,
        )
        traffic = fabric.traffic()
    print(
        "guest: across the link "
        + ", ".join(
            f"card{rank} {each.writes} writes of {each.bytes} bytes"
            for rank, each in enumerate(traffic)
        ),
        flush=True,
    )
    return served.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
