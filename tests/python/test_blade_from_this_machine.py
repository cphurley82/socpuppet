"""🧵 This machine's Python drives the blade's four cards, as a vfio-user client.

    this process ══ socket ══╗  the simulation, a process of its own:
     (a client,     ══ … ════╬═ four cards, their scale-up ports on
      as QEMU is)   ══ … ════╝  🎭 the switch, each served by a VfioUserHost

The simulation is `socpuppet.boards.guest_accelerator`'s board with the
scale-up link, in a process of its own (`serve_in_a_process`), and this
process is a plain Python program with no simulator in it: it connects to
each socket and finds the four cards and the switch by who they say they
are (`socpuppet.vfio_user`), brings the fabric up with `sp.FabricManager`,
and has the cards answer M45's prompt with M45's model, split layer by
layer and as a pipeline (`socpuppet.transformer`), every step of the
host's carried out by `UserSpaceHost`. The tokens must be numpy's, as
they are on the blade in the simulation (test_blade.py).

What each test runs on: both splits, with the cards on 🎭 the Python
stand-in for their firmware and on their Zephyr firmware. Each run's wall
time and what crossed the scale-up link go into the test report; no test
asserts on a wall time. They need a build with libvfio-user.
"""

from __future__ import annotations

import tempfile
import time

import pytest

from socpuppet import _core, transformer
from socpuppet.boards.blade import (
    CARDS,
    IDS,
    PROMPT,
    SPLITS,
    TOKENS,
    programs,
)
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.fabric_manager import FabricManager
from socpuppet.vfio_user import connect_to_the_blade

pytestmark = pytest.mark.skipif(
    not _core.has_vfio_user,
    reason="🐧 this build has no libvfio-user: uv run python "
    "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
)

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: How much of the shared memory each card's driver is given: room for the
#: largest of the model's programs, whole, as a load copies it, and for a
#: run's context and logits.
SHARE = 1024 * 1024


@pytest.fixture(scope="module")
def numpy_s_answer():
    """The tokens plain numpy answers the prompt with, as letters."""
    model = transformer.Transformer()
    return transformer.decode(
        model.generate(transformer.encode(PROMPT), TOKENS)
    )


class TestTheBladeFromThisMachinesPython:
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_answers_the_prompt_with_numpy_s_tokens(
        self, firmware, numpy_s_answer, record_property, split, cards_run
    ):
        card_image = firmware(IMAGE) if cards_run == "Zephyr" else None
        started = time.perf_counter()

        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=CARDS, card_image=card_image, scale_up=True
            ) as served,
        ):
            tokens, sent = the_host_answers(served.sockets, split)

        seconds = time.perf_counter() - started
        record_property(
            "report", report(split, cards_run, seconds, tokens, sent)
        )
        assert tokens == numpy_s_answer


def the_host_answers(sockets, split):
    """What this process, as the cards' host, has them answer, and what
    each card sent across the scale-up link: as the blade's host does.

    It brings the cards and the switch at `sockets` up, then the fabric,
    and runs the model split as `split` says.
    """
    with connect_to_the_blade(sockets, memory_per_card=SHARE) as blade:
        fabric = FabricManager(blade.switch, blade.cards)
        blade.host.carry_out(fabric.bring_up(IDS))
        tokens = blade.host.carry_out(
            transformer.answer(
                blade.cards,
                programs(split, transformer.Transformer()),
                transformer.encode(PROMPT),
                TOKENS,
            )
        )
        return transformer.decode(tokens), blade.host.carry_out(
            fabric.traffic()
        )


def report(split, cards_run, seconds, tokens, sent):
    """What a run says in the test report: its wall time, its tokens, and
    what each card sent across the scale-up link."""
    return "\n".join(
        [
            f"🧦 the blade from this machine's Python, {split}, cards on "
            f"{cards_run}: {seconds:.2f} s by the wall clock, tokens {tokens}",
            *(
                f"   card{number or ''}: {each.writes} writes, "
                f"{each.atomics} atomics, {each.reads} reads, "
                f"{each.bytes} bytes"
                for number, each in enumerate(sent)
            ),
        ]
    )
