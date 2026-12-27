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
stand-in for their firmware and on their Zephyr firmware, in one process
and each in a process of its own (`cores=`). Each run's wall
time and what crossed the scale-up link go into the test report; no test
asserts on a wall time. They need a build with libvfio-user.

The blade's scenarios run from here too, each with the same host's steps
as in the simulation (`socpuppet.blade_scenarios.play`): the faults are
writes to the cards' and the switch's registers, and a wait for an
interrupt is a wait for any card's or the switch's. 💡 Here the cards'
clocks run free of the host's, so where each run is when a fault comes
depends on the moment more than it does in one kernel: the tests assert
only what is so whatever the moment, and what the host said goes into the
report.
"""

from __future__ import annotations

import tempfile
import time

import pytest

from card_with_a_cpu import boots_from_its_host, images_for
from cast import ROM_FOR_A_32_BIT_CPU
from counting_reads import ONLY_THE_RESET, CountingReads, idle_then_reset
from socpuppet import _core, transformer
from socpuppet.blade_scenarios import LATE, UNLUCKY, Faults, play
from socpuppet.boards.blade import CARDS, IDS
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.fabric_manager import FabricManager
from socpuppet.transformer import PROMPT, SPLITS, TOKENS, programs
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
    # 🧵 On one core, and on one for the switch and one for each card.
    @pytest.mark.parametrize("cores", [1, 1 + CARDS])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_answers_the_prompt_with_numpy_s_tokens(
        self, firmware, numpy_s_answer, record_property, split, cards_run, cores
    ):
        card_image = firmware(IMAGE) if cards_run == "Zephyr" else None
        started = time.perf_counter()

        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory,
                cards=CARDS,
                card_image=card_image,
                scale_up=True,
                cores=cores,
            ) as served,
        ):
            tokens, sent = the_host_answers(served.sockets, split)

        seconds = time.perf_counter() - started
        record_property(
            "report", report(split, cards_run, cores, seconds, tokens, sent)
        )
        assert tokens == numpy_s_answer


class TestWhenTheBladesManagerWaitsForTheSwitchsInterrupt:
    @pytest.mark.parametrize(
        "cores",
        [
            pytest.param(1, id="one process"),
            pytest.param(1 + CARDS, id="a process a card and the switch"),
        ],
    )
    def test_it_reads_nothing_while_no_link_changes_and_sees_a_card_reset(
        self, cores
    ):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=CARDS, scale_up=True, cores=cores
            ) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            switch = CountingReads(blade.switch)
            fabric = FabricManager(
                switch, blade.cards, interrupt=blade.host.interrupt
            )
            blade.host.carry_out(fabric.bring_up(IDS))
            watched = blade.host.carry_out(
                idle_then_reset(fabric, [switch], blade.cards[UNLUCKY].reset())
            )

        assert watched == ONLY_THE_RESET


class TestTheBladeFromThisMachinesPythonWhenThingsGoWrong:
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_link_down_mid_job_ends_every_cards_run_and_it_answers_again(
        self, play_from_here, numpy_s_answer, cards_run
    ):
        said = play_from_here("link down", cards_run)

        ended = [line for line in said if "'s run ended" in line]
        assert len(ended) == CARDS
        assert any("LINK_DOWN" in line for line in ended)
        assert any(
            line.startswith(f"did reset port {UNLUCKY}") for line in said
        )
        assert tokens_in(said) == [numpy_s_answer]

    @pytest.mark.parametrize("boots_from_host", [False, True])
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_card_reset_is_noticed_given_its_id_and_program_again(
        self, play_from_here, numpy_s_answer, cards_run, boots_from_host
    ):
        said = play_from_here(
            "card reset", cards_run, boots_from_host=boots_from_host
        )

        assert (
            f"saw card {UNLUCKY} was reset: its program's handle is stale"
            in said
        )
        assert f"did give card {UNLUCKY} its ID {IDS[UNLUCKY]:#x}" in said
        assert [line for line in said if line.startswith("did load")] == [
            f"did load card {UNLUCKY}'s program again"
        ]
        assert tokens_in(said) == [numpy_s_answer] * 2

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_card_reset_mid_job_ends_every_cards_run_and_it_answers_again(
        self, play_from_here, numpy_s_answer, cards_run
    ):
        said = play_from_here("card reset mid-job", cards_run)

        assert f"saw card {UNLUCKY}'s run was lost to a reset of its card" in (
            said
        )
        assert sum("'s run ended" in line for line in said) == CARDS - 1
        assert f"did give card {UNLUCKY} its ID {IDS[UNLUCKY]:#x}" in said
        assert tokens_in(said) == [numpy_s_answer]

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_route_to_nobody_ends_the_job_and_it_answers_after(
        self, play_from_here, numpy_s_answer, cards_run
    ):
        said = play_from_here("route to nobody", cards_run)

        ended = [line for line in said if "'s run ended" in line]
        assert [line.split(" at step ")[0] for line in ended] == [
            f"saw card {number}'s run ended "
            f"{'NO_ROUTE' if number == UNLUCKY else 'ABORTED'}"
            for number in range(CARDS)
        ]
        assert tokens_in(said) == [numpy_s_answer]

    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_a_late_card_is_brought_in_without_disturbing_the_others(
        self, play_from_here, numpy_s_answer, cards_run
    ):
        said = play_from_here("late card", cards_run)

        assert f"saw card {LATE} left out of the fabric" in said
        assert f"did give card {LATE} its ID {IDS[LATE]:#x}" in said
        assert (
            said.count("did all-reduce on cards 0, 1 and 2, as numpy adds") == 2
        )
        assert tokens_in(said) == [numpy_s_answer]


@pytest.fixture
def play_from_here(firmware, record_property):
    """Plays a scenario from this process, the cards served on the
    firmware named: returns what the host said, a line each.

    Zephyr's cards boot from their ROMs, as a card that is reset needs; or
    with `boots_from_host` this process boots either kind.
    """

    def run(scenario, cards_run, *, boots_from_host=False):
        zephyr = cards_run == "Zephyr"
        if boots_from_host:
            programs = boots_from_its_host(firmware, cards_run)
            images = images_for(firmware, cards_run)
        else:
            programs = {
                "card_image": firmware(IMAGE) if zephyr else None,
                "card_rom": firmware(ROM_FOR_A_32_BIT_CPU) if zephyr else None,
            }
            images = None
        said = []

        def say(line):
            said.append(line)
            yield from ()

        started = time.perf_counter()
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=CARDS, scale_up=True, **programs
            ) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE, images=images
            ) as blade,
        ):
            blade.host.carry_out(
                play(
                    scenario,
                    blade.cards,
                    FabricManager(
                        blade.switch,
                        blade.cards,
                        interrupt=blade.host.interrupt,
                    ),
                    Faults(blade.registers, blade.switch),
                    ids=IDS,
                    split="tensor parallel",
                    say=say,
                )
            )
        seconds = time.perf_counter() - started
        record_property(
            "report",
            "\n".join(
                [
                    f"🧦 the blade from this machine's Python, {scenario}, "
                    f"cards on {cards_run}: {seconds:.2f} s by the wall clock",
                    *(f"   {line}" for line in said),
                ]
            ),
        )
        return said

    return run


def tokens_in(said):
    """The tokens the host said the cards answered with, each time."""
    return [
        line.removeprefix("tokens ")
        for line in said
        if line.startswith("tokens ")
    ]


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
                programs(split, transformer.Transformer(), IDS),
                transformer.encode(PROMPT),
                TOKENS,
            )
        )
        return transformer.decode(tokens), blade.host.carry_out(
            fabric.traffic()
        )


def report(split, cards_run, cores, seconds, tokens, sent):
    """What a run says in the test report: its wall time, its tokens, and
    what each card sent across the scale-up link."""
    return "\n".join(
        [
            f"🧦 the blade from this machine's Python, {split}, cards on "
            f"{cards_run}, cores={cores}: {seconds:.2f} s by the wall clock, "
            f"tokens {tokens}",
            *(
                f"   card{number or ''}: {each.writes} writes, "
                f"{each.atomics} atomics, {each.reads} reads, "
                f"{each.bytes} bytes"
                for number, each in enumerate(sent)
            ),
        ]
    )
