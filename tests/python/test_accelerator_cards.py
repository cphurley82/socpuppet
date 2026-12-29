"""Four accelerator cards on one host, each beneath a root port of its own.

    host ══ root port 0 ══ card 0
         ══ root port 1 ══ card 1
         ══ root port 2 ══ card 2
         ══ root port 3 ══ card 3

The host finds every card by scanning, gives each a window of its own for
its registers and an interrupt number of its own, and has a `Card` for
each from the 🧵 runtime. Every test runs twice: with 🎭 the Python
stand-in for the cards' firmware, and with the Zephyr application on each
card's own CPU.
"""

import numpy as np
import pytest

import socpuppet as sp
from accelerator_mlp import OUTPUT_LENGTH, Mlp, an_input, from_floats
from socpuppet.boards.accelerator import (
    DEVICE_ID,
    VENDOR_ID,
    accelerator,
    bring_up_the_cards,
    scripted_firmware,
)
from socpuppet.boards.scripted_host import MSI_BASE, ROOT_PORTS_ECAM_BASE
from socpuppet.components import MsiReceiver

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
CARDS = 4


@pytest.fixture(params=["the stand-in", "Zephyr"])
def four_cards_run(request, firmware):
    """Runs `steps(cards)` as the host, with each of four cards open, in
    the order the host found them. Returns what the steps return.

    Every test that asks for this runs twice: with 🎭 the stand-in for the
    cards' firmware, and with the Zephyr application on each card.
    """
    image = firmware(IMAGE) if request.param == "Zephyr" else None

    def run(steps):
        returned = []

        def host():
            cards = yield from bring_up_the_cards()
            returned.append((yield from steps(cards)))

        board = accelerator(
            host=host,
            cards=CARDS,
            firmware=(
                None
                if image
                else [scripted_firmware().script for _ in range(CARDS)]
            ),
        )
        board.platform.build()
        if image:
            for card in board.cards:
                board.platform.load_elf(image, via=card.cpu.socket)
        # Four firmwares boot side by side in a few milliseconds of
        # simulated time, and answer a request in less.
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        (value,) = returned
        return value

    return run


@pytest.mark.platform
class TestAHostWithFourCards:
    def test_finds_each_beneath_a_root_port_of_its_own(self):
        found = []

        def host():
            pci = sp.PcieHost(ecam=ROOT_PORTS_ECAM_BASE)
            found.extend((yield from pci.scan()))

        board = accelerator(
            host=host,
            cards=CARDS,
            firmware=[scripted_firmware().script for _ in range(CARDS)],
        )
        board.platform.build()

        board.platform.run()

        cards = [
            f
            for f in found
            if (f.vendor_id, f.device_id) == (VENDOR_ID, DEVICE_ID)
        ]
        # 🎓 A host scanning beneath each bridge before along the bus
        # numbers the bus beneath root port n as n + 1.
        assert [(card.bus, card.device) for card in cards] == [
            (1, 0),
            (2, 0),
            (3, 0),
            (4, 0),
        ]

    def test_each_interrupts_the_host_with_a_number_of_its_own(self):
        # 🎓 The MSI receiver takes a message's data as the number of what
        # interrupted, so four cards told the same number could not be
        # told apart.
        def host():
            for card in (yield from bring_up_the_cards()):
                yield from card.identify()

        board = accelerator(
            host=host,
            cards=CARDS,
            firmware=[scripted_firmware().script for _ in range(CARDS)],
            trace=True,
        )
        board.platform.build()

        board.platform.run()

        assert len(set(numbers_sent_to_the_receiver(board.platform.trace))) == (
            CARDS
        )

    def test_each_of_a_cards_users_interrupts_it_with_a_number_of_its_own(
        self,
    ):
        channels = 2

        numbers = numbers_that_interrupt_for_every_user_of(CARDS, channels)

        assert len(numbers) == CARDS * (1 + channels)
        assert len(set(numbers)) == len(numbers)

    def test_users_share_the_receivers_numbers_once_they_have_gone_round(
        self,
    ):
        channels = MsiReceiver.NUMBERS // CARDS

        numbers = numbers_that_interrupt_for_every_user_of(CARDS, channels)

        assert set(numbers) == set(range(MsiReceiver.NUMBERS))

    def test_each_says_a_serial_number_no_other_has_its_device_number(
        self, four_cards_run
    ):
        def steps(cards):
            serials = []
            for card in cards:
                serials.append((yield from card.identify()).serial_number)
            return serials

        assert four_cards_run(steps) == [0, 1, 2, 3]

    def test_each_runs_a_program_of_its_own_and_gets_numpys_answer(
        self, four_cards_run
    ):
        mlps = [Mlp(seed=card) for card in range(CARDS)]
        x = an_input(seed=99)

        def steps(cards):
            outputs = []
            for card, mlp in zip(cards, mlps, strict=True):
                handle = yield from card.load(mlp.program.image())
                outputs.append((yield from card.run(handle, x, OUTPUT_LENGTH)))
            return outputs

        outputs = four_cards_run(steps)

        for output, mlp in zip(outputs, mlps, strict=True):
            np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))

    def test_runs_on_all_four_at_once_and_each_answer_reaches_its_own_card(
        self, four_cards_run
    ):
        mlps = [Mlp(seed=card) for card in range(CARDS)]
        inputs = [an_input(seed=card) for card in range(CARDS)]

        def steps(cards):
            handles = []
            for card, mlp in zip(cards, mlps, strict=True):
                handles.append((yield from card.load(mlp.program.image())))
            # Every card is given a job before the host waits for any, and
            # it waits for the last card's first.
            jobs = []
            for card, handle, x in zip(cards, handles, inputs, strict=True):
                jobs.append((yield from card.execute(handle, x, OUTPUT_LENGTH)))
            outputs = {}
            for number in reversed(range(CARDS)):
                outputs[number] = yield from cards[number].wait(jobs[number])
            return [outputs[number] for number in range(CARDS)]

        outputs = four_cards_run(steps)

        for output, mlp, x in zip(outputs, mlps, inputs, strict=True):
            np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))

    def test_one_closed_leaves_the_others_programs_where_they_were(
        self, four_cards_run
    ):
        mlp = Mlp(seed=0)
        x = an_input(seed=1)

        def steps(cards):
            handles = []
            for card in cards:
                handles.append((yield from card.load(mlp.program.image())))
            yield from cards[1].close()
            outputs = []
            for number in (0, 2, 3):
                outputs.append(
                    (
                        yield from cards[number].run(
                            handles[number], x, OUTPUT_LENGTH
                        )
                    )
                )
            return outputs

        outputs = four_cards_run(steps)

        for output in outputs:
            np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))


def numbers_that_interrupt_for_every_user_of(cards, channels):
    """The number each user of each card interrupts its host with.

    A card's users are whoever has the card itself, and one on each of its
    `channels`. Each has the card answer it once, one after another.
    """

    def host():
        for card in (yield from bring_up_the_cards()):
            users = [card]
            for _ in range(channels):
                users.append((yield from card.open_channel()))
            for user in users:
                before = len(numbers_sent_to_the_receiver(board.platform.trace))
                yield from user.identify()
                (number,) = numbers_sent_to_the_receiver(board.platform.trace)[
                    before:
                ]
                numbers.append(number)

    numbers = []
    board = accelerator(
        host=host,
        cards=cards,
        firmware=[scripted_firmware().script for _ in range(cards)],
        channels=channels,
        trace=True,
    )
    board.platform.build()
    board.platform.run()
    return numbers


def numbers_sent_to_the_receiver(trace):
    """The numbers the host's MSI receiver was sent, in the order sent."""
    return [
        int.from_bytes(record.data, "little")
        for record in trace
        if record.command == "write" and record.address == MSI_BASE
    ]
