"""An accelerator card with several engines: its hardware.

Each engine is the one tensor engine a card has always had, and keeps its
contract. What is tested here is how a card is put together that has 1 to 16 of
them (docs/models/card-engines.md, "What the hardware has to do"). No firmware
is in the way: a script is the card's CPU, on the card's bus.
"""

import struct

import pytest

import socpuppet as sp
from card_with_an_engine import (
    DONE,
    MEMORY_BASE,
    NOBODY,
    TENSORS,
    WINDOW,
    WINDOW_LENGTH,
    At,
    Step,
    refused,
)
from card_with_engines import CardWithEngines
from socpuppet.boards.accelerator import (
    FRONTEND_BASE,
    accelerator,
    scripted_firmware,
)
from socpuppet.boards.accelerator_card import add_accelerator_function
from socpuppet.boards.cpu_kit import PLIC_BASE
from socpuppet.boards.scripted_host import idle_host
from socpuppet.regs import (
    accelerator_frontend,
    tensor_descriptor,
    tensor_engine,
)
from socpuppet.tensor_operations import COPY

BUSY = tensor_engine.STATUS_BUSY
#: The interrupt controller's registers, as the RISC-V PLIC specification has
#: them: a word for each source, a bit for each, and what is claimed.
PLIC_PRIORITY = PLIC_BASE
PLIC_ENABLE = PLIC_BASE + 0x2000
PLIC_CLAIM = PLIC_BASE + 0x20_0004
#: What each engine's interrupt is numbered, on a card with all sixteen.
SOURCES = [3, *range(7, 22)]
#: A word that a list waits for, and one that nobody ever writes.
FLAG = At(TENSORS)
NEVER = At(TENSORS + 4)
#: Words for the engines' results, and what is to be copied there.
SPAM, EGGS = 0x5BA3_5BA3, 0xE665_E665
#: Which step is an engine's first of its own, in `all_begin_at_once`: before
#: it they all wait.
FIRST = 1


def list_of(number):
    """Where engine `number`'s list of steps goes: each has its own."""
    return MEMORY_BASE + number * 0x1000


def word_of(number, word=0):
    """One of the words in the card's memory that are engine `number`'s."""
    return At(TENSORS + 0x1000 + number * 0x100 + word * 4)


def wait_for(word, seen):
    """A step that waits until `word` is 1."""
    return Step(tensor_descriptor.OPERATION_WAIT, [word], seen, [1])


def copy(source, to, **options):
    return Step(COPY, [source], to, **options)


def add_one(word, *, old):
    return Step(tensor_descriptor.OPERATION_ATOMIC_ADD, [word], old, [1])


@pytest.mark.platform
class TestEachEngine:
    @pytest.mark.parametrize("engines", [1, 2, 16])
    def test_has_registers_of_its_own_four_kib_after_the_last_ones(
        self, engines
    ):
        card = CardWithEngines(engines)

        def part():
            for number in range(engines):
                yield from card.of(number).write(
                    tensor_engine.LIST_ADDRESS, list_of(number)
                )
            found = []
            for number in range(engines):
                found.append(
                    (
                        yield from card.of(number).read(
                            tensor_engine.LIST_ADDRESS
                        )
                    )
                )
            return found

        assert card.play(part()) == [list_of(n) for n in range(engines)]

    @pytest.mark.parametrize("engines", [1, 2, 15])
    def test_is_the_last_with_nothing_where_one_more_would_be(self, engines):
        card = CardWithEngines(engines)

        with pytest.raises(sp.BusError):
            card.play(card.of(engines).read(tensor_engine.STATUS))

    def test_works_beside_another_on_the_memory_they_share(self):
        card = CardWithEngines(2)
        first, second = card.of(0), card.of(1)
        spam, spams_copy, seen = (word_of(0, word) for word in range(3))
        eggs, eggs_copy, one = (word_of(1, word) for word in range(3))

        def part():
            for word, value in ((spam, SPAM), (eggs, EGGS), (one, 1)):
                yield sp.write32(word.address, value)
            yield from first.start(
                [wait_for(FLAG, seen), copy(spam, spams_copy)], at=list_of(0)
            )
            seconds = yield from second.carry_out(
                [copy(eggs, eggs_copy)], at=list_of(1)
            )
            meanwhile = yield from first.read(tensor_engine.STATUS)
            # What the first waits for is the second's to write.
            yield from second.carry_out([copy(one, FLAG)], at=list_of(1))
            firsts = yield from first.until_ended()
            return (
                seconds,
                meanwhile,
                firsts,
                (yield sp.read32(spams_copy.address)),
                (yield sp.read32(eggs_copy.address)),
            )

        assert card.play(part()) == (DONE, BUSY, DONE, SPAM, EGGS)

    def test_does_its_arithmetic_with_the_cards_table_of_operations(self):
        operation, answer = 7, b"spam"
        card = CardWithEngines(
            3, operations={operation: lambda operands, parameters: answer}
        )

        def part():
            found = []
            for number in range(3):
                yield from card.of(number).carry_out(
                    [Step(operation, [FLAG], word_of(number))]
                )
                found.append((yield sp.read(word_of(number).address, 4)))
            return found

        assert card.play(part()) == [answer] * 3

    @pytest.mark.parametrize("engines", [1, 2, 3])
    def test_is_reset_with_the_card(self, engines):
        card = CardWithEngines(engines)

        def all_at_work():
            for number in range(engines):
                yield from card.of(number).start(
                    [wait_for(NEVER, word_of(number))], at=list_of(number)
                )
            return (yield from statuses())

        def statuses():
            found = []
            for number in range(engines):
                found.append(
                    (yield from card.of(number).read(tensor_engine.STATUS))
                )
            return found

        before = card.play(all_at_work())
        card.reset_the_card()

        assert before == [BUSY] * engines
        assert card.play(statuses()) == [0] * engines

    def test_is_reset_alone_while_the_others_work_on(self):
        card = CardWithEngines(3)
        sick, others = card.of(1), (card.of(0), card.of(2))

        def part():
            for number in range(3):
                yield from card.of(number).start(
                    [wait_for(FLAG, word_of(number))], at=list_of(number)
                )
            yield from sick.write(tensor_engine.RESET, tensor_engine.RESET_HELD)
            held = []
            for number in range(3):
                held.append(
                    (yield from card.of(number).read(tensor_engine.STATUS))
                )
            yield sp.write32(FLAG.address, 1)
            ended = []
            for each in others:
                ended.append((yield from each.until_ended()))
            yield from sick.write(tensor_engine.RESET, 0)
            sicks = yield from sick.carry_out(
                [copy(FLAG, word_of(1, 1))], at=list_of(1)
            )
            return held, ended, sicks

        assert card.play(part()) == ([BUSY, 0, BUSY], [DONE, DONE], DONE)


@pytest.mark.platform
class TestTheEnginesThatShareACardsPort:
    @pytest.mark.parametrize("engines", [2, 16])
    def test_each_reach_the_peer_with_accesses_that_arrive_whole(self, engines):
        card = CardWithEngines(engines, joined=True)
        length = 0x40
        sent = [bytes([0x11 + n]) * length for n in range(engines)]

        def part():
            yield from card.join()
            for number, tensor in enumerate(sent):
                yield sp.write(word_of(number).address, tensor)
            yield from all_begin_at_once(
                card,
                engines,
                lambda n: copy(
                    At(word_of(n).address, length),
                    At(n * length, length, in_peer=True),
                ),
            )
            return (yield sp.read(WINDOW, engines * length))

        assert card.play(part()) == b"".join(sent)

    def test_add_to_one_word_of_the_peers_and_lose_no_update(self):
        engines, adds = 4, 5
        card = CardWithEngines(engines, joined=True)
        counter = At(0, in_peer=True)

        def turn(add):
            """The word that says that each engine may make its `add`th."""
            return At(TENSORS + 0x100 + add * 4)

        def part():
            yield from card.join()
            for number in range(engines):
                steps = []
                for add in range(adds):
                    steps += [
                        wait_for(turn(add), word_of(number, 0x30)),
                        add_one(counter, old=word_of(number, add)),
                    ]
                yield from card.of(number).start(steps, at=list_of(number))
            for add in range(adds):
                yield sp.write32(turn(add).address, 1)
                # An engine that waits looks again every microsecond.
                yield sp.wait(sp.us(3))
            olds = []
            for number in range(engines):
                read = yield sp.read(word_of(number).address, adds * 4)
                olds.append(struct.unpack(f"<{adds}I", read))
            return (yield sp.read32(WINDOW)), olds

        total, olds = card.play(part())

        assert total == engines * adds
        assert sorted(sum(olds, ())) == list(range(engines * adds))
        # They took turns: no engine's adds all came before another's.
        assert all(max(each) - min(each) >= adds for each in olds)

    def test_each_hear_of_their_own_refusals_and_of_no_other(self):
        card = CardWithEngines(3, joined=True)
        there = At(0, in_peer=True)
        past_the_window = At(WINDOW_LENGTH, in_peer=True)

        def part():
            yield from card.join()
            steps = [
                copy(word_of(0), there, peer=NOBODY),
                copy(word_of(1), there),
                copy(word_of(2), past_the_window),
            ]
            return (yield from all_begin_at_once(card, 3, lambda n: steps[n]))

        assert card.play(part()) == [
            refused(tensor_engine.FAULT_NO_ROUTE, at=FIRST),
            DONE,
            refused(tensor_engine.FAULT_OUTSIDE_WINDOW, at=FIRST),
        ]


def all_begin_at_once(card, engines, *steps):
    """The CPU's part: engine n carries out `step(n)` for each of `steps`, and
    all of them wait for one word before the first. Returns how each ended."""
    for number in range(engines):
        yield from card.of(number).start(
            [
                wait_for(FLAG, word_of(number, 0x30)),
                *(step(number) for step in steps),
            ],
            at=list_of(number),
        )
    yield sp.write32(FLAG.address, 1)
    ended = []
    for number in range(engines):
        ended.append((yield from card.of(number).until_ended()))
    return ended


class TestACardsInterruptController:
    @pytest.mark.platform
    @pytest.mark.parametrize("engines", [1, 2, 16])
    def test_hears_each_engine_on_a_source_of_its_own(self, engines, tmp_path):
        card = CardWithEngines(engines, asleep=tmp_path)

        def part():
            for source in range(1, 32):
                yield sp.write32(PLIC_PRIORITY + source * 4, 1)
            yield sp.write32(PLIC_ENABLE, 0xFFFF_FFFE)
            heard = []
            for number in range(engines):
                engine = card.of(number)
                yield from engine.write(
                    tensor_engine.INTERRUPT_ENABLE, tensor_engine.STATUS_DONE
                )
                yield from engine.carry_out([copy(FLAG, word_of(number))])
                yield sp.wait(sp.ns(10))
                heard.append((yield sp.read32(PLIC_CLAIM)))
                yield from engine.write(tensor_engine.INTERRUPT_ENABLE, 0)
                yield sp.wait(sp.ns(10))
                yield sp.write32(PLIC_CLAIM, heard[-1])
                # It was heard on that source, and on no other.
                assert (yield sp.read32(PLIC_CLAIM)) == 0
            return heard

        assert card.play(part()) == SOURCES[:engines]


class TestACardsFrontend:
    @pytest.mark.platform
    @pytest.mark.parametrize("engines", [1, 2, 16])
    def test_tells_the_cpu_how_many_engines_there_are(self, engines):
        card = CardWithEngines(engines)

        def part():
            return (
                yield sp.read32(FRONTEND_BASE + accelerator_frontend.CONTROL)
            )

        assert card.play(part()) == (
            accelerator_frontend.CONTROL_ERRORS
            | engines << accelerator_frontend.CONTROL_ENGINES_SHIFT
        )


class TestACardDescribed:
    def test_has_one_engine_unless_it_is_asked_for_more(self):
        card = add_accelerator_function(sp.Platform())

        assert card.engines == (card.engine,)

    @pytest.mark.parametrize("engines", [-1, 0, 17])
    def test_with_a_number_of_engines_it_has_no_room_for_is_refused(
        self, engines
    ):
        with pytest.raises(ValueError, match=rf"{engines} engines.*1 to 16"):
            add_accelerator_function(sp.Platform(), engines=engines)

    def test_has_dsp_engines_in_place_of_the_stand_ins_if_asked_for(self):
        card = add_accelerator_function(
            sp.Platform(), engines=2, engines_are_dsps=True
        )

        assert [type(each.component) for each in card.engines] == [
            sp.DspEngine
        ] * 2

    def test_lets_each_dsp_engine_touch_its_memory_and_nothing_else(self):
        card = add_accelerator_function(
            sp.Platform(),
            engines=2,
            engines_are_dsps=True,
            memory_size=0x1_0000,
        )

        engines = [each.component for each in card.engines]
        assert {(each.memory_base, each.memory_size) for each in engines} == {
            (MEMORY_BASE, 0x1_0000)
        }

    def test_with_dsp_engines_and_a_table_of_operations_is_refused(self):
        with pytest.raises(ValueError, match="firmware of its own"):
            add_accelerator_function(
                sp.Platform(), engines_are_dsps=True, operations={}
            )

    def test_on_a_board_with_others_has_as_many_as_each_of_them(self):
        board = accelerator(
            host=idle_host,
            cards=2,
            firmware=[scripted_firmware().script for _ in range(2)],
            engines=3,
        )

        assert [len(card.engines) for card in board.cards] == [3, 3]
