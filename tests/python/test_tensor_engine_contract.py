"""The tensor engine's contract: what the card's firmware can count on.

Whatever carries the steps out, 🎭 the stand-in or a real core with firmware
of its own, the card's CPU meets the same registers and the same list of
descriptors (docs/models/tensor-engine.md). A script plays the CPU here
(card_with_an_engine.py), and every test runs once for each engine in
tensor_engines.py. The arithmetic is in test_tensor_operations_contract.py,
and what is the stand-in's alone in test_tensor_engine_stand_in.py.
"""

import itertools
from dataclasses import replace

import pytest

import socpuppet as sp
from card_with_an_engine import (
    DONE,
    ENGINE_BASE,
    LIST,
    MEMORY_SIZE,
    NOBODY,
    NOWHERE,
    STILL_BUSY,
    TENSORS,
    WINDOW,
    WINDOW_LENGTH,
    At,
    CardWithAnEngine,
    Step,
    refused,
    reset_it_alone,
)
from socpuppet.regs import tensor_descriptor, tensor_engine
from socpuppet.tensor_operations import (
    COPY,
    GATHER,
    MATMUL,
    OPERATIONS,
    SELECT,
)
from tensor_engines import (
    ATOMICS,
    CRASHES,
    OWN_RESET,
    REMOTE,
    SIGNS_OF_LIFE,
    WAIT,
)

pytest_plugins = ["tensor_engine_fixtures"]

#: Copies are what the lists here are made of.
pytestmark = [pytest.mark.platform, pytest.mark.engine_needs(COPY)]

STATUS = tensor_engine.STATUS
BUSY = tensor_engine.STATUS_BUSY
DONE_BIT = tensor_engine.STATUS_DONE
ERROR_BIT = tensor_engine.STATUS_ERROR
ALL_ONES = 0xFFFF_FFFF

#: Four tensors of a word each, apart from each other.
A, B, C, D = (At(TENSORS + 0x100 * place) for place in range(4))
#: A word that nothing has added to yet, and where a wait or an atomic on it
#: puts what it saw.
FLAG, SEEN = At(TENSORS + 0x1000), At(TENSORS + 0x1100)
#: The same places seen by the peer's window's offsets.
THEIRS, ALSO_THEIRS = At(0x20, in_peer=True), At(0x40, in_peer=True)
SPAM, EGGS = 0x5A5A_1975, 0x0BAD_C0DE
#: Where the engine's long step has its tensors, and how far apart. The first
#: word is what a wait waits for.
LONG, LONG_APART = TENSORS + 0x4000, 0x8000

#: An operation that no engine has.
NO_SUCH_OPERATION = max(OPERATIONS) + 1000


def copy(source, to, **options):
    """A step that copies one tensor."""
    return Step(COPY, [source], to, **options)


def one_that_fails():
    """A step no engine can carry out."""
    return Step(NO_SUCH_OPERATION, [A], B)


def add_to(word, value, old=SEEN, **options):
    """A step that adds to a word, atomically."""
    return Step(
        tensor_descriptor.OPERATION_ATOMIC_ADD, [word], old, [value], **options
    )


def swap(word, *, new, expected, old=SEEN, **options):
    """A step that compares a word and swaps it, atomically."""
    return Step(
        tensor_descriptor.OPERATION_COMPARE_AND_SWAP,
        [word],
        old,
        [new, expected],
        **options,
    )


def wait_for(word, at_least, seen=SEEN):
    """A step that waits for a word."""
    return Step(tensor_descriptor.OPERATION_WAIT, [word], seen, [at_least])


def in_window(place):
    """Where the script finds a word of the peer's window."""
    return WINDOW + place.address


def look_at(*places):
    """Reads the words at `places` of the card's memory."""
    found = []
    for place in places:
        found.append((yield sp.read32(place.address)))
    return found


class TestAnEngineAtPowerOn:
    def test_every_register_reads_as_zero(self, card):
        def every_register():
            values = []
            for register in range(
                tensor_engine.COMMAND, tensor_engine.FAULT + 4, 4
            ):
                values.append((yield from card.read(register)))
            return values

        assert set(card.play(every_register())) == {0}

    def test_the_interrupt_line_is_low(self, card):
        assert not card.play(card.is_interrupted())


class TestTheEnginesRegisters:
    def test_the_lists_place_and_length_read_back_as_they_were_written(
        self, card
    ):
        def part():
            yield from card.write(tensor_engine.LIST_ADDRESS, SPAM)
            yield from card.write(tensor_engine.LIST_LENGTH, EGGS)
            address = yield from card.read(tensor_engine.LIST_ADDRESS)
            return address, (yield from card.read(tensor_engine.LIST_LENGTH))

        assert card.play(part()) == (SPAM, EGGS)

    def test_only_done_and_error_can_be_let_interrupt(self, card):
        def part():
            yield from card.write(tensor_engine.INTERRUPT_ENABLE, ALL_ONES)
            return (yield from card.read(tensor_engine.INTERRUPT_ENABLE))

        assert card.play(part()) == (
            tensor_engine.INTERRUPT_ENABLE_DONE
            | tensor_engine.INTERRUPT_ENABLE_ERROR
        )

    def test_a_debugger_reads_them(self, card):
        card.play(card.write(tensor_engine.LIST_ADDRESS, SPAM))

        seen = card.platform.peek32(ENGINE_BASE + tensor_engine.LIST_ADDRESS)

        assert seen == SPAM

    def test_a_debugger_cannot_write_them(self, card):
        with pytest.raises(LookupError):
            card.platform.poke32(ENGINE_BASE + tensor_engine.LIST_ADDRESS, SPAM)

    @pytest.mark.parametrize(
        ("register", "value"),
        [
            pytest.param(tensor_engine.COMMAND, 0xBAD, id="no such command"),
            pytest.param(tensor_engine.FAILED_AT, 0, id="FAILED_AT"),
            pytest.param(tensor_engine.FAULT, 0, id="FAULT"),
        ],
    )
    def test_a_write_that_means_nothing_is_refused_on_the_bus(
        self, card, register, value
    ):
        with pytest.raises(sp.BusError):
            card.play(card.write(register, value))


class TestWhenAListHasBeenCarriedOut:
    def test_the_status_is_done_with_no_fault(self, card):
        assert card.play(card.carry_out([copy(A, B)])) == DONE

    def test_the_command_reads_as_zero(self, card):
        def part():
            yield from card.carry_out([copy(A, B)])
            return (yield from card.read(tensor_engine.COMMAND))

        assert card.play(part()) == 0

    @pytest.mark.parametrize(
        ("list_of", "bit"),
        [
            pytest.param([copy(A, B)], DONE_BIT, id="DONE"),
            pytest.param([one_that_fails()], ERROR_BIT, id="ERROR"),
        ],
    )
    def test_a_one_written_to_its_status_bit_clears_it_and_a_zero_does_not(
        self, card, list_of, bit
    ):
        def part():
            yield from card.carry_out(list_of)
            yield from card.write(STATUS, ALL_ONES & ~bit)
            kept = yield from card.read(STATUS)
            yield from card.write(STATUS, bit)
            return kept, (yield from card.read(STATUS))

        assert card.play(part()) == (bit, 0)

    def test_the_next_list_is_another_that_the_registers_say(self, card):
        elsewhere = LIST + 0x1000

        def part():
            yield sp.write32(A.address, SPAM)
            yield from card.carry_out([copy(A, B)])
            ended = yield from card.carry_out([copy(B, C)], at=elsewhere)
            return ended, (yield from look_at(C))

        assert card.play(part()) == (DONE, [SPAM])


class TestTheInterruptLine:
    @pytest.mark.parametrize(
        ("list_of", "enabled"),
        [
            pytest.param(
                [copy(A, B)],
                tensor_engine.INTERRUPT_ENABLE_DONE,
                id="DONE",
            ),
            pytest.param(
                [one_that_fails()],
                tensor_engine.INTERRUPT_ENABLE_ERROR,
                id="ERROR",
            ),
        ],
    )
    def test_rises_as_a_list_ends_and_falls_as_the_status_is_cleared(
        self, card, list_of, enabled
    ):
        def part():
            yield from card.write(tensor_engine.INTERRUPT_ENABLE, enabled)
            before = yield from card.is_interrupted()
            yield from card.carry_out(list_of)
            ended = yield from card.is_interrupted()
            yield from card.write(STATUS, ALL_ONES)
            return before, ended, (yield from card.is_interrupted())

        assert card.play(part()) == (False, True, False)

    def test_wakes_a_cpu_that_waits_for_it(self, card):
        def part():
            yield from card.write(
                tensor_engine.INTERRUPT_ENABLE,
                tensor_engine.INTERRUPT_ENABLE_DONE,
            )
            yield from card.start([copy(A, B)])
            yield sp.wait_irq(timeout=card.engine.patience)
            return (yield from card.how_it_ended())

        assert card.play(part()) == DONE

    def test_stays_low_for_a_bit_that_is_not_enabled(self, card):
        def part():
            yield from card.write(
                tensor_engine.INTERRUPT_ENABLE,
                tensor_engine.INTERRUPT_ENABLE_DONE,
            )
            yield from card.carry_out([one_that_fails()])
            return (yield from card.is_interrupted())

        assert not card.play(part())

    def test_follows_the_enable_after_the_list_has_ended(self, card):
        def part():
            yield from card.carry_out([one_that_fails()])
            yield from card.write(
                tensor_engine.INTERRUPT_ENABLE,
                tensor_engine.INTERRUPT_ENABLE_ERROR,
            )
            enabled = yield from card.is_interrupted()
            yield from card.write(tensor_engine.INTERRUPT_ENABLE, 0)
            return enabled, (yield from card.is_interrupted())

        assert card.play(part()) == (True, False)


class TestAListOfManySteps:
    def test_is_carried_out_in_order(self, card):
        # Each step takes the last one's result, so what was in the first
        # place reaches the last only in order. A model's step is hundreds.
        steps = 1000
        places = [At(TENSORS + 4 * place) for place in range(steps + 1)]

        def part():
            yield sp.write32(places[0].address, SPAM)
            ended = yield from card.carry_out(
                [
                    copy(place, after)
                    for place, after in itertools.pairwise(places)
                ]
            )
            return ended, (yield from look_at(places[steps]))

        assert card.play(part()) == (DONE, [SPAM])


class TestAnEmptyList:
    def test_is_an_error_at_step_0(self, card):
        assert card.play(card.carry_out([])) == refused(at=0)


#: The last word of the card's memory, with what starts there and goes on
#: past the memory's end.
OVER_THE_END = At(NOWHERE - 4, 8)

#: Steps that cannot be carried out, for a reason of the step's own.
REFUSED_STEPS = [
    pytest.param(one_that_fails(), id="no such operation"),
    pytest.param(copy(At(NOWHERE), B), id="an operand where nothing answers"),
    pytest.param(
        copy(OVER_THE_END, At(B.address, 8)),
        id="an operand that goes on past the memory's end",
    ),
    pytest.param(
        Step(MATMUL, [A, At(NOWHERE)], B, [1, 1, 1]),
        id="a second operand where nothing answers",
        marks=pytest.mark.engine_needs(MATMUL),
    ),
    pytest.param(copy(A, At(NOWHERE)), id="a result where nothing answers"),
    pytest.param(
        copy(At(A.address, 8), OVER_THE_END),
        id="a result that goes on past the memory's end",
    ),
    pytest.param(
        copy(At(A.address, 8), At(0xFFFF_FFFC, 8)),
        id="a result that goes on past the address map's end",
    ),
    # One that has three, as it should, so that the count alone is wrong.
    pytest.param(
        Step(SELECT, [A, C, D], B, [1, 1], operands_said=4),
        id="more than three operands",
        marks=pytest.mark.engine_needs(SELECT),
    ),
    pytest.param(
        # In 16 bits, or in 8, it is one operand, as it should be.
        copy(A, B, operands_said=(1 << 16) + 1),
        id="far more than three operands",
    ),
    pytest.param(
        copy(A, At(B.address, 8)), id="a result longer than the operation's"
    ),
    pytest.param(
        copy(At(A.address, 8), B), id="a result shorter than the operation's"
    ),
    pytest.param(
        Step(tensor_descriptor.OPERATION_ATOMIC_ADD, [A, C], B, [1]),
        id="an atomic on two operands",
        marks=pytest.mark.engine_needs(ATOMICS),
    ),
    pytest.param(
        add_to(At(A.address, 8), 1, old=B),
        id="an atomic on more than a word",
        marks=pytest.mark.engine_needs(ATOMICS),
    ),
    pytest.param(
        add_to(A, 1, old=At(B.address, 8)),
        id="an atomic whose result is more than a word",
        marks=pytest.mark.engine_needs(ATOMICS),
    ),
    pytest.param(
        add_to(At(NOWHERE), 1, old=B),
        id="an atomic on a word where nothing answers",
        marks=pytest.mark.engine_needs(ATOMICS),
    ),
    # Each wait is for a word that is big enough already, so an engine that
    # took it would not wait.
    pytest.param(
        Step(tensor_descriptor.OPERATION_WAIT, [A, C], B, [0]),
        id="a wait on two operands",
        marks=pytest.mark.engine_needs(WAIT),
    ),
    pytest.param(
        wait_for(At(A.address, 8), 0, seen=B),
        id="a wait for more than a word",
        marks=pytest.mark.engine_needs(WAIT),
    ),
    pytest.param(
        wait_for(A, 0, seen=At(B.address, 8)),
        id="a wait whose result is more than a word",
        marks=pytest.mark.engine_needs(WAIT),
    ),
    pytest.param(
        wait_for(At(NOWHERE), 0, seen=B),
        id="a wait for a word where nothing answers",
        marks=pytest.mark.engine_needs(WAIT),
    ),
    pytest.param(
        wait_for(A._replace(in_peer=True), 0, seen=B),
        id="a wait for a word that is said to be a peer's",
        marks=pytest.mark.engine_needs(WAIT),
    ),
]


class TestAStepThatCannotBeCarriedOut:
    """The second of three steps. The first and the last copy A."""

    BEFORE, AFTER = At(TENSORS + 0x2000), At(TENSORS + 0x2100)

    def in_the_middle(self, step):
        return [copy(A, self.BEFORE), step, copy(A, self.AFTER)]

    @pytest.mark.parametrize("step", REFUSED_STEPS)
    def test_ends_the_list_in_an_error_that_says_it_was_that_step(
        self, card, step
    ):
        ended = card.play(card.carry_out(self.in_the_middle(step)))

        assert ended == refused(tensor_engine.FAULT_STEP, at=1)

    @pytest.mark.parametrize("step", REFUSED_STEPS)
    def test_writes_nothing_and_only_the_steps_before_it_are_done(
        self, card, step
    ):
        memory = bytes(range(1, 252)) * (MEMORY_SIZE // 251)
        tensors = memory[: NOWHERE - TENSORS]
        expected = bytearray(tensors)
        before = self.BEFORE.address - TENSORS
        expected[before : before + 4] = tensors[:4]

        def part():
            yield sp.write(TENSORS, tensors)
            yield from card.carry_out(self.in_the_middle(step))
            return (yield sp.read(TENSORS, len(tensors)))

        assert_same_bytes(card.play(part()), expected)

    def test_leaves_the_engine_ready_for_the_next_list(self, card):
        def part():
            yield from card.carry_out(self.in_the_middle(one_that_fails()))
            return (yield from card.carry_out([copy(A, B)]))

        assert card.play(part()) == DONE

    @pytest.mark.parametrize(
        "address",
        [
            pytest.param(NOWHERE, id="where nothing answers"),
            pytest.param(NOWHERE - 32, id="half in the memory"),
        ],
    )
    def test_may_be_one_whose_descriptor_cannot_be_read(self, card, address):
        ended = card.play(card.start_and_end(address, 1))

        assert ended == refused(tensor_engine.FAULT_STEP, at=0)

    def test_may_be_one_past_the_memorys_end_in_a_list_that_began_inside(
        self, card
    ):
        last = NOWHERE - tensor_descriptor.SIZE

        def part():
            yield sp.write32(A.address, SPAM)
            yield sp.write(last, copy(A, B).descriptor())
            ended = yield from card.start_and_end(last, 2)
            return ended, (yield from look_at(B))

        assert card.play(part()) == (
            refused(tensor_engine.FAULT_STEP, at=1),
            [SPAM],
        )


@pytest.mark.engine_needs(GATHER)
class TestTheLongestOperand:
    """256 MiB: a table with one row taken from it, by its index."""

    COLUMNS = 1024
    ROWS = 256 * 1024 * 1024 // (4 * COLUMNS)

    def ended_with_a_table_of(self, engine, rows):
        card = CardWithAnEngine(engine, memory_size=0x1200_0000)
        table = At(TENSORS + 0x1_0000, rows * self.COLUMNS * 4)
        row = At(TENSORS + 0x100, self.COLUMNS * 4)
        return card.play(
            card.carry_out(
                [Step(GATHER, [table, A], row, [rows, self.COLUMNS])]
            )
        )

    def test_is_256_mib(self, engine):

        assert self.ended_with_a_table_of(engine, self.ROWS) == DONE

    def test_is_no_longer_than_that(self, engine):

        assert self.ended_with_a_table_of(engine, self.ROWS + 1) == refused()


class TestACopy:
    def test_of_more_than_256_mib_is_refused(self, engine):
        # No shape says how long it is, as one does of the two around here.
        card = CardWithAnEngine(engine, memory_size=0x1200_0000)
        tensor = At(TENSORS, 256 * 1024 * 1024 + 4)

        assert card.play(card.carry_out([copy(tensor, tensor)])) == refused()


@pytest.mark.engine_needs(GATHER)
class TestTheLongestResult:
    """256 MiB: a table's one row, taken again and again."""

    COLUMNS = 1024
    TIMES = 256 * 1024 * 1024 // (4 * COLUMNS)

    def ended_with_the_row_taken(self, engine, times):
        card = CardWithAnEngine(engine, memory_size=0x1200_0000)
        row = At(TENSORS + 0x100, self.COLUMNS * 4)
        # The memory is zeros at first, so each index is the one row's.
        indices = At(TENSORS + 0x1_0000, times * 4)
        result = At(TENSORS + 0x10_0000, times * self.COLUMNS * 4)
        return card.play(
            card.carry_out(
                [Step(GATHER, [row, indices], result, [1, self.COLUMNS])]
            )
        )

    def test_is_256_mib(self, engine):
        assert self.ended_with_the_row_taken(engine, self.TIMES) == DONE

    def test_is_no_longer_than_that(self, engine):
        assert self.ended_with_the_row_taken(engine, self.TIMES + 1) == (
            refused()
        )


@pytest.mark.engine_needs(ATOMICS)
class TestAnAtomicOnAWordOfTheCardsOwn:
    @pytest.mark.parametrize(
        ("was", "added", "becomes"),
        [
            pytest.param(5, 3, 8, id="adds"),
            pytest.param(5, ALL_ONES, 4, id="wraps at 32 bits"),
        ],
    )
    def test_add_adds_and_answers_with_the_words_old_value(
        self, card, was, added, becomes
    ):
        def part():
            yield sp.write32(FLAG.address, was)
            ended = yield from card.carry_out([add_to(FLAG, added)])
            return ended, (yield from look_at(FLAG, SEEN))

        assert card.play(part()) == (DONE, [becomes, was])

    @pytest.mark.parametrize(
        ("expected", "becomes"),
        [
            pytest.param(SPAM, EGGS, id="was what the step expected"),
            pytest.param(SPAM + 1, SPAM, id="was not"),
        ],
    )
    def test_compare_and_swap_swaps_only_a_word_that_was_what_it_expected(
        self, card, expected, becomes
    ):
        def part():
            yield sp.write32(FLAG.address, SPAM)
            ended = yield from card.carry_out(
                [swap(FLAG, new=EGGS, expected=expected)]
            )
            return ended, (yield from look_at(FLAG, SEEN))

        assert card.play(part()) == (DONE, [becomes, SPAM])

    def test_is_refused_if_its_result_is_where_nothing_answers(self, card):
        step = add_to(FLAG, 1, old=At(NOWHERE))

        assert card.play(card.carry_out([step])) == refused()

    def test_leaves_the_word_alone_if_its_result_is_where_nothing_answers(
        self, card
    ):
        def part():
            yield sp.write32(FLAG.address, SPAM)
            yield from card.carry_out([add_to(FLAG, 1, old=At(NOWHERE))])
            return (yield from look_at(FLAG))

        assert card.play(part()) == [SPAM]

    @pytest.mark.engine_needs(REMOTE)
    def test_leaves_the_word_alone_if_its_result_is_outside_a_peers_window(
        self, joined_card
    ):
        card = joined_card
        outside = At(WINDOW_LENGTH, in_peer=True)

        def part():
            yield sp.write32(FLAG.address, 5)
            ended = yield from card.carry_out([add_to(FLAG, 3, old=outside)])
            return ended, (yield from look_at(FLAG))

        assert card.play(part()) == (
            refused(tensor_engine.FAULT_OUTSIDE_WINDOW),
            [5],
        )

    def test_loses_no_add_of_another_cards_to_the_same_word(self, joined_card):
        card = joined_card
        mine = 50

        def part():
            yield sp.write32(FLAG.address, 0)
            yield from card.start([add_to(FLAG, 1)] * mine)
            theirs = 0
            while (yield from card.read(STATUS)) & BUSY or theirs < mine:
                yield from card.the_other_adds(FLAG.address, 1)
                theirs += 1
                yield sp.wait(sp.ns(100))
            return theirs, (yield from look_at(FLAG))

        theirs, (total,) = card.play(part())

        assert total == mine + theirs


@pytest.mark.engine_needs(WAIT)
class TestAStepThatWaitsForAWord:
    def test_goes_on_at_once_if_the_word_is_big_enough(self, card):
        def part():
            yield sp.write32(FLAG.address, 7)
            ended = yield from card.carry_out([wait_for(FLAG, 7)])
            return ended, (yield from look_at(SEEN))

        assert card.play(part()) == (DONE, [7])

    def test_compares_the_word_as_a_number_that_is_never_negative(self, card):
        def part():
            yield sp.write32(FLAG.address, ALL_ONES)
            return (yield from card.carry_out([wait_for(FLAG, 1)]))

        assert card.play(part()) == DONE

    def test_holds_the_list_until_the_word_is_big_enough(self, card):
        def part():
            yield from a_wait_begins(card, at_least=2)
            yield sp.write32(FLAG.address, 1)
            yield from card.a_while()
            too_small = yield from look_at(D)
            status = yield from card.read(STATUS)
            yield sp.write32(FLAG.address, 3)
            ended = yield from card.until_ended()
            return too_small, status, ended, (yield from look_at(SEEN, D))

        too_small, status, ended, after = card.play(part())

        assert (too_small, status) == ([0], BUSY)
        assert (ended, after) == (DONE, [3, SPAM])

    def test_hears_another_card_add_to_the_word(self, joined_card):
        card = joined_card

        def part():
            yield from a_wait_begins(card, at_least=2)
            for _ in range(2):
                yield from card.the_other_adds(FLAG.address, 1)
            ended = yield from card.until_ended()
            return ended, (yield from look_at(SEEN))

        assert card.play(part()) == (DONE, [2])


class TestWhileAListIsBeingCarriedOut:
    def test_the_status_is_busy_whatever_is_written_to_it(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.write(STATUS, ALL_ONES)
            return (yield from card.read(STATUS))

        assert card.play(part()) == BUSY

    def test_the_status_says_nothing_of_the_list_before(self, card):
        def part():
            yield from card.carry_out([one_that_fails()])
            yield from a_long_step_begins(card)
            return (yield from card.read(STATUS))

        assert card.play(part()) == BUSY

    def test_another_run_is_refused_on_the_bus(self, card):
        card.play(a_long_step_begins(card))

        with pytest.raises(sp.BusError):
            card.play(
                card.write(tensor_engine.COMMAND, tensor_engine.COMMAND_RUN)
            )


@pytest.mark.engine_needs(SIGNS_OF_LIFE)
class TestAnEnginesSignsOfLife:
    """PROGRESS: the step it is at, and a beat."""

    def look(self, card):
        return card.play(card.read(tensor_engine.PROGRESS))

    def test_read_as_zero_with_no_list(self, card):
        before = self.look(card)
        card.play(card.carry_out([copy(A, B), copy(B, C)]))

        assert (before, self.look(card)) == (0, 0)

    def test_cannot_be_written(self, card):
        with pytest.raises(sp.BusError):
            card.play(card.write(tensor_engine.PROGRESS, 0))

    def test_say_which_step_it_is_at(self, card):
        # The long one is the second.
        card.play(a_long_step_begins(card))

        assert self.look(card) & tensor_engine.PROGRESS_STEP_MASK == 1

    def test_change_every_10_ms_for_as_long_as_a_step_lasts(self, card):
        card.play(a_long_step_begins(card))
        # A look each millisecond, for longer than the beat has numbers for.
        seen = []
        for _ in range(300):
            seen.append(self.look(card))
            card.platform.run(sp.ms(1))

        assert all(a != b for a, b in zip(seen, seen[10:], strict=False))
        # Nor does what they were come round again in less than 200 ms.
        said = [value for value, _ in itertools.groupby(seen[:200])]
        assert len(said) == len(set(said))

    def test_read_as_zero_once_a_list_that_took_long_has_ended(self, card):
        card.play(a_long_step_begins(card))
        card.platform.run(sp.ms(10))
        card.play(card.abort())
        card.play(card.until_ended())

        assert self.look(card) == 0


class TestAnAbort:
    def test_ends_the_list_in_the_middle_of_a_step(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.abort()
            return (yield from card.until_ended())

        assert card.play(part()) == refused(tensor_engine.FAULT_ABORTED, at=1)

    def test_is_heard_within_10_ms(self, card):
        def part():
            yield from a_long_step_begins(card)
            # A while into the step, not as it begins.
            yield sp.wait(sp.ms(5))
            yield from card.abort()
            yield sp.wait(sp.ms(10))
            return (yield from card.how_it_ended())

        assert card.play(part()) == refused(tensor_engine.FAULT_ABORTED, at=1)

    def test_leaves_the_steps_before_done_and_the_rest_not(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.abort()
            yield from card.until_ended()
            # Nor does the word that a wait was for start them again.
            yield sp.write32(LONG, 1)
            yield from card.a_while()
            return (yield from look_at(B, D))

        assert card.play(part()) == [SPAM, 0]

    def test_interrupts_as_any_error_does(self, card):
        def part():
            yield from card.write(
                tensor_engine.INTERRUPT_ENABLE,
                tensor_engine.INTERRUPT_ENABLE_ERROR,
            )
            yield from a_long_step_begins(card)
            before = yield from card.is_interrupted()
            yield from card.abort()
            yield from card.until_ended()
            return before, (yield from card.is_interrupted())

        assert card.play(part()) == (False, True)

    def test_does_not_stop_the_next_list(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.abort()
            yield from card.until_ended()
            return (yield from card.carry_out([copy(A, B), copy(B, C)]))

        assert card.play(part()) == DONE

    def test_with_no_list_to_stop_does_nothing(self, card):
        def part():
            yield from card.carry_out([copy(A, B)])
            yield from card.abort()
            unchanged = yield from card.how_it_ended()
            ended = yield from card.carry_out([copy(A, B), copy(B, C)])
            return unchanged, ended

        assert card.play(part()) == (DONE, DONE)


class TestAReset:
    def test_puts_every_register_back_as_at_power_on(self, card):
        written = (
            tensor_engine.INTERRUPT_ENABLE,
            tensor_engine.LIST_ADDRESS,
            tensor_engine.LIST_LENGTH,
        )

        def part():
            yield from card.carry_out([copy(A, B), one_that_fails()])
            yield from card.write(tensor_engine.INTERRUPT_ENABLE, ERROR_BIT)
            yield from card.reset()
            values = []
            for register in written:
                values.append((yield from card.read(register)))
            return values, (yield from card.how_it_ended())

        assert card.play(part()) == ([0, 0, 0], (0, 0, 0))

    def test_lowers_the_interrupt_line(self, card):
        def part():
            yield from card.write(tensor_engine.INTERRUPT_ENABLE, ERROR_BIT)
            yield from card.carry_out([one_that_fails()])
            before = yield from card.is_interrupted()
            yield from card.reset()
            return before, (yield from card.is_interrupted())

        assert card.play(part()) == (True, False)


class TestAResetInTheMiddleOfAList:
    def test_stops_it_and_says_nothing_of_how_it_went(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.reset()
            yield from card.a_while()
            return (yield from card.how_it_ended())

        assert card.play(part()) == (0, 0, 0)

    def test_leaves_the_steps_that_were_not_done_undone(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.reset()
            yield sp.write32(LONG, 1)
            yield from card.a_while()
            return (yield from look_at(B, D))

        assert card.play(part()) == [SPAM, 0]

    def test_leaves_the_engine_ready_for_the_next_list(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.reset()
            yield sp.write32(A.address, EGGS)
            ended = yield from card.carry_out([copy(A, C)])
            return ended, (yield from look_at(C))

        assert card.play(part()) == (DONE, [EGGS])

    @pytest.mark.parametrize(
        "after",
        [
            pytest.param(sp.ns(500), id="while the reset is held"),
            pytest.param(sp.ns(1100), id="just after it"),
        ],
    )
    def test_loses_no_list_that_the_cpu_gives_it_soon_after(self, card, after):
        # The engine may not have looked up from its step since the reset
        # rose.
        def part():
            yield from a_long_step_begins(card)
            yield from card.ask_for_a_reset()
            yield sp.wait(after)
            yield sp.write32(A.address, EGGS)
            ended = yield from card.carry_out([copy(A, C)])
            return ended, (yield from look_at(C))

        assert card.play(part()) == (DONE, [EGGS])


HELD = tensor_engine.RESET_HELD


@pytest.mark.engine_needs(OWN_RESET)
class TestAnEnginesOwnReset:
    def test_reads_as_what_was_written_to_it(self, card):
        def part():
            found = [(yield from card.read(tensor_engine.RESET))]
            for value in (ALL_ONES, 0):
                yield from card.write(tensor_engine.RESET, value)
                found.append((yield from card.read(tensor_engine.RESET)))
            return found

        assert card.play(part()) == [0, HELD, 0]

    @pytest.mark.parametrize("let_go", [False, True], ids=["held", "let go"])
    def test_puts_every_other_register_back_as_at_power_on(self, card, let_go):
        def part():
            yield from card.write(tensor_engine.INTERRUPT_ENABLE, ERROR_BIT)
            yield from card.carry_out([copy(A, B), one_that_fails()])
            yield from card.write(tensor_engine.RESET, HELD)
            if let_go:
                yield from card.write(tensor_engine.RESET, 0)
            values = []
            for register in range(
                tensor_engine.COMMAND, tensor_engine.RESET, 4
            ):
                values.append((yield from card.read(register)))
            return values, (yield from card.is_interrupted())

        values, interrupted = card.play(part())

        assert set(values) == {0}
        assert not interrupted

    @pytest.mark.parametrize(
        ("register", "value"),
        [
            (tensor_engine.COMMAND, tensor_engine.COMMAND_RUN),
            (tensor_engine.COMMAND, tensor_engine.COMMAND_ABORT),
            (tensor_engine.STATUS, ALL_ONES),
            (tensor_engine.INTERRUPT_ENABLE, ERROR_BIT),
            (tensor_engine.LIST_ADDRESS, LIST),
            (tensor_engine.LIST_LENGTH, 1),
        ],
    )
    def test_has_a_write_to_another_register_refused_while_it_is_held(
        self, card, register, value
    ):
        card.play(card.write(tensor_engine.RESET, HELD))

        with pytest.raises(sp.BusError):
            card.play(card.write(register, value))

    def test_lets_go_of_an_engine_that_takes_the_next_list(self, card):
        def part():
            yield from card.carry_out([one_that_fails()])
            yield from reset_it_alone(card)
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([copy(A, B)])
            return ended, (yield from look_at(B))

        assert card.play(part()) == (DONE, [SPAM])

    def test_lets_go_of_an_engine_that_refuses_an_empty_list(self, card):
        # What the firmware asks an engine, to hear whether it is well.
        def part():
            yield from reset_it_alone(card)
            return (yield from card.carry_out([]))

        assert card.play(part()) == refused(at=0)

    def test_is_cleared_by_the_cards_reset(self, card):
        def part():
            yield from card.write(tensor_engine.RESET, HELD)
            yield from card.reset()
            held = yield from card.read(tensor_engine.RESET)
            return held, (yield from card.carry_out([copy(A, B)]))

        assert card.play(part()) == (0, DONE)


@pytest.mark.engine_needs(OWN_RESET)
class TestAnEnginesOwnResetInTheMiddleOfAList:
    def test_that_is_let_go_and_was_not_held_does_nothing(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.write(tensor_engine.RESET, 0)
            yield sp.wait(sp.ms(5))
            return (yield from card.read(STATUS))

        assert card.play(part()) == BUSY

    def test_stops_it_and_says_nothing_of_how_it_went(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from card.write(tensor_engine.RESET, HELD)
            yield from card.a_while()
            held = yield from card.how_it_ended()
            yield from card.write(tensor_engine.RESET, 0)
            yield from card.a_while()
            return held, (yield from card.how_it_ended())

        assert card.play(part()) == ((0, 0, 0), (0, 0, 0))

    def test_leaves_the_steps_that_were_not_done_undone(self, card):
        def part():
            yield from a_long_step_begins(card)
            yield from reset_it_alone(card)
            yield sp.write32(LONG, 1)
            yield from card.a_while()
            return (yield from look_at(B, D))

        assert card.play(part()) == [SPAM, 0]

    def test_loses_no_list_that_the_cpu_gives_it_at_once(self, card):
        # The engine has not looked up from its step since.
        def part():
            yield from a_long_step_begins(card)
            yield from reset_it_alone(card)
            yield sp.write32(A.address, EGGS)
            ended = yield from card.carry_out([copy(A, C)])
            return ended, (yield from look_at(C, D))

        assert card.play(part()) == (DONE, [EGGS, 0])

    def test_leaves_the_cards_other_engines_at_their_lists(self, engine):
        card = CardWithAnEngine(engine, engines=2)
        other = card.of(1)

        def part():
            yield from a_long_step_begins(other)
            yield from a_long_step_begins(card)
            yield from reset_it_alone(card)
            mended = yield from card.carry_out([copy(A, C)])
            still = yield from other.how_it_ended()
            # It is as well as it says: it hears the CPU, and goes on.
            yield from other.abort()
            stopped = yield from other.until_ended()
            return mended, still, stopped, (yield from other.carry_out([]))

        assert card.play(part()) == (
            DONE,
            STILL_BUSY,
            refused(tensor_engine.FAULT_ABORTED, at=1),
            refused(at=0),
        )


@pytest.mark.engine_needs(CRASHES)
class TestAnEngineThatHasCrashed:
    """In the second of three steps: the first copies A to B, and the third
    to D."""

    @pytest.fixture
    def engine_that_crashes(self, engine):
        return replace(engine, **engine.crash.changes)

    @pytest.fixture
    def card(self, engine_that_crashes):
        return CardWithAnEngine(engine_that_crashes)

    def it_crashes(self, card):
        """The CPU's part that has it crash. Returns how the list ended."""
        crash = card.engine.crash
        yield sp.write32(A.address, SPAM)
        for place in (B, D):
            yield sp.write32(place.address, 0)
        return (
            yield from card.carry_out(
                [
                    copy(A, B),
                    Step(crash.operation, [], C, crash.parameters),
                    copy(A, D),
                ]
            )
        )

    def test_says_so_and_at_which_step(self, card):
        ended = card.play(self.it_crashes(card))

        assert ended == refused(tensor_engine.FAULT_TRAPPED, at=1)

    def test_has_done_the_steps_before_and_not_the_rest(self, card):
        def part():
            yield from self.it_crashes(card)
            yield from card.a_while()
            return (yield from look_at(B, D))

        assert card.play(part()) == [SPAM, 0]

    def test_interrupts_as_any_error_does(self, card):
        def part():
            yield from card.write(tensor_engine.INTERRUPT_ENABLE, ERROR_BIT)
            yield from self.it_crashes(card)
            return (yield from card.is_interrupted())

        assert card.play(part())

    def test_takes_no_other_list(self, card):
        def part():
            yield from self.it_crashes(card)
            # What firmware does with a list that has ended.
            yield from card.write(STATUS, ALL_ONES)
            yield from card.abort()
            yield from card.write(tensor_engine.LIST_ADDRESS, LIST)
            yield from card.write(tensor_engine.LIST_LENGTH, 1)

        card.play(part())

        with pytest.raises(sp.BusError):
            card.play(
                card.write(tensor_engine.COMMAND, tensor_engine.COMMAND_RUN)
            )

    @pytest.mark.parametrize(
        "reset",
        [
            pytest.param(
                reset_it_alone,
                marks=pytest.mark.engine_needs(OWN_RESET),
                id="its own",
            ),
            pytest.param(CardWithAnEngine.reset, id="the card's"),
        ],
    )
    def test_is_mended_by_a_reset(self, card, reset):
        def part():
            yield from self.it_crashes(card)
            yield from reset(card)
            said = yield from card.how_it_ended()
            ended = yield from card.carry_out([copy(A, C)])
            return said, ended, (yield from look_at(C))

        assert card.play(part()) == ((0, 0, 0), DONE, [SPAM])

    def test_leaves_the_cards_other_engines_well(self, engine_that_crashes):
        card = CardWithAnEngine(engine_that_crashes, engines=2)
        other = card.of(1)

        def part():
            yield from self.it_crashes(card)
            ended = yield from other.carry_out([copy(A, C)])
            return ended, (yield from look_at(C))

        assert card.play(part()) == (DONE, [SPAM])


@pytest.mark.parametrize(
    "step",
    [
        # Each address is one of the card's own memory too, where an engine
        # that took no notice of REMOTE would find it.
        pytest.param(copy(A._replace(in_peer=True), B), id="an operand"),
        pytest.param(copy(A, B._replace(in_peer=True)), id="the result"),
        pytest.param(
            add_to(A._replace(in_peer=True), 1, old=B),
            id="an atomic's word",
            marks=pytest.mark.engine_needs(ATOMICS),
        ),
    ],
)
class TestAStepForAnotherCardOnACardWithNoPort:
    """⚠️ Every engine refuses it, one that has no `REMOTE` yet as well."""

    def test_is_refused_as_outside_a_window(self, card, step):
        ended = card.play(card.carry_out([step]))

        assert ended == refused(tensor_engine.FAULT_OUTSIDE_WINDOW)


@pytest.mark.engine_needs(REMOTE)
class TestAStepWhoseTensorsAreInAnotherCardsMemory:
    def test_reads_an_operand_from_the_peers_window(self, joined_card):
        card = joined_card

        def part():
            yield sp.write32(in_window(THEIRS), SPAM)
            ended = yield from card.carry_out([copy(THEIRS, B)])
            return ended, (yield from look_at(B))

        assert card.play(part()) == (DONE, [SPAM])

    def test_writes_its_result_to_the_peers_window(self, joined_card):
        card = joined_card

        def part():
            yield sp.write32(A.address, SPAM)
            ended = yield from card.carry_out([copy(A, THEIRS)])
            return ended, (yield sp.read32(in_window(THEIRS)))

        assert card.play(part()) == (DONE, SPAM)

    @pytest.mark.engine_needs(SELECT)
    @pytest.mark.parametrize("remote", [0, 1, 2])
    def test_reads_only_the_operands_it_says_are_the_peers(
        self, joined_card, remote
    ):
        # Which of two numbers, by a truth. Each address is in both cards'
        # memory, and what is there in the wrong one would change the answer.
        card = joined_card
        places = [At(0x20), At(0x40), At(0x60)]
        ours = [place.address + TENSORS for place in places]
        operands = [
            At(place.address, in_peer=True) if index == remote else At(address)
            for index, (place, address) in enumerate(
                zip(places, ours, strict=True)
            )
        ]
        right, wrong = (1, SPAM, EGGS), (0, 0, 0)

        def part():
            for index, place in enumerate(places):
                here, there = (
                    (wrong, right) if index == remote else (right, wrong)
                )
                yield sp.write32(ours[index], here[index])
                yield sp.write32(in_window(place), there[index])
            ended = yield from card.carry_out(
                [Step(SELECT, operands, B, [1, 1])]
            )
            return ended, (yield from look_at(B))

        assert card.play(part()) == (DONE, [SPAM])

    def test_goes_across_the_link_as_one_read_and_one_write(self, joined_card):
        card = joined_card

        def part():
            yield from card.carry_out([copy(THEIRS, B), copy(B, ALSO_THEIRS)])
            return (yield from card.crossed())

        assert card.play(part()) == (1, 1, 0)


@pytest.mark.engine_needs(REMOTE, ATOMICS)
class TestAnAtomicOnAWordOfAnotherCards:
    def test_add_adds_there_and_answers_with_the_words_old_value(
        self, joined_card
    ):
        card = joined_card

        def part():
            yield sp.write32(in_window(THEIRS), 5)
            ended = yield from card.carry_out([add_to(THEIRS, 3)])
            word = yield sp.read32(in_window(THEIRS))
            return ended, word, (yield from look_at(SEEN))

        assert card.play(part()) == (DONE, 8, [5])

    @pytest.mark.parametrize(
        ("expected", "becomes"),
        [
            pytest.param(SPAM, EGGS, id="was what the step expected"),
            pytest.param(SPAM + 1, SPAM, id="was not"),
        ],
    )
    def test_compare_and_swap_swaps_only_a_word_that_was_what_it_expected(
        self, joined_card, expected, becomes
    ):
        card = joined_card

        def part():
            yield sp.write32(in_window(THEIRS), SPAM)
            ended = yield from card.carry_out(
                [swap(THEIRS, new=EGGS, expected=expected)]
            )
            word = yield sp.read32(in_window(THEIRS))
            return ended, word, (yield from look_at(SEEN))

        assert card.play(part()) == (DONE, becomes, [SPAM])

    def test_can_leave_the_words_old_value_there_too(self, joined_card):
        card = joined_card

        def part():
            yield sp.write32(in_window(THEIRS), 5)
            ended = yield from card.carry_out(
                [add_to(THEIRS, 3, old=ALSO_THEIRS)]
            )
            return ended, (yield sp.read32(in_window(ALSO_THEIRS)))

        assert card.play(part()) == (DONE, 5)

    def test_leaves_the_word_alone_if_its_result_is_where_nothing_answers(
        self, joined_card
    ):
        card = joined_card

        def part():
            yield sp.write32(in_window(THEIRS), 5)
            ended = yield from card.carry_out(
                [add_to(THEIRS, 3, old=At(NOWHERE))]
            )
            return ended, (yield sp.read32(in_window(THEIRS)))

        assert card.play(part()) == (refused(), 5)

    def test_is_one_atomic_on_the_link_and_not_a_read_and_a_write(
        self, joined_card
    ):
        card = joined_card

        def part():
            yield from card.carry_out(
                [add_to(THEIRS, 1), swap(THEIRS, new=2, expected=1)]
            )
            return (yield from card.crossed())

        assert card.play(part()) == (0, 0, 2)


#: What starts inside the peer's window and goes on past its end.
OVER_THEIR_END = At(WINDOW_LENGTH - 4, 8, in_peer=True)
EIGHT = At(A.address, 8)


@pytest.mark.engine_needs(REMOTE)
class TestAStepThatAnotherCardOrTheLinkRefuses:
    ON_ANOTHER_CARD = pytest.mark.parametrize(
        "step",
        [
            pytest.param(lambda **to: copy(THEIRS, B, **to), id="a read"),
            pytest.param(lambda **to: copy(A, THEIRS, **to), id="a write"),
            pytest.param(
                lambda **to: add_to(THEIRS, 1, **to),
                id="an atomic",
                marks=pytest.mark.engine_needs(ATOMICS),
            ),
        ],
    )

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param(copy(OVER_THEIR_END, EIGHT), id="a read"),
            pytest.param(copy(EIGHT, OVER_THEIR_END), id="a write"),
            pytest.param(
                add_to(At(WINDOW_LENGTH, in_peer=True), 1),
                id="an atomic",
                marks=pytest.mark.engine_needs(ATOMICS),
            ),
        ],
    )
    def test_outside_the_window_says_so(self, joined_card, step):
        ended = joined_card.play(joined_card.carry_out([copy(A, B), step]))

        assert ended == refused(tensor_engine.FAULT_OUTSIDE_WINDOW, at=1)

    @ON_ANOTHER_CARD
    def test_with_the_window_closed_says_it_is_outside_it(
        self, joined_card, step
    ):
        card = joined_card

        def part():
            yield from card.close_the_others_window()
            return (yield from card.carry_out([copy(A, B), step()]))

        assert card.play(part()) == refused(
            tensor_engine.FAULT_OUTSIDE_WINDOW, at=1
        )

    @ON_ANOTHER_CARD
    def test_to_an_id_that_no_route_leads_to_says_so(self, joined_card, step):
        ended = joined_card.play(
            joined_card.carry_out([copy(A, B), step(peer=NOBODY)])
        )

        assert ended == refused(tensor_engine.FAULT_NO_ROUTE, at=1)

    @ON_ANOTHER_CARD
    def test_from_a_card_with_no_id_says_there_is_no_route(self, engine, step):
        card = CardWithAnEngine(engine, joined=True)
        card.play(card.join(my_id=None))

        ended = card.play(card.carry_out([copy(A, B), step()]))

        assert ended == refused(tensor_engine.FAULT_NO_ROUTE, at=1)

    @ON_ANOTHER_CARD
    def test_over_a_link_that_is_down_says_so(self, joined_card, step):
        card = joined_card

        def part():
            yield from card.take_the_others_link_down()
            return (yield from card.carry_out([copy(A, B), step()]))

        assert card.play(part()) == refused(tensor_engine.FAULT_LINK_DOWN, at=1)

    @pytest.mark.parametrize(
        "step",
        [
            pytest.param(copy(OVER_THEIR_END, EIGHT), id="a read"),
            pytest.param(copy(EIGHT, OVER_THEIR_END), id="a write"),
        ],
    )
    def test_writes_nothing_and_the_step_after_it_is_not_done(
        self, joined_card, step
    ):
        card = joined_card
        their_end = WINDOW + WINDOW_LENGTH - 4
        here, there = b"spam" * 2, b"eggs" * 2

        def part():
            yield sp.write(EIGHT.address, here)
            yield sp.write(their_end, there)
            yield from card.carry_out([step, copy(A, D)])
            return (
                (yield sp.read(EIGHT.address, 8)),
                (yield sp.read(their_end, 8)),
                (yield from look_at(D)),
            )

        assert card.play(part()) == (here, there, [0])

    def test_leaves_no_fault_behind_for_the_next_list(self, joined_card):
        card = joined_card

        def part():
            yield from card.carry_out([copy(THEIRS, B, peer=NOBODY)])
            return (yield from card.carry_out([copy(THEIRS, B)]))

        assert card.play(part()) == DONE


def a_long_step_begins(card):
    """The CPU's part that starts a list whose second step is long, and goes
    on once the first is done: it copies SPAM from A to B, and the third
    copies it to D, which is zero."""
    long = card.engine.long_step
    *operands, result = (
        At(LONG + place * LONG_APART, length)
        for place, length in enumerate(
            [*long.operand_lengths, long.result_length]
        )
    )
    yield sp.write32(A.address, SPAM)
    for address in (B.address, D.address, LONG):
        yield sp.write32(address, 0)
    yield from card.start(
        [
            copy(A, B),
            Step(long.operation, operands, result, long.parameters),
            copy(A, D),
        ]
    )
    yield from card.until_word(B.address, SPAM)


def a_wait_begins(card, *, at_least=1):
    """The CPU's part that starts a list whose second step waits for FLAG,
    and goes on once the first is done: it copies SPAM from A to B, and the
    third copies it to D. FLAG, SEEN and D are zeros."""
    yield sp.write32(A.address, SPAM)
    for place in (B, FLAG, SEEN, D):
        yield sp.write32(place.address, 0)
    yield from card.start([copy(A, B), wait_for(FLAG, at_least), copy(A, D)])
    yield from card.until_word(B.address, SPAM)


def assert_same_bytes(found, expected):
    """Fails with where two long pieces of memory first differ."""
    if found == expected:
        return
    at = next(
        index
        for index, (one, other) in enumerate(zip(found, expected, strict=True))
        if one != other
    )
    pytest.fail(
        f"The memory at {TENSORS + at:#x} is {found[at : at + 16].hex(' ')}, "
        f"and should be {bytes(expected[at : at + 16]).hex(' ')}."
    )
