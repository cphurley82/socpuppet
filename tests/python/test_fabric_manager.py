"""🧵 The fabric manager, against 🎭 a fake switch and fake cards.

What the manager does depends on when news reaches it, and from which way:
a card's reset is seen by the card at once, and by the switch when its
port has heard. In the simulation that order is up to the moment; here
each piece of news comes when the test says, so a test does not depend
on luck. The manager's steps are played with no simulator
(`scripts.play`), and a wait is a step of the fakes' clock.
"""

from types import SimpleNamespace

import pytest

import socpuppet as sp
from fake_host import FakeHost, FakeInterrupt
from socpuppet.fabric_manager import (
    CardBooted,
    FabricMarked,
    IdGiven,
    IdLost,
    LinkStayedDown,
    LinkWentDown,
    PortReset,
    ResetNotHeard,
    Routed,
    hold_port_down,
)
from socpuppet.regs import scale_up_switch

#: The IDs the manager gives the two cards; card n is on port n.
A, B = 0x0A, 0x2B
#: The card the news is about, on its port.
CARD = PORT = 1
#: Less time than the manager waits for a link in a `mend`, so that the
#: link has not come up by the end of it.
A_LITTLE = sp.us(500)


class TestWhenACardStaysOutPastOneMendAndComesBackBeforeTheNext:
    def test_the_next_brings_it_in_and_marks_the_fabric_ready(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.switch.link_goes_down(PORT)
        first = blade.play(blade.fabric.mend(timeout=A_LITTLE))
        blade.switch.link_comes_up(PORT)

        second = blade.play(blade.fabric.mend(timeout=A_LITTLE))

        assert LinkStayedDown(card=CARD, port=PORT) in first
        assert IdGiven(card=CARD, id=B) in second
        assert FabricMarked(ready=True) in second
        assert blade.play(blade.fabric.ready())


class TestWhenACardDoesNotAnswerInTheMiddleOfAMend:
    @pytest.fixture
    def blade(self):
        """Card `CARD` has been reset, and a mend cut short by card 0, which
        did not answer, and does now."""
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.switch.link_goes_down_and_up(PORT)
        blade.cards[0].is_busy = True
        with pytest.raises(TimeoutError):
            blade.play(blade.fabric.mend(timeout=A_LITTLE))
        blade.cards[0].is_busy = False
        return blade

    def test_the_next_mend_still_knows_whose_link_went_down(self, blade):
        did = blade.play(blade.fabric.mend(timeout=A_LITTLE))

        assert LinkWentDown(CARD, PORT, came_up_again=True) in did
        assert IdGiven(card=CARD, id=B) in did
        assert blade.play(blade.fabric.ready())

    def test_once_a_mend_has_finished_the_next_sees_nothing_more(self, blade):
        blade.play(blade.fabric.mend(timeout=A_LITTLE))

        assert blade.play(blade.fabric.mend(timeout=A_LITTLE)) == []


class TestWhenACardHasLostItsIdBeforeTheSwitchHasHeardItsLinkWentDown:
    def test_it_is_given_its_id_only_once_the_switch_has_heard(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.at(
            blade.now + A_LITTLE,
            lambda: blade.switch.link_goes_down_and_up(PORT),
        )

        said = blade.play(blade.fabric.mend())

        assert IdLost(card=CARD, port=PORT) in said
        assert blade.cards[CARD].given_at >= A_LITTLE
        assert blade.play(blade.fabric.ready())

    def test_if_the_switch_has_not_heard_in_time_the_card_stays_out(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()

        said = blade.play(blade.fabric.mend(timeout=A_LITTLE))

        assert ResetNotHeard(card=CARD, port=PORT) in said
        assert blade.cards[CARD].given_at is None
        assert not blade.play(blade.fabric.ready())

    def test_once_the_switch_has_heard_the_next_mend_brings_it_in(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.play(blade.fabric.mend(timeout=A_LITTLE))
        blade.switch.link_goes_down_and_up(PORT)

        said = blade.play(blade.fabric.mend())

        assert IdGiven(card=CARD, id=B) in said
        assert FabricMarked(ready=True) in said


class TestWhenBringUpIsAskedForTheSameIdForTwoCards:
    def test_it_is_refused_before_any_card_is_given_an_id_saying_which(self):
        blade = Blade()

        with pytest.raises(ValueError, match=rf"{A:#04x}.*cards 0 and 1"):
            blade.play(blade.fabric.bring_up([A, A]))

        assert [card.accelerator_id for card in blade.cards] == [None, None]


class TestWhatTheManagerSaysOfAnIdBelowSixteen:
    @pytest.mark.parametrize(
        "event", [IdGiven(card=0, id=A), Routed(id=A, port=0)]
    )
    def test_it_writes_two_digits_as_its_refusals_do(self, event):
        assert f"{A:#04x}" in str(event)


class TestMendingUntilTheFabricIsWhole:
    def test_a_card_that_comes_back_while_it_watches_is_brought_in(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.switch.link_goes_down(PORT)
        blade.at(blade.now + sp.ms(2), lambda: blade.switch.link_comes_up(PORT))

        said = blade.play(blade.fabric.mend_until_whole(timeout=A_LITTLE))

        assert LinkStayedDown(card=CARD, port=PORT) in said
        assert said[-1] == FabricMarked(ready=True)
        assert IdGiven(card=CARD, id=B) in said

    def test_a_card_that_takes_five_seconds_to_come_back_is_waited_for(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.switch.link_goes_down(PORT)
        blade.at(
            blade.now + sp.ms(5000), lambda: blade.switch.link_comes_up(PORT)
        )

        said = blade.play(blade.fabric.mend_until_whole())

        assert said[-1] == FabricMarked(ready=True)

    def test_a_card_that_never_comes_back_is_given_up_on_saying_which(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.switch.link_goes_down(PORT)

        with pytest.raises(TimeoutError, match=f"card {CARD}"):
            blade.play(blade.fabric.mend_until_whole(looks=3, timeout=A_LITTLE))

    def test_giving_up_says_once_what_it_saw_at_every_look(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.switch.link_goes_down(PORT)

        with pytest.raises(TimeoutError) as gave_up:
            blade.play(blade.fabric.mend_until_whole(looks=4, timeout=A_LITTLE))

        stayed_down = str(LinkStayedDown(card=CARD, port=PORT))
        assert f"{stayed_down}, 4 times" in str(gave_up.value)
        assert str(gave_up.value).count(stayed_down) == 1


class TestWhenAMendHasBroughtACardBack:
    def test_its_link_coming_up_is_not_a_change_to_mend(self):
        blade = Blade()
        blade.play(blade.fabric.bring_up([A, B]))
        blade.play(hold_port_down(blade.switch, PORT))
        blade.play(blade.fabric.mend())

        assert not blade.play(blade.fabric.watch(timeout=0))


class TestWatchingWithTheSwitchsInterrupt:
    def test_a_link_that_changes_is_seen_with_no_register_read_until_it_does(
        self,
    ):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))
        reads_before = reads_until_a_link_goes_down(blade, after=sp.ms(5))

        assert blade.play(blade.fabric.watch())
        assert reads_before == []

    def test_links_that_do_not_change_are_not_read_at_all(self):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.switch.reads.clear()
        started = blade.now

        assert not blade.play(blade.fabric.watch(timeout=sp.ms(5)))
        assert blade.switch.reads == []
        assert blade.now - started == sp.ms(5)

    def test_a_link_that_changed_before_it_watched_is_seen_at_once(self):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.switch.link_goes_down(PORT)
        started = blade.now

        assert blade.play(blade.fabric.watch())
        assert blade.now == started

    def test_an_interrupt_that_is_another_devices_does_not_end_the_watch(self):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))
        started = blade.now
        blade.at(started + sp.ms(1), blade.another_device_interrupts)
        blade.at(started + sp.ms(3), lambda: blade.switch.link_goes_down(PORT))

        assert blade.play(blade.fabric.watch())
        assert blade.now - started == sp.ms(3)

    def test_two_links_that_change_at_once_are_both_mended_after_one_message(
        self,
    ):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))

        for port in (0, 1):
            blade.at(
                blade.now + sp.ms(1),
                lambda port=port: blade.switch.link_goes_down_and_up(port),
            )
        changed = blade.play(blade.fabric.watch())
        messages = blade.switch.interrupt.sent
        said = blade.play(blade.fabric.mend())

        assert {
            event.card for event in said if isinstance(event, LinkWentDown)
        } == {0, 1}
        assert changed
        assert messages == 1

    def test_between_watches_the_switch_interrupts_nobody(self):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.play(blade.fabric.watch(timeout=A_LITTLE))

        blade.switch.link_goes_down(PORT)

        assert blade.switch.interrupt.sent == 0

    def test_a_watch_of_no_time_takes_no_interrupt(self):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.another_device_interrupts()

        blade.play(blade.fabric.watch(timeout=0))

        assert blade.messages == 1

    def test_a_watch_of_no_time_sees_a_link_that_has_changed(self):
        blade = Blade(interrupts=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.switch.link_goes_down(PORT)

        assert blade.play(blade.fabric.watch(timeout=0))


class TestWhenTheManagerHasLetItsCardsGo:
    # A card that boots from its host is one a manager would ask of a reset.
    @pytest.mark.parametrize("boots_from_host", [False, True])
    def test_a_link_that_went_down_is_mended_with_no_card_asked_anything(
        self, boots_from_host
    ):
        blade = Blade(boots_from_host=boots_from_host)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.fabric.let_the_cards_go()
        for card in blade.cards:
            card.is_anothers = True
        blade.play(hold_port_down(blade.switch, PORT))

        said = blade.play(blade.fabric.mend())

        assert PortReset(PORT, trained_again=True) in said
        assert Routed(id=B, port=PORT) in said
        assert blade.play(blade.fabric.ready())


class TestWhenACardThatBootsFromItsHostIsResetWhileItsPortIsHeldDown:
    def test_it_is_booted_and_brought_in_only_once_its_port_is_let_up(self):
        blade = Blade(boots_from_host=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.play(blade.fabric.hold_down(PORT))
        blade.cards[CARD].reset()

        held = blade.play(blade.fabric.mend(timeout=A_LITTLE))
        blade.play(blade.fabric.let_up(PORT))
        let_up = blade.play(blade.fabric.mend(timeout=A_LITTLE))

        assert CardBooted(CARD) not in held
        assert CardBooted(CARD) in let_up
        assert Routed(id=B, port=PORT) in let_up


class TestWhenACardThatWaitsInItsRomCannotBeBooted:
    def test_a_mend_does_not_wait_for_its_link_to_go_down(self):
        blade = Blade(boots_from_host=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].start_again()
        blade.cards[CARD].is_refusing = True
        before = blade.now

        blade.play(blade.fabric.mend(timeout=A_LITTLE))

        assert blade.now - before < A_LITTLE


class TestWhenAProgramHasBootedACardThatDidNotBootBefore:
    def test_the_fabric_is_not_whole_until_the_cards_link_is_up(self):
        blade = Blade(boots_from_host=True)
        blade.play(blade.fabric.bring_up([A, B]))
        blade.cards[CARD].reset()
        blade.switch.link_goes_down(PORT)
        blade.cards[CARD].is_refusing = True
        blade.play(blade.fabric.mend(timeout=A_LITTLE))

        blade.cards[CARD].is_booted_by_another()
        blade.at(blade.now + sp.ms(1), lambda: blade.switch.link_comes_up(PORT))
        said = blade.play(blade.fabric.mend_until_whole())

        assert Routed(id=B, port=PORT) in said


def reads_until_a_link_goes_down(blade, *, after):
    """Has a link go down `after` so long. Returns the list that will have
    the switch's registers that were read between now and then."""
    reads = []

    def goes_down():
        reads.extend(blade.switch.reads)
        blade.switch.link_goes_down(PORT)

    blade.switch.reads.clear()
    blade.at(blade.now + after, goes_down)
    return reads


class Blade(FakeHost):
    """🎭 Two fake cards on a fake switch, a clock, and their manager.

    With `interrupts`, the manager waits for the switch's interrupt.
    """

    def __init__(
        self, *, interrupts: bool = False, boots_from_host: bool = False
    ) -> None:
        super().__init__()
        self.cards = [
            FakeCard(serial, self, boots_from_host=boots_from_host)
            for serial in (0x51, 0x52)
        ]
        self.switch = FakeSwitch([card.serial for card in self.cards], self)
        self.fabric = sp.FabricManager(
            self.switch,
            self.cards,
            interrupt=self.interrupt if interrupts else None,
        )


class FakeCard:
    """🎭 A card, as far as the manager asks: its serial number and ID.

    `given_at` is the clock's time when it was given its ID, since it was
    last reset. Once it `is_anothers`, another program has it open, and it
    answers the manager nothing, and while it `is_busy` with another user's run
    it does not answer in time. If it `boots_from_host`, a reset leaves it
    waiting for its host to boot it, which trains its link again, unless
    it `is_refusing`.
    """

    def __init__(
        self, serial: int, blade: Blade, *, boots_from_host: bool
    ) -> None:
        self.serial = serial
        self.accelerator_id: int | None = None
        self.given_at: int | None = None
        self.fabric = None
        self.is_anothers = False
        self.is_busy = False
        self.boots_from_host = boots_from_host
        self.is_refusing = False
        self._waits_to_be_booted = False
        self._blade = blade

    def identify(self):
        yield from ()
        self._refuse_if_anothers()
        return SimpleNamespace(
            serial_number=self.serial, accelerator_id=self.accelerator_id
        )

    def assign_id(self, accelerator_id: int):
        yield from ()
        self.accelerator_id = accelerator_id
        self.given_at = self._blade.now

    def reset(self) -> None:
        """The card forgets its ID, as a reset card does."""
        self.accelerator_id = self.given_at = None
        self._waits_to_be_booted = self.boots_from_host

    def start_again(self) -> None:
        """Its CPU starts again by itself, and waits in its ROM. Its link
        stays up, and it keeps its ID."""
        self._waits_to_be_booted = True

    def is_booted_by_another(self) -> None:
        """A program that uses the card has booted it. Its link is down
        yet."""
        self._waits_to_be_booted = False

    def was_reset(self):
        yield from ()
        self._refuse_if_anothers()
        return self._waits_to_be_booted

    def recover(self):
        yield from ()
        self._refuse_if_anothers()
        if self.is_refusing:
            raise sp.CardBootError("The host has no images.", boot_log="")
        self._waits_to_be_booted = False
        self._blade.switch.link_comes_up(self._blade.cards.index(self))

    def _refuse_if_anothers(self) -> None:
        if self.is_anothers:
            raise OSError("Another program has the card open.")
        if self.is_busy:
            raise TimeoutError("A run is in the way.")


class FakeSwitch:
    """🎭 The switch's registers, for its ports' links, routes and mark.

    A port's link trains as soon as it is let up, unless its card is not
    ready to: then it stays down until `link_comes_up`. It sends its host a
    message as a port whose interrupt is enabled changes (`interrupt`).
    `reads` has every register that was read.
    """

    def __init__(self, far_ends: list[int], blade: Blade) -> None:
        self.reads: list[int] = []
        self.far_ends = far_ends
        self.up = [True] * len(far_ends)
        self.changed = [False] * len(far_ends)
        self.interrupt = FakeInterrupt(blade, self.changed)
        self.trains = [True] * len(far_ends)
        self.routes: dict[int, int] = {}
        self.ready = False
        self._route_id = 0

    def link_goes_down(self, port: int) -> None:
        """The port hears its card's link go down, as when it is reset."""
        self.up[port], self.changed[port] = False, True
        self.trains[port] = False
        self.interrupt.update()

    def link_comes_up(self, port: int) -> None:
        """The card trains its link again."""
        self.trains[port] = True
        self.up[port], self.changed[port] = True, True
        self.interrupt.update()

    def link_goes_down_and_up(self, port: int) -> None:
        """The port hears, all at once, that its link went down and is up."""
        self.up[port], self.changed[port] = True, True
        self.interrupt.update()

    def read(self, register: int):
        yield from ()
        self.reads.append(register)
        if register == scale_up_switch.PORTS:
            return len(self.far_ends)
        if register == scale_up_switch.READY:
            return scale_up_switch.READY_READY if self.ready else 0
        if _at(register, scale_up_switch.PORT_STATUS):
            port = _port_of(register, scale_up_switch.PORT_STATUS)
            return (scale_up_switch.PORT_STATUS_UP if self.up[port] else 0) | (
                scale_up_switch.PORT_STATUS_CHANGED if self.changed[port] else 0
            )
        if _at(register, scale_up_switch.PORT_FAR_END):
            return self.far_ends[
                _port_of(register, scale_up_switch.PORT_FAR_END)
            ]
        raise AssertionError(f"The fake has no register at {register:#x}.")

    def write(self, register: int, value: int):
        yield from ()
        if register == scale_up_switch.READY:
            self.ready = bool(value & scale_up_switch.READY_READY)
        elif register == scale_up_switch.INTERRUPT_ENABLE:
            self.interrupt.enabled = value
            self.interrupt.rearm()
        elif register == scale_up_switch.ROUTE_ID:
            self._route_id = value
        elif register == scale_up_switch.ROUTE:
            self.routes[self._route_id] = value
        elif _at(register, scale_up_switch.PORT_STATUS):
            if value & scale_up_switch.PORT_STATUS_CHANGED:
                self.changed[
                    _port_of(register, scale_up_switch.PORT_STATUS)
                ] = False
                self.interrupt.rearm()
        elif _at(register, scale_up_switch.PORT_CONTROL):
            port = _port_of(register, scale_up_switch.PORT_CONTROL)
            if value & scale_up_switch.PORT_CONTROL_DOWN:
                if self.up[port]:
                    self.up[port], self.changed[port] = False, True
                    self.interrupt.update()
            elif self.trains[port] and not self.up[port]:
                self.up[port], self.changed[port] = True, True
                self.interrupt.update()
        else:
            raise AssertionError(f"The fake has no register at {register:#x}.")


def _at(register: int, first: int) -> bool:
    """Whether `register` is one of the per-port registers from `first`:
    each of them is one 32-bit register a port, for eight ports."""
    return first <= register < first + scale_up_switch.PORT_STATUS_SIZE


def _port_of(register: int, first: int) -> int:
    """Which port the per-port register from `first` is for."""
    return (register - first) // 4
