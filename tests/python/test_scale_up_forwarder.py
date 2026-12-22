"""Three accelerator cards in an L, joined with no switch between them.

    host ══ root port 0 ══ a ─ forwarder ══ row ═════╗
         ══ root port 1 ══ b ─ forwarder ════════════╩══ column ══╗
         ══ root port 2 ══ c ─ forwarder ═════════════════════════╝

What card a sends to c, b's forwarder sends on in hardware, with b's
firmware and engine idle (docs/models/scale-up-forwarder.md). The test's
host is the fabric manager: it gives each card its ID and its table, through
the card's own PCIe function.

The tests on one kernel run twice: with 🎭 the Python stand-in for the
cards' firmware, and with the Zephyr application on each card's own CPU.
"""

import numpy as np
import pytest

import socpuppet as sp
from boards_of_several_socs import three_cards_in_an_l
from forwarding import (
    A_INPUT,
    A_S_PORT_TO_B,
    A_SENT,
    A_SENT_BYTES,
    ADDED,
    B_S_PORT_TO_C,
    C_SOURCE,
    CARDS,
    COLUMN,
    IDS,
    NEIGHBOURS,
    ROW,
    A,
    B,
    C,
    Refusal,
    a_reaches_c,
    bring_up_the_l,
    hold_down,
    last_refusal,
    of_port,
)
from socpuppet.boards.accelerator import (
    accelerator,
    add_accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    card_registers,
    scripted_firmware,
)
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.scale_up import connect_neighbours
from socpuppet.boards.scripted_host import add_scripted_host, idle_host
from socpuppet.errors import AcceleratorError
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.regs import accelerator_response, scale_up_forwarder

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
#: What a's program gives, and what it leaves in c's memory.
SUM = (A_INPUT + C_SOURCE).tolist()
LANDED = np.maximum(A_INPUT + C_SOURCE, 0).tolist()
#: As two_cards_run's in test_scale_up_link.py: far more than the firmware
#: takes, and an end to a run that would never finish.
LONG_ENOUGH = sp.ms(1000)


@pytest.fixture(params=["the stand-in", "Zephyr"])
def the_l_runs(request, firmware):
    """Runs `steps(cards, forwarders)` as the host of the L, once each card
    has its links up, its ID and its table. Returns what the steps return."""
    image = firmware(IMAGE) if request.param == "Zephyr" else None

    def run(steps):
        returned = []

        def host():
            cards = yield from bring_up_the_cards()
            forwarders = yield from bring_up_the_l(cards)
            returned.append((yield from steps(cards, forwarders)))

        platform, cards = the_l(host, scripted=image is None)
        platform.build()
        for card in cards.values() if image else ():
            load_firmware(platform, image, via=card.cpu.socket)
        platform.run_until(lambda: bool(returned), timeout=LONG_ENOUGH)
        assert returned, "The host's script did not get to its end."
        (value,) = returned
        return value

    return run


@pytest.mark.platform
class TestACardTwoLinksAwayThroughACardBetween:
    def test_a_program_reads_writes_and_adds_to_its_memory(self, the_l_runs):
        def steps(cards, forwarders):
            return (yield from a_reaches_c(cards))

        came_of_it = the_l_runs(steps)

        assert came_of_it.total == SUM
        assert came_of_it.landed == LANDED
        assert came_of_it.counter == ADDED

    def test_the_card_between_forwards_it_all_with_no_program_of_its_own(
        self, the_l_runs
    ):
        def steps(cards, forwarders):
            yield from a_reaches_c(cards)
            forwarded = yield from of_port(
                forwarders[B],
                scale_up_forwarder.PORT_FORWARDED,
                B_S_PORT_TO_C,
            )
            bytes_ = yield from of_port(
                forwarders[B],
                scale_up_forwarder.PORT_FORWARDED_BYTES,
                B_S_PORT_TO_C,
            )
            programs_on_b = (yield from cards[B].identify()).programs
            return programs_on_b, forwarded, bytes_

        programs_on_b, forwarded, forwarded_bytes = the_l_runs(steps)

        assert programs_on_b == 0
        assert forwarded == A_SENT
        assert forwarded_bytes == A_SENT_BYTES

    @pytest.mark.parametrize(
        ("holds_down", "port", "beyond"),
        [
            pytest.param(A, A_S_PORT_TO_B, False, id="the row's"),
            pytest.param(B, B_S_PORT_TO_C, True, id="the column's"),
        ],
    )
    def test_with_a_link_down_its_run_is_refused_and_its_forwarder_says_where(
        self, the_l_runs, holds_down, port, beyond
    ):
        def steps(cards, forwarders):
            yield from hold_down(forwarders[holds_down], port)
            with pytest.raises(AcceleratorError) as failure:
                yield from a_reaches_c(cards)
            # a's own accesses come in by its port 0.
            return failure.value.status, (
                yield from last_refusal(forwarders[A], 0)
            )

        status, refusal = the_l_runs(steps)

        assert status == accelerator_response.STATUS_LINK_DOWN
        assert refusal == Refusal(
            reason=scale_up_forwarder.PORT_REFUSED_REASON_LINK_DOWN,
            id=IDS[C],
            beyond=beyond,
        )


@pytest.mark.platform
class TestThreeCardsInAnLPlacedOntoCores:
    # With a core for each SoC, what a sends to c crosses two process
    # bridges, with b's process between them.
    @pytest.mark.parametrize("cores", [1, 4])
    def test_a_program_reaches_the_far_card_whatever_the_budget(self, cores):
        run = sp.run_on_cores(
            three_cards_in_an_l,
            cores=cores,
            until=lambda transcript: "done" in the_host_said(transcript),
        )

        assert the_host_said(run.transcript) == [
            f"sum {SUM}",
            f"landed {LANDED}",
            f"counter {ADDED}",
            "done",
        ]


@pytest.mark.platform
class TestACardWithNoNeighbours:
    def test_is_refused_a_search_for_its_forwarder_saying_it_has_none(self):
        def host():
            yield from bring_up_the_card()
            yield from forwarder_of(card_registers(0))

        board = accelerator(host=host, firmware=scripted_firmware().script)
        board.platform.build()

        with pytest.raises(LookupError, match="has no forwarder"):
            board.platform.run(LONG_ENOUGH)


class TestJoiningACardWithNoForwarderToANeighbour:
    def test_is_refused_and_the_error_says_how_to_give_it_one(self):
        board = accelerator(host=idle_host, cards=2)

        with pytest.raises(ValueError, match="neighbours="):
            connect_neighbours(
                board.platform, (board.cards[0], 1), (board.cards[1], 1)
            )


def the_l(host, *, scripted):
    """The L, with `host` as its host's script and, if `scripted`, 🎭 the
    stand-in for each card's firmware. Returns the platform and its cards by
    name."""
    platform = sp.Platform()
    scripted_host = add_scripted_host(
        platform,
        host,
        group=platform.group("host"),
        root_ports=True,
        devices=len(CARDS),
    )
    cards = {
        name: add_accelerator(
            platform,
            scripted_host.root_complex,
            group=platform.group(name),
            firmware=scripted_firmware().script if scripted else None,
            device=device,
            neighbours=NEIGHBOURS,
        )
        for device, name in enumerate(CARDS)
    }
    for (one, port), (other, far_port) in (ROW, COLUMN):
        connect_neighbours(
            platform, (cards[one], port), (cards[other], far_port)
        )
    return platform, cards


def the_host_said(transcript):
    """What the host's console has said, line by line."""
    return [line.text for line in transcript.lines if line.who == "host"]
