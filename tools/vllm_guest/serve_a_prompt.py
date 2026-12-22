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

With `--link-down PORT`, vLLM is asked the prompt twice, and between the
two the link on that port of the switch goes down: something other than
the operator writes the switch's register, as a cable pulled out would
look. The operator mends it while vLLM waits for the next request, and
says what it saw and did:

    guest: fault: the switch holds port 2 down, between two requests
    guest: saw card 2's link go down, on port 2
    ...
    guest: did mark the fabric ready
"""

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from socpuppet_vllm import cards
from socpuppet_vllm.accel import devices, the_fabric_up
from socpuppet_vllm.fabric import TheFabric

from socpuppet.boards.scale_up import SWITCH_DEVICE_ID
from socpuppet.fabric_manager import hold_port_down
from socpuppet.sysfs import SysfsFunction, functions
from socpuppet.user_space import UserSpaceHost

#: Where the operator records the fabric, for vLLM's workers.
RECORD = Path("/run/socpuppet")
#: The first accelerator ID the operator gives: the cards' are this and
#: the next, in their order.
FIRST_ID = 0x10


def vllm_told(prompt: str, arguments: Sequence[str]) -> dict[str, Any]:
    """How vLLM is started on `prompt`, told where its cards are."""
    return {
        "args": [
            *(sys.executable, "-m", "socpuppet_vllm.generate", *arguments),
            *("--prompt", prompt),
        ],
        "env": {**os.environ, cards.WHERE: f"accel:{RECORD}"},
    }


def serve_across_a_link_down(
    prompt: str, arguments: Sequence[str], fabric: TheFabric, port: int
) -> int:
    """Have vLLM answer `prompt` twice, a link down and mended between.

    Returns how vLLM ended.
    """
    with subprocess.Popen(
        **vllm_told("-", arguments),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as vllm:
        assert vllm.stdin is not None
        assert vllm.stdout is not None
        print(prompt, file=vllm.stdin, flush=True)
        for line in vllm.stdout:
            print(line, end="", flush=True)
            if line.startswith("{"):  # its answer
                break
        take_a_link_down(port)
        for event in fabric.mend():
            print(f"guest: {event}", flush=True)
        print(prompt, file=vllm.stdin)
        vllm.stdin.close()
        for line in vllm.stdout:
            print(line, end="", flush=True)
    return vllm.returncode


def take_a_link_down(port: int) -> None:
    """Have the switch hold `port`'s link down, behind the operator's back."""
    print(
        f"guest: fault: the switch holds port {port} down, between two "
        "requests",
        flush=True,
    )
    host = UserSpaceHost()
    (address,) = functions(device=SWITCH_DEVICE_ID)
    with SysfsFunction(address) as switch:
        host.carry_out(hold_port_down(host.open_switch(switch), port))


def main(arguments: Sequence[str]) -> int:
    """Bring the fabric up, have vLLM serve, and say what crossed the link."""
    parser = argparse.ArgumentParser(prog="serve_a_prompt.py")
    parser.add_argument("--prompt", required=True)
    parser.add_argument(
        "--link-down",
        type=int,
        metavar="PORT",
        help="ask twice, this port's link going down between the two",
    )
    given, for_vllm = parser.parse_known_args(arguments)
    RECORD.mkdir(parents=True, exist_ok=True)
    ids = [FIRST_ID + rank for rank in range(len(devices()))]
    with the_fabric_up(RECORD, ids) as fabric:
        print(f"guest: fabric of {len(ids)} cards up", flush=True)
        if given.link_down is None:
            ended = subprocess.run(
                **vllm_told(given.prompt, for_vllm), check=False
            ).returncode
        else:
            ended = serve_across_a_link_down(
                given.prompt, for_vllm, fabric, given.link_down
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
    return ended


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
