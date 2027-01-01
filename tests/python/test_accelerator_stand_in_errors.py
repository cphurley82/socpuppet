"""🎭 The stand-in for a card's firmware, at moments no other can be held at.

What any firmware does about its card's errors is a contract
(test_accelerator_errors_contract.py). What makes one of them give up is its
own affair: the stand-in does if its DMA engine never finishes a command. And
as it is a script, it can be stopped between two of its operations while
something goes wrong.
"""

import pytest

import socpuppet as sp
from card_programs import FLOAT, adding, waiting_for_nobody
from crashing_cards import OPERATIONS_THAT_FAIL_TOO, a_float, crashing
from event_host import EventHost, leaving_the_errors_to_the_test
from scripts import with_a_say
from socpuppet.accelerator_firmware import DMA_ENGINE_HUNG
from socpuppet.accelerator_messages import Event
from socpuppet.boards.accelerator import (
    DMA_BASE,
    ENGINE_BASE,
    PORT_BASE,
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    scripted_firmware,
)
from socpuppet.boards.accelerator_card import FRONTEND_BASE, MEMORY_BASE
from socpuppet.boards.scripted_host import RAM_BASE, RAM_SIZE
from socpuppet.command_device import PATIENCE, DeviceHung
from socpuppet.regs import (
    accelerator_event,
    accelerator_frontend,
    accelerator_response,
    accelerator_rings,
    dma_engine,
    scale_up_port,
    tensor_engine,
)

pytestmark = pytest.mark.platform


#: In the card's memory, where no program is.
NOBODYS = 0x80_0000
#: The runtime has the first half of the host's memory, and the event ring is
#: in the rest.
RUNTIMES_MEMORY = RAM_SIZE // 2
EVENTS_AT = RAM_BASE + RUNTIMES_MEMORY
#: How the firmware finds out the number of an error that it had counted.
ASKS_FOR_THE_ERRORS_NUMBER = sp.read32(
    FRONTEND_BASE + accelerator_frontend.ERROR_SEQUENCE
)


def on_a_card_whose_dma_engine_hangs(
    meanwhile, *, errors=True, once_counted=False
):
    """Runs `meanwhile(card, events, board)`, the host's steps, from when the
    card's DMA engine is busy for ever. `events` is its errors' host, whose
    ring is enabled if the card reports `errors`.

    With `once_counted`, the DMA engine is well until the firmware has had its
    first error counted. Returns what the steps return."""
    hangs, returned = [], []

    def its_status(operation, answer):
        yield from ()
        if once_counted and operation == ASKS_FOR_THE_ERRORS_NUMBER:
            hangs.append(True)
        if hangs and operation == sp.read32(DMA_BASE + dma_engine.STATUS):
            return dma_engine.STATUS_BUSY
        return answer

    def host():
        card = yield from bring_up_the_card(memory_size=RUNTIMES_MEMORY)
        events = EventHost(registers=card_registers(0), memory=EVENTS_AT)
        if errors:
            yield from events.enable()
        if not once_counted:
            hangs.append(True)
        returned.append((yield from meanwhile(card, events, board)))

    board = accelerator(
        host=leaving_the_errors_to_the_test(host),
        firmware=with_a_say(scripted_firmware().script, its_status),
        errors=errors,
        operations=OPERATIONS_THAT_FAIL_TOO,
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=4 * PATIENCE)
    return returned[0]


class TestWhenItsDmaEngineHangs:
    def test_the_card_dies_of_its_firmware_and_with_no_record(self):
        def meanwhile(card, events, board):
            yield from card.start_load(adding(1))
            yield sp.wait(2 * PATIENCE)
            return (
                (yield from events.get("FATAL")),
                (yield from events.get("FATAL_WHERE")),
                (yield from events.get("EVENTS_LOST")),
            )

        assert on_a_card_whose_dma_engine_hangs(meanwhile) == (
            accelerator_rings.FATAL_FIRMWARE,
            DMA_ENGINE_HUNG,
            1,
        )

    def test_the_error_it_was_writing_a_record_of_is_lost_too(self):
        def meanwhile(card, events, board):
            board.card.memory_errors.inject(NOBODYS, corrected=True)
            yield sp.wait(2 * PATIENCE)
            return (
                (yield from events.get("ERROR_SEQUENCE")),
                (yield from events.get("EVENTS_LOST")),
            )

        assert on_a_card_whose_dma_engine_hangs(meanwhile) == (2, 2)

    def test_the_crash_it_was_writing_a_dump_of_is_lost_too(self):
        def meanwhile(card, events, board):
            yield from events.give_room()
            crashes = yield from card.load(crashing())
            yield from card.execute(crashes, a_float(1), FLOAT)
            yield sp.wait(2 * PATIENCE)
            return (
                (yield from events.get("ERROR_SEQUENCE")),
                (yield from events.get("EVENTS_LOST")),
            )

        told = on_a_card_whose_dma_engine_hangs(meanwhile, once_counted=True)

        assert told == (2, 2)

    def test_on_a_card_without_errors_whoever_runs_it_is_told(self):
        def meanwhile(card, events, board):
            yield from card.start_load(adding(1))
            yield sp.wait(2 * PATIENCE)

        with pytest.raises(DeviceHung, match="still busy"):
            on_a_card_whose_dma_engine_hangs(meanwhile, errors=False)


#: How much of the card's memory the stand-in keeps for itself, from the start.
ITS_OWN = 0x1000


def the_memorys_errors_after_one_at(where):
    """Has the memory of a card with no program fail at `where`, uncorrected.
    Returns how many errors of its memory the card has had in all, by how bad
    each was, as the runtime tells them."""
    told = []

    def host():
        card = yield from bring_up_the_card()
        board.card.memory_errors.inject(where, corrected=False)
        yield sp.wait(sp.ms(1))
        told.append((yield from card.errors()).totals.memory)

    board = accelerator(
        host=host, firmware=scripted_firmware().script, errors=True
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(told), timeout=sp.ms(100))
    return told[0]


class TestAnErrorAtTheEdgeOfItsOwnMemory:
    def test_in_its_last_byte_is_the_end_of_the_card(self):
        assert the_memorys_errors_after_one_at(ITS_OWN - 1) == (
            sp.SourceCounts(fatal=1)
        )

    def test_in_the_first_byte_after_it_stops_nobody(self):
        assert the_memorys_errors_after_one_at(ITS_OWN) == (
            sp.SourceCounts(contained=1)
        )


def a_run_whose_memory_fails_as_it_ends():
    """Has the memory of a card's only program fail, uncorrected, just after
    the tensor engine has carried out a run of it, which is before the card
    has looked. Returns the status the run is answered with."""
    steps_at, returned = [], []

    def fail(operation, answer):
        yield from ()
        if operation.kind == "write32":
            register, value = operation.operands
            if register == ENGINE_BASE + tensor_engine.LIST_ADDRESS:
                steps_at.append(value)
            # The engine takes no time over a list: once this is written, the
            # run is over.
            if register == ENGINE_BASE + tensor_engine.COMMAND:
                board.card.memory_errors.inject(
                    steps_at[-1] - MEMORY_BASE, corrected=False
                )
        return answer

    def host():
        card = yield from bring_up_the_card()
        handle = yield from card.load(adding(1))
        job = yield from card.execute(handle, bytes(4), 4)
        with pytest.raises(sp.AcceleratorError) as failure:
            yield from card.wait(job)
        returned.append(failure.value.status)

    board = accelerator(
        host=host,
        firmware=with_a_say(scripted_firmware().script, fail),
        errors=True,
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(100))
    return returned[0]


class TestAnErrorInAProgramsMemoryJustAfterItsLastStep:
    def test_fails_the_run_though_every_step_was_carried_out(self):
        assert (
            a_run_whose_memory_fails_as_it_ends()
            == accelerator_response.STATUS_MEMORY_ERROR
        )


#: How the stand-in says that it has seen its link change.
ACKNOWLEDGES_ITS_LINK = sp.write32(
    PORT_BASE + scale_up_port.STATUS, scale_up_port.STATUS_CHANGED
)


def going_down_at(moment, *, up_again, hangs=False):
    """Have a card's link go down, and come `up_again` or not, as its firmware
    is stopped: just after the first operation of a run that writes the tensor
    engine's register `moment`. The run waits for nobody, and the host stops
    it a while later. Or its engine `hangs`, and no reset mends it.

    Returns the run's status and the records of the card's errors."""
    stopped, go_on, returned = [], [], []

    def stop(operation, answer):
        if (
            operation.kind == "write32"
            and operation.operands[0] == ENGINE_BASE + moment
            and not go_on
        ):
            stopped.append(True)
            while not go_on:
                yield sp.wait(sp.us(1))
        return answer

    def host():
        cards = yield from bring_up_the_cards(memory_size=RUNTIMES_MEMORY)
        fabric = sp.FabricManager((yield from bring_up_the_switch()), cards)
        card = cards[1]
        while not (yield from card.identify()).link_up:
            yield sp.wait(sp.us(1))
        # Long enough for the firmware to have seen it too.
        yield sp.wait(sp.ms(1))
        events = EventHost(registers=card_registers(1), memory=EVENTS_AT)
        yield from events.enable()
        handle = yield from card.load(waiting_for_nobody())
        board.cards[1].engines[0].broken = hangs
        job = yield from card.execute(handle, bytes(16), 16)
        while not stopped:
            yield sp.wait(sp.us(1))
        yield from fabric.hold_down(1)
        if up_again:
            yield from fabric.let_up(1)
        yield sp.wait(sp.ms(1))
        go_on.append(True)
        yield sp.wait(sp.ms(1))
        yield from card.abort(job)
        with pytest.raises(sp.AcceleratorError) as failure:
            yield from card.wait(job)
        status = failure.value.status
        returned.append((status, (yield from events.take_records())))

    board = accelerator(
        host=leaving_the_errors_to_the_test(host),
        firmware=[
            scripted_firmware().script,
            with_a_say(scripted_firmware().script, stop),
        ],
        cards=2,
        scale_up=True,
        errors=True,
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(200))
    return returned[0]


class TestWhenItsLinkGoesDownAndNoRunFailsByIt:
    LINK_ERROR = Event(
        1,
        accelerator_event.SOURCE_LINK,
        accelerator_event.SEVERITY_CONTAINED,
        where=1,
    )

    def test_the_error_is_nobodys_though_a_run_was_going_on(self):
        status, records = going_down_at(tensor_engine.COMMAND, up_again=True)

        assert status == accelerator_response.STATUS_ABORTED
        assert records == [self.LINK_ERROR]

    def test_a_run_that_starts_just_after_is_not_stopped_for_it(self):
        status, records = going_down_at(
            tensor_engine.LIST_LENGTH, up_again=False
        )

        assert status == accelerator_response.STATUS_ABORTED
        assert records == [self.LINK_ERROR]

    def test_a_run_whose_engine_had_crashed_is_not_said_to_be_hit_by_it(self):
        status, records = going_down_at(
            tensor_engine.RESET, up_again=False, hangs=True
        )

        assert status == accelerator_response.STATUS_CRASHED
        assert self.LINK_ERROR in records


def going_down_and_up_as_it_looks():
    """Have a card's link go down, and come up again as its firmware is
    stopped: just after it has acknowledged the first of the two, and before it
    has looked how the link is now.

    Returns the records of the card's errors."""
    armed, stopped, go_on, returned = [], [], [], []

    def stop(operation, answer):
        if armed and not stopped and operation == ACKNOWLEDGES_ITS_LINK:
            stopped.append(True)
            while not go_on:
                yield sp.wait(sp.us(1))
        return answer

    def host():
        cards = yield from bring_up_the_cards(memory_size=RUNTIMES_MEMORY)
        fabric = sp.FabricManager((yield from bring_up_the_switch()), cards)
        while not (yield from cards[1].identify()).link_up:
            yield sp.wait(sp.us(1))
        yield sp.wait(sp.ms(1))
        events = EventHost(registers=card_registers(1), memory=EVENTS_AT)
        yield from events.enable()
        armed.append(True)
        yield from fabric.hold_down(1)
        while not stopped:
            yield sp.wait(sp.us(1))
        yield from fabric.let_up(1)
        # Long enough for the link to have come up.
        yield sp.wait(sp.ms(1))
        go_on.append(True)
        yield sp.wait(sp.ms(1))
        returned.append((yield from events.take_records()))

    board = accelerator(
        host=leaving_the_errors_to_the_test(host),
        firmware=[
            scripted_firmware().script,
            with_a_say(scripted_firmware().script, stop),
        ],
        cards=2,
        scale_up=True,
        errors=True,
    )
    board.platform.build()
    board.platform.run_until(lambda: bool(returned), timeout=sp.ms(100))
    return returned[0]


class TestWhenItsLinkIsUpAgainBeforeItHasLooked:
    def test_that_is_one_error_and_not_two(self):
        records = going_down_and_up_as_it_looks()

        assert [record.source for record in records] == [
            accelerator_event.SOURCE_LINK
        ]
