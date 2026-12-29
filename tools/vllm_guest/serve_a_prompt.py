"""🐧 A program in the vLLM guest: the fabric up, then vLLM serves a prompt.

    python3 /program MODEL --prompt "The puppet show begins" --tensor-parallel 4

The guest's init (tools/vllm_guest/init) runs it once the card's driver
has bound each card, with the arguments the kernel's command line gives
it. It plays the two parts a blade's software has, one after the other:

- **the operator**: brings the fabric up with the fabric manager, each
  card through its driver and the switch's management function through
  sysfs, records it (`socpuppet_vllm.accel.the_fabric_up`), and tends it
  until vLLM has ended (`socpuppet_vllm.fabric.Tended.tended`);
- **vLLM**, as it is: `python -m socpuppet_vllm.generate` with the
  arguments, told where the cards are, so that vLLM's platform plugin
  serves from them, each of its workers a rank with a card of its own.

vLLM's answer is a line of JSON, and after it the program says what each
card has sent across the scale-up link by then. It ends as vLLM ended:

    guest: across the link card0 432 writes of 2624448 bytes, ...

With `--columns 4` the cards are a grid's, four to a row, with no switch:
the operator brings the fabric up with the grid's fabric manager, each
card's forwarder through sysfs (`socpuppet_vllm.accel.the_grid_up`),
tends it as it does a blade's, and says after the answer what the cards
sent each other, as their forwarders counted it:

    guest: across the grid's links, 96 ways, 96 of them written to: ...

Each worker keeps a key-value cache on its card, and takes a prompt's
tokens several to a run; with `--whole-context` it keeps none: every
token's run then reads the whole context afresh (`socpuppet_vllm.step`).

With `--link-down N` or `--reset-card N`, vLLM is asked the prompt twice,
and something goes wrong with card N: between the two requests, or with
`--mid-request` in the middle of the second, once its cards have sent each
other an eighth as much as they did for the first. The workers are then
told to take a prompt two tokens to a run (`SOCPUPPET_PREFILL=2`), so that
the fault comes among the prompt's runs. vLLM's line for a request says
how many runs each rank did again (`ran_again`): the runs whose keys and
values its card had, lost to the mending.
A blade's link goes down by a write to the switch's register that the
operator did not ask for, as a cable pulled out would look, and a card is
reset by a write to its own through sysfs, while its worker has it open
and is not told. The operator tends the fabric all the while, a blade's or
a grid's (`socpuppet_vllm.fabric`), and says what it saw and did:

    guest: fault: card 2 is reset, between two requests
    guest: heard card 2's worker say: the card was reset, ...
    guest: did open generation 2
    ...
    guest: did mark generation 2 ready

On a blade whose cards have data channels the operator keeps one of each
card, and gives a card that was reset its ID again itself:

    guest: the operator keeps a data channel of each card
    guest: did give card 2 its ID 0x12

With `--beside N`, vLLM is asked twice as well, and another program
(multiply_beside.py) has card N, on a data channel of its own, while the second
is answered:

    guest: beside vLLM, a program multiplies on card 1
    guest: beside vLLM, on card 1, 214 of 214 multiplies were right

On a grid the link that goes down is card N's to the next card of its row,
held down by card N's forwarder. The operator keeps it down and has
everything go round it, and the cards pass on for each other what went by
it:

    guest: fault: card 2's forwarder holds its link to card 3 down, ...
    guest: did open generation 2
    guest: saw card 2's link to card 3 go down, on port 3
    guest: did write card 2's table: to card 3 through card ...
"""

import argparse
import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from pathlib import Path
from typing import NamedTuple

from socpuppet_vllm import cards
from socpuppet_vllm.accel import (
    devices,
    function_of,
    the_fabric_up,
    the_grid_up,
)
from socpuppet_vllm.conversation import Conversation
from socpuppet_vllm.fabric import FabricRecord, TheFabric, TheGridUp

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
#: How many seconds the second request may take to reach its middle: far
#: longer than it does, under QEMU's own translation too.
PATIENCE = 300.0


class _InTheMiddle(NamedTuple):
    """Where a fault in the middle of a request comes."""

    #: What the workers are told their buckets are.
    buckets: str
    #: After which part of what a request sends: one in so many.
    part: int


#: 💡 Two tokens to a run, a prompt of a few words is several runs, which
#: come one straight after another, and an eighth of the way is in the
#: second: a fault there cuts a run short, with the first's rows in the
#: caches. One that falls between two steps may be mended before the next
#: run, and costs nothing.
IN_THE_MIDDLE = _InTheMiddle(buckets="2", part=8)


def say(line: str) -> None:
    """Say a line of the operator's on the guest's console."""
    print(f"guest: {line}", flush=True)


def a_card_is_reset(number: int, when: str) -> None:
    """A fault: card `number` is reset, behind its driver and its worker."""
    say(f"fault: card {number} is reset, {when}")
    with SysfsFunction(function_of(devices()[number])) as card:
        card.write32(accelerator_rings.RESET, accelerator_rings.RESET_CARD)


def a_link_of_the_blade_goes_down(
    fabric: TheFabric, card: int, when: str
) -> None:
    """A blade's fault: the switch holds card `card`'s link down."""
    say(f"fault: card {card}'s link goes down, {when}")
    # 💡 A card is on the port of its own number, as the board has it.
    fabric.take_a_link_down(card)


def a_link_of_the_grid_goes_down(columns: int, card: int, when: str) -> None:
    """A grid's fault: a link of card `card`'s goes down.

    The card's forwarder holds down its link to the next card of its row
    of `columns`, or to the one before the last: a write to its register
    through sysfs that the operator did not ask for, as a cable pulled out
    would look.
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
        f"down, {when}"
    )
    host = UserSpaceHost()
    with SysfsFunction(function_of(devices()[card])) as function:
        forwarder = host.carry_out(forwarder_of(host.place(function)))
        host.carry_out(hold_link_down(forwarder, port))


def fault_to_play(
    given: argparse.Namespace, a_link_goes_down: Callable[[int, str], None]
) -> Callable[[], None] | None:
    """What goes wrong, as the arguments ask for it, or None.

    `a_link_goes_down` takes a card's link down, the fabric's own way.
    """
    when = (
        "in the middle of the second request"
        if given.mid_request
        else "between two requests"
    )
    if given.link_down is not None:
        return partial(a_link_goes_down, given.link_down, when)
    if given.reset_card is not None:
        return partial(a_card_is_reset, given.reset_card, when)
    return None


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


@contextlib.contextmanager
def another_program_uses(card: int) -> Iterator[None]:
    """Within it, a program that is not vLLM's uses card `card` too.

    It runs a job of its own there again and again (multiply_beside.py).
    """
    with subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("multiply_beside.py")),
            str(card),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as program:
        assert program.stdout is not None, "It was asked for."
        started = program.stdout.readline().strip()
        if started:
            say(f"beside vLLM, a program {started}")
            yield
        said, _ = program.communicate()
    if program.returncode:
        raise RuntimeError(
            "The program beside vLLM failed. What it said of it is above."
        )
    say(f"beside vLLM, {said.strip()}")


def serve(
    prompt: str,
    arguments: Sequence[str],
    fabric: TheFabric | TheGridUp,
    crossed: Callable[[], str],
    *,
    whole_context: bool = False,
    fault: Callable[[], None] | None = None,
    mid_request: bool = False,
    beside: int | None = None,
) -> int:
    """Have vLLM answer `prompt`, and again if anything is to go on meanwhile.

    After each answer it says what `crossed` says the cards have sent by
    then. The fault comes between the two requests, or with `mid_request`
    in the middle of the second: once `fabric`'s cards have sent each
    other an eighth as many writes as for the first, the workers told to
    take the prompt two tokens to a run. While the second is answered another
    program uses the card `beside`, if given one. With `whole_context` the
    workers keep no key-value cache. Returns how vLLM ended.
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
    if whole_context:
        told[cards.WHOLE_CONTEXT] = "1"
    if mid_request:
        told[cards.PREFILL] = IN_THE_MIDDLE.buckets
    with Conversation(arguments, told) as vllm:
        before = fabric.written()
        vllm.ask(prompt)
        tell_the_answer()
        a_request = fabric.written() - before
        if fault is None and beside is None:
            return vllm.end()
        with (
            contextlib.nullcontext()
            if beside is None
            else another_program_uses(beside)
        ):
            if fault is not None and not mid_request:
                fault()
            vllm.ask(prompt)
            if fault is not None and mid_request:
                # 💡 The same prompt sends as much again.
                fabric.wait_for_traffic(
                    timeout=PATIENCE, writes=a_request // IN_THE_MIDDLE.part
                )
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
        help="the fault comes in the middle of the second request instead, "
        "whose prompt the workers take two tokens to a run",
    )
    parser.add_argument(
        "--beside",
        type=int,
        metavar="CARD",
        help="ask twice, and have another program use this card during the "
        "second: it needs a data channel, and is not the card that is reset",
    )
    parser.add_argument(
        "--whole-context",
        action="store_true",
        help="the workers keep no key-value cache on their cards",
    )
    parser.add_argument(
        "--columns",
        type=int,
        help="the cards are a grid's, with no switch, so many to a row",
    )
    given, for_vllm = parser.parse_known_args(arguments)
    RECORD.mkdir(parents=True, exist_ok=True)
    ids = [FIRST_ID + rank for rank in range(len(devices()))]
    fabric: TheFabric | TheGridUp
    with contextlib.ExitStack() as kept:
        if given.columns is None:
            fabric = blade = kept.enter_context(the_fabric_up(RECORD, ids))
            up = f"fabric of {len(ids)} cards up"
            crossed = partial(across_the_link, blade)
            a_link_goes_down = partial(a_link_of_the_blade_goes_down, blade)
        else:
            fabric = grid = kept.enter_context(
                the_grid_up(RECORD, ids, columns=given.columns)
            )
            up = f"grid of {len(ids)} cards up, {given.columns} to a row"
            crossed = partial(across_the_grid, grid)
            a_link_goes_down = partial(
                a_link_of_the_grid_goes_down, given.columns
            )
        kept.enter_context(fabric.tended(say))
        say(up)
        if FabricRecord(RECORD).standing().cards_are_kept:
            say("the operator keeps a data channel of each card")
        return serve(
            given.prompt,
            for_vllm,
            fabric,
            crossed,
            whole_context=given.whole_context,
            fault=fault_to_play(given, a_link_goes_down),
            mid_request=given.mid_request,
            beside=given.beside,
        )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
