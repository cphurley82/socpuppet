"""🐧 A program in the vLLM guest: the fabric up, then vLLM serves a prompt.

    python3 /program MODEL --prompt "The puppet show begins" --tensor-parallel 4

The guest's init (tools/vllm_guest/init) runs it once the card's driver
has bound each card, with the arguments the kernel's command line gives
it. It plays the two parts a blade's software has, one after the other:

- **the operator**: brings the fabric up with the fabric manager, each
  card through its driver and the switch's management function through
  sysfs, records it (`socpuppet_vllm.accel.the_fabric_up`), and tends it
  until vLLM has ended (`TheFabric.tended`);
- **vLLM**, as it is: `python -m socpuppet_vllm.generate` with the
  arguments, told where the cards are, so that vLLM's platform plugin
  serves from them, each of its workers a rank with a card of its own.

vLLM's answer is a line of JSON, and after it the program says what each
card has sent across the scale-up link by then. It ends as vLLM ended:

    guest: across the link card0 432 writes of 29812416 bytes, ...

With `--columns 4` the cards are a grid's, four to a row, with no switch:
the operator brings the fabric up with the grid's fabric manager, each
card's forwarder through sysfs (`socpuppet_vllm.accel.the_grid_up`), and
says after the answer what the cards sent each other, as their forwarders
counted it:

    guest: across the grid's links, 96 ways, 96 of them written to: ...

With `--link-down N` or `--reset-card N`, on a blade, vLLM is asked the
prompt twice, and something goes wrong with card N: between the two
requests, or with `--mid-request` in the middle of the second, once its
cards are talking.
A link goes down by a write to the switch's register that the operator did
not ask for, as a cable pulled out would look, and a card is reset by a
write to its own through sysfs, while its worker has it open and is not
told. The operator tends the fabric all the while, and says what it saw
and did:

    guest: fault: card 2 is reset, between two requests
    guest: heard card 2's worker say: the card was reset, ...
    guest: did open generation 2
    ...
    guest: did mark generation 2 ready
"""

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from socpuppet_vllm import cards
from socpuppet_vllm.accel import (
    TheGridUp,
    devices,
    function_of,
    the_fabric_up,
    the_grid_up,
)
from socpuppet_vllm.conversation import Conversation
from socpuppet_vllm.fabric import TheFabric

from socpuppet.regs import accelerator_rings
from socpuppet.sysfs import SysfsFunction

#: Where the operator records the fabric, for vLLM's workers.
RECORD = Path("/run/socpuppet")
#: The first accelerator ID the operator gives: the cards' are this and
#: the next, in their order.
FIRST_ID = 0x10
#: How many seconds the second request may take to reach the cards: far
#: longer than it does.
PATIENCE = 60.0


def say(line: str) -> None:
    """Say a line of the operator's on the guest's console."""
    print(f"guest: {line}", flush=True)


def reset_the_card(number: int) -> None:
    """Reset card `number` behind the back of its driver and its worker."""
    with SysfsFunction(function_of(devices()[number])) as card:
        card.write32(accelerator_rings.RESET, accelerator_rings.RESET_CARD)


def fault_to_play(
    given: argparse.Namespace, fabric: TheFabric
) -> Callable[[], None] | None:
    """What goes wrong, as the arguments ask for it, or None."""
    when = (
        "in the middle of the second request"
        if given.mid_request
        else "between two requests"
    )

    def take_the_link_down() -> None:
        say(f"fault: card {given.link_down}'s link goes down, {when}")
        # 💡 A card is on the port of its own number, as the board has it.
        fabric.take_a_link_down(given.link_down)

    def reset() -> None:
        say(f"fault: card {given.reset_card} is reset, {when}")
        reset_the_card(given.reset_card)

    if given.link_down is not None:
        return take_the_link_down
    return None if given.reset_card is None else reset


def fault_asked_for(given: argparse.Namespace) -> bool:
    """Whether the arguments ask for something to go wrong."""
    return (
        given.link_down is not None
        or given.reset_card is not None
        or given.mid_request
    )


def across_the_link(fabric: TheFabric) -> str:
    """What each of a blade's cards has sent across the link, in words."""
    return "across the link " + ", ".join(
        f"card{rank} {each.writes} writes of {each.bytes} bytes"
        for rank, each in enumerate(fabric.traffic())
    )


def across_the_grid(grid: TheGridUp) -> str:
    """What a grid's cards have sent each other, in words.

    A way is a link in one of its directions: a card to a neighbour.
    """
    sent = grid.traffic()
    accesses = sum(each.reads + each.writes + each.atomics for each in sent)
    return (
        f"across the grid's links, {len(sent)} ways, "
        f"{sum(each.writes > 0 for each in sent)} of them written to: "
        f"{accesses} accesses of {sum(each.bytes for each in sent)} bytes, "
        f"of which passed on {sum(each.forwarded for each in sent)}"
    )


def serve(
    prompt: str,
    arguments: Sequence[str],
    crossed: Callable[[], str],
    *,
    fault: Callable[[], None] | None = None,
    wait_for_traffic: Callable[[], None] | None = None,
) -> int:
    """Have vLLM answer `prompt`, and again if there is a fault to play.

    After each answer it says what `crossed` says the cards have sent by
    then. The fault comes between the two requests, or with
    `wait_for_traffic` in the middle of the second, once that returns.
    Returns how vLLM ended.
    """

    def tell_the_answer() -> None:
        print(json.dumps(vllm.answer()), flush=True)
        say(crossed())

    told = {
        **os.environ,
        cards.WHERE: f"accel:{RECORD}",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
    }
    with Conversation(arguments, told) as vllm:
        vllm.ask(prompt)
        tell_the_answer()
        if fault is not None:
            if wait_for_traffic is None:
                fault()
            vllm.ask(prompt)
            if wait_for_traffic is not None:
                wait_for_traffic()
                fault()
            tell_the_answer()
        return vllm.end()


def main(arguments: Sequence[str]) -> int:
    """Bring the fabric up, tend it, and have vLLM serve from its cards."""
    parser = argparse.ArgumentParser(prog="serve_a_prompt.py")
    parser.add_argument("--prompt", required=True)
    faults = parser.add_mutually_exclusive_group()
    faults.add_argument(
        "--link-down",
        type=int,
        metavar="CARD",
        help="ask twice, and take this card's link down before the second",
    )
    faults.add_argument(
        "--reset-card",
        type=int,
        metavar="CARD",
        help="ask twice, and reset this card before the second",
    )
    parser.add_argument(
        "--mid-request",
        action="store_true",
        help="the fault comes in the middle of the second request instead",
    )
    parser.add_argument(
        "--columns",
        type=int,
        help="the cards are a grid's, with no switch, so many to a row",
    )
    given, for_vllm = parser.parse_known_args(arguments)
    RECORD.mkdir(parents=True, exist_ok=True)
    ids = [FIRST_ID + rank for rank in range(len(devices()))]
    if given.columns is not None:
        if fault_asked_for(given):
            parser.error(
                "--link-down, --reset-card and --mid-request are a blade's: "
                "nobody tends a grid's fabric yet. Leave them out, or leave "
                "--columns out."
            )
        with the_grid_up(RECORD, ids, columns=given.columns) as grid:
            say(f"grid of {len(ids)} cards up, {given.columns} to a row")
            return serve(given.prompt, for_vllm, partial(across_the_grid, grid))
    with the_fabric_up(RECORD, ids) as fabric, fabric.tended(say):
        say(f"fabric of {len(ids)} cards up")
        return serve(
            given.prompt,
            for_vllm,
            partial(across_the_link, fabric),
            fault=fault_to_play(given, fabric),
            wait_for_traffic=partial(fabric.wait_for_traffic, timeout=PATIENCE)
            if given.mid_request
            else None,
        )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
