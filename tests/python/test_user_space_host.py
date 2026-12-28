"""🧵 A host's scripts, carried out from a program in user space.

`UserSpaceHost` is what a program outside the simulation drives the cards
and the switch with: the runtime's `Card`, the fabric manager and the
collectives, as they are written for the scripted host, each operation
they yield carried out on a function's registers or on memory the cards'
DMA reaches, and a wait a sleep. Here its functions are 🎭 fakes.
"""

from __future__ import annotations

import os
import sys

import pytest

import socpuppet as sp
from socpuppet.accelerator_messages import Request, Response
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    VENDOR_ID,
)
from socpuppet.boards.scale_up import SWITCH_CLASS, SWITCH_DEVICE_ID
from socpuppet.collectives import finish_together, start_together
from socpuppet.ops import Operation
from socpuppet.regs import (
    accelerator_request,
    accelerator_response,
    accelerator_rings,
    scale_up_switch,
)
from socpuppet.user_space import UserSpaceHost, open_the_blade, open_the_grid

if sys.platform != "linux":
    pytest.skip(
        "🐧 the fakes' interrupts are eventfds, as VFIO's are, and only "
        "Linux has eventfds: run these on Linux",
        allow_module_level=True,
    )

#: Where the fakes' memory is, as the card would reach it.
PHYSICAL = 0x1234_0000
#: How much of it there is, and how much of it each card is given.
MEMORY_SIZE = 0x4_0000
SHARE = 0x1_0000
#: Who a card's function says it is, and the switch's.
A_CARD = (VENDOR_ID, DEVICE_ID, ACCELERATOR_CLASS)
THE_SWITCH = (VENDOR_ID, SWITCH_DEVICE_ID, SWITCH_CLASS)
#: An eventfd that is never read, so it is always readable: the interrupt
#: of a fake that always has one waiting.
ALWAYS_INTERRUPTING = os.eventfd(1)


class FakeFunction:
    """🎭 A function's registers, as a dict, and its interrupt, an eventfd.

    As a card, it says it is ready as soon as it is asked. Its interrupt
    has always come, unless it is given an eventfd of its own, `interrupt`,
    which it takes the interrupt from. `on_interrupt` is called as each is
    taken, and `taken` counts them.
    """

    def __init__(
        self,
        identity: tuple[int, int, int] = (0, 0, 0),
        *,
        interrupt: int = ALWAYS_INTERRUPTING,
    ) -> None:
        self.identity = identity
        self.registers: dict[int, int] = {}
        self.on_interrupt = lambda: None
        self.taken = 0
        self._interrupt = interrupt

    def read32(self, offset: int) -> int:
        if offset == accelerator_rings.STATUS:
            return accelerator_rings.STATUS_READY
        return self.registers.get(offset, 0)

    def write32(self, offset: int, value: int) -> None:
        self.registers[offset] = value

    def fileno(self) -> int:
        return self._interrupt

    def wait_for_interrupt(self) -> None:
        if self._interrupt != ALWAYS_INTERRUPTING:
            os.eventfd_read(self._interrupt)
        self.taken += 1
        self.on_interrupt()

    def close(self) -> None:
        """Close it: like a real one, it has no eventfd from then on."""
        self._interrupt = -1

    def register64(self, low: int, high: int) -> int:
        """The 64-bit value the driver wrote in two halves, `low` first."""
        return self.registers[high] << 32 | self.registers[low]


class AFlashlessCard(FakeFunction):
    """🎭 A card with no flash, whose loader needs no firmware image: its
    firmware runs as soon as it is offered a loader, which it keeps. Unless
    the loader is the one it is `refusing`."""

    def __init__(
        self, memory: FakeMemory, *, refusing: bytes | None = None
    ) -> None:
        super().__init__(A_CARD)
        self.registers[accelerator_rings.BOOT_STAGE] = (
            accelerator_rings.BOOT_STAGE_ROM
        )
        self.loader = b""
        self._memory = memory
        self._refusing = refusing

    def write32(self, offset: int, value: int) -> None:
        if offset == accelerator_rings.BOOT_STATUS:
            # A one written back clears the bit.
            value = self.read32(offset) & ~value
        super().write32(offset, value)
        if offset == accelerator_rings.RESET:
            self._says_it_is_at(accelerator_rings.BOOT_STAGE_ROM)
        elif offset == accelerator_rings.LOADER_LENGTH:
            at = self.register64(
                accelerator_rings.LOADER_ADDRESS_LOW,
                accelerator_rings.LOADER_ADDRESS_HIGH,
            )
            self.loader = self._memory.at(at, value)
            if self.loader == self._refusing:
                self.registers[accelerator_rings.LOADER_RESULT] = (
                    accelerator_rings.LOADER_RESULT_NOT_AN_IMAGE
                )
                self.registers[accelerator_rings.BOOT_STATUS] = (
                    accelerator_rings.BOOT_STATUS_LOADER_RESULT
                )
            else:
                self._says_it_is_at(accelerator_rings.BOOT_STAGE_FIRMWARE)

    def _says_it_is_at(self, stage: int) -> None:
        self.registers[accelerator_rings.BOOT_STAGE] = stage
        self.registers[accelerator_rings.BOOT_STATUS] = (
            accelerator_rings.BOOT_STATUS_STAGE
        )


class FakeMemory:
    """🎭 Memory the cards can reach, at `PHYSICAL`."""

    address = PHYSICAL

    def __init__(self) -> None:
        self.view = memoryview(bytearray(MEMORY_SIZE))

    def at(self, address: int, length: int) -> bytes:
        """What is at the physical `address`."""
        start = address - self.address
        return bytes(self.view[start : start + length])

    def put(self, address: int, data: bytes) -> None:
        """Put `data` at the physical `address`, as the card's DMA would."""
        start = address - self.address
        self.view[start : start + len(data)] = data


class Wall:
    """🎭 The wall clock's sleep: how long each was, and nobody waits."""

    def __init__(self) -> None:
        self.slept: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)


@pytest.fixture
def memory():
    return FakeMemory()


@pytest.fixture
def wall():
    return Wall()


@pytest.fixture
def host(memory, wall):
    return UserSpaceHost(memory, sleep=wall.sleep)


@pytest.fixture
def function():
    return FakeFunction()


@pytest.fixture
def eventfds():
    """Makes eventfds, each closed once the test is over."""
    made = []

    def make() -> int:
        made.append(os.eventfd(0, os.EFD_NONBLOCK))
        return made[-1]

    yield make
    for each in made:
        os.close(each)


class TestWhenTheHostOpensACard:
    def test_the_card_is_enabled(self, host, function):
        host.open_card(function, memory_size=SHARE)

        control = function.registers[accelerator_rings.CONTROL]
        assert control & accelerator_rings.CONTROL_ENABLE

    def test_its_rings_are_in_the_memory_at_their_physical_address(
        self, host, function
    ):
        host.open_card(function, memory_size=SHARE)

        assert all(
            PHYSICAL <= ring < PHYSICAL + MEMORY_SIZE
            for ring in rings_of(function)
        )


class TestWhenTheHostOpensACardThatBootsFromIt:
    def test_the_card_is_offered_its_loader_and_enabled(self, host, memory):
        card = AFlashlessCard(memory)

        host.open_card(
            card,
            memory_size=SHARE,
            images=sp.CardImages(loader=b"spam", firmware=b"eggs"),
        )

        control = card.registers[accelerator_rings.CONTROL]
        assert card.loader == b"spam"
        assert control & accelerator_rings.CONTROL_ENABLE


class TestWhenACardRefusesToBoot:
    def test_the_host_has_its_memory_back_to_open_the_card_again(
        self, host, memory
    ):
        card = AFlashlessCard(memory, refusing=b"eggs")
        bad = sp.CardImages(loader=b"eggs", firmware=None)
        with pytest.raises(sp.CardBootRefused):
            host.open_card(card, memory_size=MEMORY_SIZE, images=bad)

        host.open_card(
            card, memory_size=MEMORY_SIZE, images=bad._replace(loader=b"spam")
        )

        assert card.loader == b"spam"


class TestWhenTheHostOpensTwoCards:
    def test_each_has_its_rings_in_a_share_of_the_memory_of_its_own(self, host):
        one, other = FakeFunction(), FakeFunction()

        host.open_card(one, memory_size=SHARE)
        host.open_card(other, memory_size=SHARE)

        ones_shares = {share_of(ring) for ring in rings_of(one)}
        others_shares = {share_of(ring) for ring in rings_of(other)}
        assert len(ones_shares) == len(others_shares) == 1
        assert ones_shares != others_shares


class TestWhenACardIsGivenMoreMemoryThanIsLeft:
    def test_it_is_refused(self, host, function):
        with pytest.raises(MemoryError, match="memory"):
            host.open_card(function, memory_size=MEMORY_SIZE + 1)


class TestWhenAHostWithNoMemoryOpensACardByItsFunction:
    def test_it_is_refused_naming_the_cards_driver(self, wall, function):
        host = UserSpaceHost(sleep=wall.sleep)

        with pytest.raises(ValueError, match=r"socpuppet\.accel\.open_card"):
            host.open_card(function, memory_size=SHARE)


class TestWhenACardIsAskedSomething:
    def test_its_answer_is_had_once_its_interrupt_has_come(
        self, host, function, memory
    ):
        card = host.open_card(function, memory_size=SHARE)
        answer_on_interrupt(function, memory, detail=0x5EA)

        response = host.carry_out(
            card.ask(
                Request(opcode=accelerator_request.OPCODE_UNLOAD, handle=7)
            )
        )

        assert response.detail == 0x5EA


class TestWhenTheHostOpensTheSwitch:
    def test_the_switch_drivers_reads_and_writes_reach_its_registers(
        self, host, function
    ):
        switch = host.open_switch(function)
        function.registers[scale_up_switch.PORTS] = 4

        ports = host.carry_out(switch.read(scale_up_switch.PORTS))
        host.carry_out(switch.write(scale_up_switch.ROUTE_ID, 0x2B))

        assert ports == 4
        assert function.registers[scale_up_switch.ROUTE_ID] == 0x2B


class TestWhenTheHostPlacesAFunctionItHasNoDriverFor:
    def test_a_write_where_it_was_placed_reaches_its_registers(
        self, host, function
    ):
        registers = host.place(function)

        host.carry_out(steps_of(sp.write32(registers + 0x10, 0x5EA)))

        assert function.registers == {0x10: 0x5EA}


class TestWhenTheBladesFunctionsAreOpened:
    def test_each_card_is_enabled_and_the_switch_is_the_fabric_managers(
        self, host
    ):
        cards = [FakeFunction(A_CARD), FakeFunction(A_CARD)]
        switch = FakeFunction(THE_SWITCH)
        switch.registers[scale_up_switch.PORTS] = 2

        blade = open_the_blade(
            host, [cards[0], switch, cards[1]], memory_per_card=SHARE
        )

        assert len(blade.cards) == 2
        assert all(
            card.registers[accelerator_rings.CONTROL]
            & accelerator_rings.CONTROL_ENABLE
            for card in cards
        )
        assert host.carry_out(blade.switch.read(scale_up_switch.PORTS)) == 2

    def test_a_card_with_no_flash_is_offered_the_loader_they_are_given(
        self, host, memory
    ):
        card = AFlashlessCard(memory)

        open_the_blade(
            host,
            [card, FakeFunction(THE_SWITCH)],
            memory_per_card=SHARE,
            images=sp.CardImages(loader=b"spam", firmware=b"eggs"),
        )

        assert card.loader == b"spam"

    def test_a_write_where_it_says_a_cards_registers_are_reaches_that_card(
        self, host
    ):
        cards = [FakeFunction(A_CARD), FakeFunction(A_CARD)]
        blade = open_the_blade(
            host, [*cards, FakeFunction(THE_SWITCH)], memory_per_card=SHARE
        )

        host.carry_out(
            steps_of(
                sp.write32(
                    blade.registers[1] + accelerator_rings.RESET,
                    accelerator_rings.RESET_CARD,
                )
            )
        )

        assert [
            card.registers.get(accelerator_rings.RESET) for card in cards
        ] == [
            None,
            accelerator_rings.RESET_CARD,
        ]

    def test_the_switchs_interrupt_ends_a_wait_as_a_cards_does(
        self, host, eventfds
    ):
        card = FakeFunction(A_CARD, interrupt=eventfds())
        switch = FakeFunction(THE_SWITCH, interrupt=eventfds())
        open_the_blade(host, [card, switch], memory_per_card=SHARE)
        os.eventfd_write(switch.fileno(), 1)

        came = host.carry_out(host.interrupt(timeout=sp.ms(1)))

        assert came
        assert (card.taken, switch.taken) == (0, 1)

    def test_with_no_switch_among_them_they_are_refused_saying_why(self, host):
        with pytest.raises(ValueError, match="1 switch"):
            open_the_blade(host, [FakeFunction(A_CARD)], memory_per_card=SHARE)

    def test_with_no_card_among_them_they_are_refused_saying_why(self, host):
        with pytest.raises(ValueError, match="no card"):
            open_the_blade(
                host, [FakeFunction(THE_SWITCH)], memory_per_card=SHARE
            )


def open_two_as_a_blade(host, cards, images):
    functions = [cards[0], FakeFunction(THE_SWITCH), cards[1]]
    return open_the_blade(host, functions, memory_per_card=SHARE, images=images)


def open_two_as_a_grid(host, cards, images):
    return open_the_grid(host, cards, memory_per_card=SHARE, images=images)


class TestWhenACardRefusesToBootAsSeveralAreOpened:
    @pytest.mark.parametrize(
        "open_two", [open_two_as_a_blade, open_two_as_a_grid]
    )
    def test_the_error_says_which(self, host, memory, open_two):
        cards = [
            AFlashlessCard(memory),
            AFlashlessCard(memory, refusing=b"spam"),
        ]
        images = sp.CardImages(loader=b"spam", firmware=b"eggs")

        with pytest.raises(sp.CardBootRefused, match=r"^Card 1: ") as refusal:
            open_two(host, cards, images)

        assert refusal.value.card == 1


class TestWhenAScriptWritesMemory:
    def test_the_bytes_are_in_the_memory_at_that_address(self, host, memory):
        host.carry_out(steps_of(sp.write(PHYSICAL + 0x40, b"spam")))

        assert memory.at(PHYSICAL + 0x40, 4) == b"spam"


class TestWhenAScriptReadsMemory:
    def test_it_reads_what_is_there(self, host, memory):
        memory.put(PHYSICAL + 0x80, b"eggs")

        assert host.carry_out(steps_of(sp.read(PHYSICAL + 0x80, 4))) == b"eggs"


class TestWhenAScriptWaits:
    def test_the_host_sleeps_as_long_on_the_wall(self, host, wall):
        host.carry_out(steps_of(sp.wait(sp.ms(250))))

        assert wall.slept == [0.25]


class TestWhenAScriptWaitsForAnInterrupt:
    def test_it_takes_the_interrupt_of_whichever_card_sent_one(
        self, host, eventfds
    ):
        quiet = FakeFunction(interrupt=eventfds())
        loud = FakeFunction(interrupt=eventfds())
        host.open_card(quiet, memory_size=SHARE)
        host.open_card(loud, memory_size=SHARE)
        os.eventfd_write(loud.fileno(), 1)

        host.carry_out(steps_of(sp.wait_irq()))

        assert (quiet.taken, loud.taken) == (0, 1)

    def test_given_a_while_and_no_interrupt_it_carries_on_once_it_is_over(
        self, host, eventfds
    ):
        quiet = FakeFunction(interrupt=eventfds())
        host.open_card(quiet, memory_size=SHARE)

        host.carry_out(steps_of(sp.wait_irq(timeout=sp.ms(1))))

        assert quiet.taken == 0

    def test_a_function_closed_since_is_waited_for_no_more(
        self, host, eventfds
    ):
        closed = FakeFunction(interrupt=eventfds())
        open_still = FakeFunction(interrupt=eventfds())
        host.take_interrupts_of(closed)
        host.take_interrupts_of(open_still)
        closed.close()
        os.eventfd_write(open_still.fileno(), 1)

        came = host.carry_out(host.interrupt(timeout=sp.ms(1)))

        assert (came, open_still.taken) == (1, 1)

    def test_its_steps_say_that_none_came_once_the_while_is_over(
        self, host, eventfds
    ):
        host.open_card(FakeFunction(interrupt=eventfds()), memory_size=SHARE)

        assert host.carry_out(host.interrupt(timeout=sp.ms(1))) == 0


class TestWhenOneCardOfAGroupFailsWhileTheHostWaitsOnAnother:
    def test_the_group_ends_and_the_failing_cards_interrupt_is_taken(
        self, host, memory, eventfds
    ):
        waiting = FakeFunction(interrupt=eventfds())
        failing = FakeFunction(interrupt=eventfds())
        cards = [
            host.open_card(waiting, memory_size=SHARE),
            host.open_card(failing, memory_size=SHARE),
        ]
        answer_only_an_abort(waiting, memory)
        fail_once_looked_at(failing, memory)

        def steps():
            jobs = yield from start_together(
                cards, [1, 1], [b"spam"] * 2, [4] * 2
            )
            yield from finish_together(cards, jobs)

        with pytest.raises(sp.CollectiveError) as ended:
            host.carry_out(steps())

        assert [outcome.status for outcome in ended.value.outcomes] == [
            accelerator_response.STATUS_ABORTED,
            accelerator_response.STATUS_NO_ROUTE,
        ]
        assert failing.taken == 1


class TestWhenAScriptAsksForSomethingTheHostDoesNotDo:
    def test_it_is_refused_saying_what(self, host):
        with pytest.raises(ValueError, match="expect32"):
            host.carry_out(steps_of(sp.expect32(0x10, 0)))


class TestWhenAScriptReachesAnAddressWithNothingThere:
    def test_it_is_refused_saying_where(self, host):
        with pytest.raises(ValueError, match="0x10"):
            host.carry_out(steps_of(sp.read(0x10, 4)))


class TestWhenAScriptReadsPastTheEndOfTheMemory:
    def test_it_is_refused_saying_where(self, host):
        last = PHYSICAL + MEMORY_SIZE - 2

        with pytest.raises(ValueError, match=f"{last:#x}"):
            host.carry_out(steps_of(sp.read(last, 4)))


def rings_of(function: FakeFunction) -> list[int]:
    """Where the card's driver told it its two rings are."""
    return [
        function.register64(
            accelerator_rings.REQUEST_BASE_LOW,
            accelerator_rings.REQUEST_BASE_HIGH,
        ),
        function.register64(
            accelerator_rings.RESPONSE_BASE_LOW,
            accelerator_rings.RESPONSE_BASE_HIGH,
        ),
    ]


def share_of(address: int) -> int:
    """Which card-sized share of the memory `address` is in."""
    return (address - PHYSICAL) // SHARE


def answer_on_interrupt(
    function: FakeFunction, memory: FakeMemory, *, detail: int
) -> None:
    """Have the card answer its first request when its interrupt is waited
    for, as a card does: its response, with `detail`, in the response ring,
    and its tail moved on."""
    requests, responses = rings_of(function)

    def answer() -> None:
        request = Request.from_bytes(
            memory.at(requests, accelerator_request.SIZE)
        )
        memory.put(
            responses,
            Response(
                id=request.id,
                status=accelerator_response.STATUS_OK,
                detail=detail,
            ).to_bytes(),
        )
        function.registers[accelerator_rings.RESPONSE_TAIL] = 1

    function.on_interrupt = answer


def answer_only_an_abort(function: FakeFunction, memory: FakeMemory) -> None:
    """Have the card answer its first request, a run, only once the run
    is aborted: ABORTED, and its interrupt. 🎭 A card whose run waits for
    a peer that never comes."""
    write32 = function.write32

    def aborting(offset: int, value: int) -> None:
        write32(offset, value)
        if offset == accelerator_rings.ABORT:
            answer_the_first_request(
                function, memory, accelerator_response.STATUS_ABORTED
            )

    function.write32 = aborting


def fail_once_looked_at(function: FakeFunction, memory: FakeMemory) -> None:
    """Have the card's run fail just after the host first looks for its
    answer and finds none: NO_ROUTE, and its interrupt. So the interrupt
    comes while the host waits."""
    read32 = function.read32
    looked = []

    def looking(offset: int) -> int:
        value = read32(offset)
        if offset == accelerator_rings.RESPONSE_TAIL and not looked:
            looked.append(offset)
            answer_the_first_request(
                function, memory, accelerator_response.STATUS_NO_ROUTE
            )
        return value

    function.read32 = looking


def answer_the_first_request(
    function: FakeFunction, memory: FakeMemory, status: int
) -> None:
    """Answer the card's first request with `status`, in the response
    ring, move its tail on, and interrupt."""
    requests, responses = rings_of(function)
    request = Request.from_bytes(memory.at(requests, accelerator_request.SIZE))
    memory.put(responses, Response(id=request.id, status=status).to_bytes())
    function.registers[accelerator_rings.RESPONSE_TAIL] = 1
    os.eventfd_write(function.fileno(), 1)


def steps_of(operation: Operation):
    """Steps that yield `operation`, and return what comes back."""
    return (yield operation)
