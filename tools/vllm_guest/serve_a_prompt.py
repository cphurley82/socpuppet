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

With `--link-down N` too, vLLM is asked twice, and between the two card
N's forwarder holds its link to the next card of its row down. The
operator looks, sees it, keeps the link down and has everything go round
it, and the second answer's cards pass on for each other what went by it:

    guest: fault: card 2's forwarder holds its link to card 3 down, ...
    guest: saw card 2's link to card 3 go down, on port 3
    guest: did write card 2's table: to card 3 through card ...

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

from socpuppet.boards.grid import neighbours_of
from socpuppet.grid_fabric_manager import forwarder_of, hold_link_down
from socpuppet.regs import accelerator_rings
from socpuppet.sysfs import SysfsFunction
from socpuppet.user_space import UserSpaceHost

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


def a_link_goes_down_and_is_gone_round(
    grid: TheGridUp, card: int, columns: int
) -> None:
    """A grid's fault and its mend: a link down, and the cards go round it.

    Card `card`'s forwarder holds down its link to the next card of its row
    of `columns`, or to the one before the last: a write to its register
    through sysfs that the operator did not ask for, as a cable pulled out
    would look. Then the operator looks, at once, where a blade's tends
    its fabric all the while: nothing watches a grid's.
    """
    neighbour = card + 1 if (card + 1) % columns else card - 1
    # 💡 Which port the link is on is the board's rule, as a person at the
    # machine knows which cable is which: the neighbours in the ports'
    # order, from port 1.
    neighbours = neighbours_of(
        card, rows=len(devices()) // columns, columns=columns
    )
    port = neighbours.index(neighbour) + 1
    say(
        f"fault: card {card}'s forwarder holds its link to card {neighbour} "
        "down, between two requests"
    )
    host = UserSpaceHost()
    with SysfsFunction(function_of(devices()[card])) as function:
        forwarder = host.carry_out(forwarder_of(host.place(function)))
        host.carry_out(hold_link_down(forwarder, port))
    for line in grid.go_round_what_went_down():
        say(line)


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
        help="ask twice, and take this card's link down before the second: "
        "its link to the switch, or on a grid to the next card of its row",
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
        if given.reset_card is not None or given.mid_request:
            parser.error(
                "--reset-card and --mid-request are a blade's: nobody tends "
                "a grid's fabric while vLLM serves, and its operator mends a "
                "link between two requests alone (--link-down)."
            )
        with the_grid_up(RECORD, ids, columns=given.columns) as grid:
            say(f"grid of {len(ids)} cards up, {given.columns} to a row")
            return serve(
                given.prompt,
                for_vllm,
                partial(across_the_grid, grid),
                fault=None
                if given.link_down is None
                else partial(
                    a_link_goes_down_and_is_gone_round,
                    grid,
                    given.link_down,
                    given.columns,
                ),
            )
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
