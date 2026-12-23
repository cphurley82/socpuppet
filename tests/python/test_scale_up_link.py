"""🎭 Two accelerator cards on a scale-up link, and a scripted host.

    host ══ root port 0 ══ card 0 ─ port ═══╗
         ══ root port 1 ══ card 1 ─ port ═══╬══ 🎭 switch
         ══ root port 2 ══ the switch's management function

Each card's firmware brings its link up as it starts. The host finds the
switch's management function by scanning, as it finds the cards, and its
🧵 fabric manager gives each card its ID and writes the switch's routes
(docs/models/scale-up-link.md). Then one card's program reaches the
other's memory with no CPU in the way.

Every test runs twice: with 🎭 the Python stand-in for the cards'
firmware, and with the Zephyr application on each card's own CPU.
"""

import numpy as np
import pytest

import socpuppet as sp
from cast import ROM_FOR_A_32_BIT_CPU
from socpuppet import tensor_operations
from socpuppet.accelerator_program import Program
from socpuppet.boards import boot
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
    wait_for_an_interrupt,
)
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.scripted_host import idle_host
from socpuppet.errors import AcceleratorError
from socpuppet.fabric_manager import (
    CardTakenOut,
    FabricMarked,
    IdGiven,
    LinkCameUp,
    LinkStayedDown,
    LinkWentDown,
    PortKeptDown,
    PortReset,
    Routed,
)
from socpuppet.regs import accelerator_response, scale_up_switch

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
CARDS = 2
#: The IDs the fabric manager gives the two cards, and the switch's port
#: card B is on: the board joins card n to port n.
A, B = 0x0A, 0x2B
B_S_PORT = 1
#: What card B exports, as its program lays it out: four floats for A to
#: read, four for A to write, and a counter for atomics.
SOURCE, LANDING, COUNTER = 0, 16, 32
EXPORTED = 48
#: What B's program puts in SOURCE.
B_SOURCE = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32)
#: Which step of waiting_for_a() waits.
WAITING_STEP = 0
#: Long enough for a card's firmware to start a run it has been sent: it
#: takes the request and starts its engine within microseconds of
#: simulated time, and this is a thousand of them.
A_WHILE = sp.ms(1)
#: An ID no route leads to.
NOBODY = 0x3FF
#: How long a test waits for a change on the link to show: training takes
#: a microsecond, and the switch tells a port its link is down at once.
SOON = sp.ms(1)


@pytest.fixture(params=["the stand-in", "Zephyr"])
def two_cards_run(request, firmware):
    """Runs `steps(cards, fabric, switch)` as the host, with both cards and
    the switch's function open and a fabric manager for them that waits for
    the switch's interrupt, the fabric not yet brought up. `switch.reads`
    counts the reads of its registers. Returns what the steps return.

    With `from_rom`, Zephyr's cards start in their boot ROMs, which copy
    the firmware from flash each time a card starts: a test that resets a
    card needs it (see test_accelerator_contract.py).
    """
    image = firmware(IMAGE) if request.param == "Zephyr" else None

    def run(steps, *, from_rom=False):
        returned = []

        def host():
            cards = yield from bring_up_the_cards()
            switch = yield from bring_up_the_switch()
            switch = CountingReads(switch)
            fabric = sp.FabricManager(
                switch, cards, interrupt=wait_for_an_interrupt
            )
            returned.append((yield from steps(cards, fabric, switch)))

        board = accelerator(
            host=host,
            cards=CARDS,
            scale_up=True,
            firmware=(
                None
                if image
                else [scripted_firmware().script for _ in range(CARDS)]
            ),
            boot=boot.from_rom if image and from_rom else None,
        )
        board.platform.build()
        for card in board.cards if image else ():
            load_firmware(
                board.platform,
                image,
                via=card.cpu.socket,
                rom=firmware(ROM_FOR_A_32_BIT_CPU) if from_rom else None,
            )
        # A script takes no simulated time, and the firmware a few
        # milliseconds to boot and less for a request. A second is far
        # more than either, and still ends a run that would never finish.
        board.platform.run_until(lambda: bool(returned), timeout=sp.ms(1000))
        assert returned, "The host's script did not get to its end."
        (value,) = returned
        return value

    return run


@pytest.mark.platform
class TestTwoCardsOnAScaleUpLink:
    def test_each_cards_firmware_brings_its_link_up_and_the_host_sees_it(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            links = yield from soon(fabric.links, all)
            identities = []
            for card in cards:
                identities.append((yield from card.identify()))
            return links, identities

        links, identities = two_cards_run(steps)

        assert links == [True, True]
        assert [identity.link_up for identity in identities] == [True, True]

    def test_each_card_knows_which_of_the_switchs_ports_it_is_on(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from soon(fabric.links, all)
            identities = []
            for card in cards:
                identities.append((yield from card.identify()))
            return [identity.switch_port for identity in identities]

        assert two_cards_run(steps) == [0, B_S_PORT]

    def test_each_card_has_the_id_the_fabric_manager_gave_it(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            ids = []
            for card in cards:
                ids.append((yield from card.identify()).accelerator_id)
            return ids

        assert two_cards_run(steps) == [A, B]

    def test_once_brought_up_the_fabric_is_ready(self, two_cards_run):
        def steps(cards, fabric, switch):
            before = yield from fabric.ready()
            yield from fabric.bring_up([A, B])
            return before, (yield from fabric.ready())

        assert two_cards_run(steps) == (False, True)

    def test_a_program_reads_writes_and_updates_another_cards_memory(
        self, two_cards_run
    ):
        x = np.array([1.0, -10.0, 1.0, 1.0], dtype=np.float32)

        def steps(cards, fabric, switch):
            card_a, card_b = cards
            yield from fabric.bring_up([A, B])
            on_b = yield from card_b.load(b_s_program().image())
            # B's run puts B_SOURCE where A reads it.
            yield from what_b_exports(card_b, on_b)
            on_a = yield from card_a.load(a_reads_writes_and_adds().image())
            total = yield from card_a.run(on_a, x.tobytes(), 16)
            return total, (yield from what_b_exports(card_b, on_b))

        total, (landed, counter) = two_cards_run(steps)

        expected = x + B_SOURCE
        assert np.frombuffer(total, dtype=np.float32) == pytest.approx(expected)
        assert landed == pytest.approx(np.maximum(expected, 0))
        assert counter == 5

    def test_the_fabric_manager_counts_what_each_card_sent_across_the_link(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            card_a, card_b = cards
            yield from fabric.bring_up([A, B])
            yield from card_b.load(b_s_program().image())
            on_a = yield from card_a.load(a_reads_writes_and_adds().image())
            yield from card_a.run(on_a, bytes(16), 16)
            return (yield from fabric.traffic())

        sent_by_a, sent_by_b = two_cards_run(steps)

        # A read 16 bytes of B's, wrote 16 and added to one word.
        assert sent_by_a == sp.LinkTraffic(
            reads=1, writes=1, atomics=1, bytes=16 + 16 + 4
        )
        assert sent_by_b == sp.LinkTraffic(
            reads=0, writes=0, atomics=0, bytes=0
        )

    def test_two_cards_adding_to_one_word_lose_no_update(self, two_cards_run):
        adds = 8

        def adding():
            program = Program()
            program.input(16)
            old = program.scratch(4)
            for _ in range(adds):
                program.atomic_add(program.peer(B, COUNTER, 4), 1, old)
            program.output(old)
            return program

        def steps(cards, fabric, switch):
            card_b = cards[1]
            yield from fabric.bring_up([A, B])
            on_b = yield from card_b.load(b_s_program().image())
            handles = []
            for card in cards:
                handles.append((yield from card.load(adding().image())))
            # Both are started before either is waited for, so that their
            # adds can interleave.
            jobs = []
            for card, handle in zip(cards, handles, strict=True):
                jobs.append((yield from card.execute(handle, bytes(16), 4)))
            for card, job in zip(cards, jobs, strict=True):
                yield from card.wait(job)
            return (yield from what_b_exports(card_b, on_b))[1]

        assert two_cards_run(steps) == 2 * adds

    def test_a_program_waits_for_its_word_until_another_card_adds_to_it(
        self, two_cards_run
    ):
        def waiting_for_two():
            program = Program()
            program.input(16)
            counter = program.part(program.export(EXPORTED), COUNTER, 4)
            seen = program.scratch(4)
            program.wait_for(counter, at_least=2, seen=seen)
            program.output(seen)
            return program

        def adding_two():
            program = Program()
            program.input(16)
            old = program.scratch(4)
            program.atomic_add(program.peer(B, COUNTER, 4), 2, old)
            program.output(old)
            return program

        def steps(cards, fabric, switch):
            card_a, card_b = cards
            yield from fabric.bring_up([A, B])
            on_b = yield from card_b.load(waiting_for_two().image())
            on_a = yield from card_a.load(adding_two().image())
            # B's run starts first, and waits for what A's adds.
            waiting = yield from card_b.execute(on_b, bytes(16), 4)
            yield from card_a.run(on_a, bytes(16), 4)
            return (yield from card_b.wait(waiting))

        assert int.from_bytes(two_cards_run(steps), "little") == 2


@pytest.mark.platform
class TestTheFabricManagerWaitingForTheSwitchsInterrupt:
    def test_while_no_link_changes_it_reads_nothing_of_the_switchs(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            before = switch.reads
            changed = yield from fabric.watch(timeout=SOON)
            return changed, switch.reads - before

        assert two_cards_run(steps) == (False, 0)

    def test_a_link_let_up_again_is_seen_from_one_look(self, two_cards_run):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from fabric.hold_down(B_S_PORT)
            yield from soon(fabric.links, lambda up: not up[B_S_PORT])
            yield from fabric.mend()
            before = switch.reads
            yield from fabric.watch(timeout=0)
            one_look = switch.reads - before
            yield from fabric.let_up(B_S_PORT)
            before = switch.reads
            changed = yield from fabric.watch()
            return changed, switch.reads - before, one_look

        changed, reads, one_look = two_cards_run(steps)

        assert changed
        assert reads <= one_look

    def test_both_links_taken_down_are_mended_after_one_watch(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            for port in range(CARDS):
                yield from take_down(switch, port)
            changed = yield from fabric.watch()
            said = yield from fabric.mend()
            again = yield from fabric.watch(timeout=SOON)
            return changed, said, again

        changed, said, again = two_cards_run(steps)

        assert changed
        assert {
            event.card for event in said if isinstance(event, LinkWentDown)
        } == {0, 1}
        assert not again

    def test_a_card_that_was_reset_is_seen_and_brought_back(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from cards[1].reset()
            changed = yield from fabric.watch()
            yield from fabric.mend_until_whole()
            return changed, (yield from fabric.ready())

        changed, ready = two_cards_run(steps, from_rom=True)

        assert changed
        assert ready


@pytest.mark.platform
class TestTheFabricManagerMendingTheFabric:
    def test_a_link_taken_down_is_brought_up_again_and_routes_again(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            card_a, card_b = cards
            yield from fabric.bring_up([A, B])
            on_b = yield from card_b.load(b_s_program().image())
            yield from take_down(switch, B_S_PORT)
            yield from soon(fabric.links, lambda up: not up[B_S_PORT])
            said = yield from fabric.mend()
            # B's run puts B_SOURCE where A reads it.
            yield from what_b_exports(card_b, on_b)
            on_a = yield from card_a.load(reading(B, SOURCE).image())
            read = yield from card_a.run(on_a, bytes(16), 16)
            return said, (yield from fabric.ready()), read

        said, ready, read = two_cards_run(steps)

        assert LinkWentDown(card=1, port=B_S_PORT, came_up_again=False) in said
        assert PortReset(port=B_S_PORT, trained_again=True) in said
        assert ready
        assert np.frombuffer(read, dtype=np.float32) == pytest.approx(B_SOURCE)

    def test_a_card_reset_is_given_its_id_again(self, two_cards_run):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from cards[1].reset()
            said = yield from fabric.mend()
            identity = yield from cards[1].identify()
            return said, (yield from fabric.ready()), identity.accelerator_id

        said, ready, b_s_id = two_cards_run(steps, from_rom=True)

        assert LinkWentDown(card=1, port=B_S_PORT, came_up_again=True) in said
        assert IdGiven(card=1, id=B) in said
        assert ready
        assert b_s_id == B

    def test_watching_links_that_do_not_change_says_none_did_when_its_time_is_up(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            # With no interrupt, as on a host that does not take it.
            fabric = sp.FabricManager(switch, cards)
            yield from fabric.bring_up([A, B])
            return (yield from fabric.watch(timeout=SOON))

        assert two_cards_run(steps) is False

    def test_a_fabric_whose_links_are_as_they_were_is_left_as_it_was(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            return (yield from fabric.mend())

        assert two_cards_run(steps) == []

    def test_brought_up_degraded_it_leaves_out_a_card_and_brings_it_in_later(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from take_down(switch, B_S_PORT)
            left_out = yield from fabric.bring_up(
                [A, B], timeout=SOON, degraded=True
            )
            ready = yield from fabric.ready()
            yield from let_up(switch, B_S_PORT)
            changed = yield from fabric.watch()
            said = yield from fabric.mend()
            b_says = yield from cards[1].identify()
            return left_out, ready, changed, said, b_says

        left_out, ready, changed, said, b_says = two_cards_run(steps)

        assert left_out == [1]
        assert ready
        assert changed
        assert LinkCameUp(card=1, port=B_S_PORT) in said
        assert IdGiven(card=1, id=B) in said
        assert b_says.accelerator_id == B

    def test_given_no_time_for_a_link_it_reset_to_train_it_says_so(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from take_down(switch, B_S_PORT)
            yield from soon(fabric.links, lambda up: not up[B_S_PORT])
            said = yield from fabric.mend(timeout=0)
            return said, (yield from fabric.ready())

        said, ready = two_cards_run(steps)

        assert PortReset(port=B_S_PORT, trained_again=False) in said
        assert LinkStayedDown(card=1, port=B_S_PORT) in said
        assert not ready

    def test_a_port_it_held_down_itself_is_left_down_and_its_card_out(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from fabric.hold_down(B_S_PORT)
            yield from soon(fabric.links, lambda up: not up[B_S_PORT])
            said = yield from fabric.mend()
            links = yield from fabric.links()
            return said, links, (yield from fabric.ready())

        said, links, ready = two_cards_run(steps)

        assert PortKeptDown(port=B_S_PORT) in said
        assert CardTakenOut(card=1) in said
        assert not any(isinstance(event, PortReset) for event in said)
        assert not links[B_S_PORT]
        assert ready


class TestWhatTheFabricManagerSaysItSawAndDid:
    @pytest.mark.parametrize(
        ("event", "line"),
        [
            (
                LinkWentDown(card=2, port=3, came_up_again=False),
                "saw card 2's link go down, on port 3",
            ),
            (
                LinkWentDown(card=2, port=3, came_up_again=True),
                "saw card 2's link go down and come up again, on port 3",
            ),
            (
                LinkCameUp(card=2, port=3),
                "saw card 2's link come up, on port 3",
            ),
            (
                LinkStayedDown(card=2, port=3),
                "saw card 2's link stay down, on port 3",
            ),
            (FabricMarked(ready=False), "did mark the fabric not ready"),
            (FabricMarked(ready=True), "did mark the fabric ready"),
            (CardTakenOut(card=2), "did take card 2 out of the fabric"),
            (
                PortReset(port=3, trained_again=True),
                "did reset port 3, and its link trained again",
            ),
            (
                PortReset(port=3, trained_again=False),
                "did reset port 3, and its link did not train again",
            ),
            (
                PortKeptDown(port=3),
                "did keep port 3 down, as the fabric manager holds it",
            ),
            (IdGiven(card=2, id=0x3C), "did give card 2 its ID 0x3c"),
            (Routed(id=0x3C, port=3), "did route ID 0x3c to port 3"),
        ],
    )
    def test_each_event_says_itself_in_a_line(self, event, line):
        assert str(event) == line


@pytest.mark.platform
class TestWhatTheLinkRefuses:
    def test_an_access_outside_the_window_is_refused_with_its_step(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            card_a, card_b = cards
            yield from fabric.bring_up([A, B])
            yield from card_b.load(b_s_program().image())
            handle = yield from card_a.load(reading(B, EXPORTED - 8).image())
            return (yield from failure_of(card_a.run(handle, bytes(16), 16)))

        failure = two_cards_run(steps)

        assert failure.status == accelerator_response.STATUS_OUTSIDE_WINDOW
        assert failure.detail == 1

    def test_an_access_after_the_exporting_program_is_unloaded_is_refused(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            card_a, card_b = cards
            yield from fabric.bring_up([A, B])
            yield from card_b.unload(
                (yield from card_b.load(b_s_program().image()))
            )
            handle = yield from card_a.load(reading(B, SOURCE).image())
            return (yield from failure_of(card_a.run(handle, bytes(16), 16)))

        failure = two_cards_run(steps)

        assert failure.status == accelerator_response.STATUS_OUTSIDE_WINDOW

    def test_an_access_to_an_id_with_no_route_is_refused_with_its_step(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            handle = yield from cards[0].load(reading(NOBODY, 0).image())
            return (yield from failure_of(cards[0].run(handle, bytes(16), 16)))

        failure = two_cards_run(steps)

        assert failure.status == accelerator_response.STATUS_NO_ROUTE
        assert failure.detail == 1

    def test_a_program_that_uses_the_link_before_the_fabric_is_ready_is_refused(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            try:
                yield from cards[0].load(reading(B, 0).image())
            except sp.FabricNotReady as refusal:
                return refusal
            return None

        assert isinstance(two_cards_run(steps), sp.FabricNotReady)

    def test_a_link_taken_down_is_seen_by_the_firmware_and_the_host(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from take_down(switch, B_S_PORT)
            links = yield from soon(fabric.links, lambda up: not up[B_S_PORT])
            b_says = yield from soon(
                cards[1].identify, lambda identity: not identity.link_up
            )
            return links, b_says.link_up

        links, b_s_link_up = two_cards_run(steps)

        assert links == [True, False]
        assert not b_s_link_up

    def test_a_link_the_switch_lets_up_again_trains_again_with_no_one_asking(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from take_down(switch, B_S_PORT)
            yield from soon(fabric.links, lambda up: not up[B_S_PORT])
            yield from let_up(switch, B_S_PORT)
            links = yield from soon(fabric.links, all)
            b_says = yield from soon(
                cards[1].identify, lambda identity: identity.link_up
            )
            return links, b_says.link_up

        links, b_s_link_up = two_cards_run(steps)

        assert links == [True, True]
        assert b_s_link_up

    def test_a_card_reset_takes_its_link_down_and_its_firmware_brings_it_up(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from fabric.bring_up([A, B])
            yield from clear_changed(switch, B_S_PORT)
            yield from cards[1].reset()
            links = yield from soon(fabric.links, all)
            status = yield from port_status(switch, B_S_PORT)
            return links, status, (yield from cards[1].identify())

        links, status, b_says = two_cards_run(steps, from_rom=True)

        assert links == [True, True]
        assert status & scale_up_switch.PORT_STATUS_CHANGED
        assert b_says.link_up

    def test_a_step_across_a_link_that_is_down_is_refused_with_its_step(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            card_a, card_b = cards
            yield from fabric.bring_up([A, B])
            yield from card_b.load(b_s_program().image())
            yield from take_down(switch, B_S_PORT)
            yield from soon(fabric.links, lambda up: not up[B_S_PORT])
            handle = yield from card_a.load(reading(B, SOURCE).image())
            return (yield from failure_of(card_a.run(handle, bytes(16), 16)))

        failure = two_cards_run(steps)

        assert failure.status == accelerator_response.STATUS_LINK_DOWN
        assert failure.detail == 1

    def test_a_run_waiting_when_its_link_goes_down_ends_saying_so_and_where(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            card_b = cards[1]
            yield from fabric.bring_up([A, B])
            handle = yield from card_b.load(waiting_for_a())
            job = yield from card_b.execute(handle, bytes(16), 16)
            # 💡 The run must already be waiting when the link goes down,
            # which is what this test is about: one that started after
            # would wait for A's flag for ever. The card says nothing as a
            # run starts, so the host waits a while far longer than that
            # takes; in the one kernel this board is, it is the same
            # moment every time.
            yield sp.wait(A_WHILE)
            yield from take_down(switch, B_S_PORT)
            return (yield from failure_of(card_b.wait(job)))

        failure = two_cards_run(steps)

        assert failure.status == accelerator_response.STATUS_LINK_DOWN
        assert failure.detail == WAITING_STEP

    def test_a_fabric_whose_link_never_comes_up_names_the_card(
        self, two_cards_run
    ):
        def steps(cards, fabric, switch):
            yield from take_down(switch, B_S_PORT)
            try:
                yield from fabric.bring_up([A, B], timeout=SOON)
            except TimeoutError as refusal:
                return str(refusal)
            return None

        # The board gives card n the serial number n.
        assert "[1]" in two_cards_run(steps)


class TestAScaleUpBoard:
    def test_with_more_cards_than_root_ports_left_for_them_is_refused(self):
        with pytest.raises(ValueError, match=r"5 cards.*switch"):
            accelerator(host=idle_host, cards=6, scale_up=True)


class CountingReads:
    """The switch's registers, with a count of the `reads` of them."""

    def __init__(self, switch):
        self._switch = switch
        self.reads = 0

    def read(self, register):
        self.reads += 1
        return self._switch.read(register)

    def write(self, register, value):
        return self._switch.write(register, value)


def b_s_program():
    """Card B's: it exports its memory for A, and puts B_SOURCE in it.

    Its output is the whole of what it exports, as B sees it.
    """
    program = Program()
    source = program.input(len(B_SOURCE.tobytes()))
    exported = program.export(EXPORTED)
    # B_SOURCE is all above 0, so a ReLU of it is a copy.
    program.step(
        tensor_operations.RELU,
        [source],
        program.part(exported, SOURCE, 16),
    )
    program.output(exported)
    return program


def what_b_exports(card, handle):
    """Steps that run B's program, and return what B sees of its export:
    the floats at LANDING, and the counter."""
    seen = yield from card.run(handle, B_SOURCE.tobytes(), EXPORTED)
    landed = np.frombuffer(seen[LANDING:COUNTER], dtype=np.float32)
    return landed, int.from_bytes(seen[COUNTER : COUNTER + 4], "little")


def a_reads_writes_and_adds():
    """Card A's: reads B's SOURCE, adds its input, writes a ReLU of that to
    B's LANDING, and adds 5 to B's COUNTER. Its output is the sum."""
    program = Program()
    x = program.input(16)
    total = program.scratch(16)
    old = program.scratch(4)
    program.step(
        tensor_operations.ADD,
        [x, program.peer(B, SOURCE, 16)],
        total,
        parameters=(1, 4),
    )
    program.step(tensor_operations.RELU, [total], program.peer(B, LANDING, 16))
    program.atomic_add(program.peer(B, COUNTER, 4), 5, old)
    program.output(total)
    return program


def reading(peer, offset):
    """A program whose second step reads 16 bytes at `offset` of what card
    `peer` exports."""
    program = Program()
    x = program.input(16)
    y = program.scratch(16)
    program.step(tensor_operations.RELU, [x], y)
    program.step(tensor_operations.RELU, [program.peer(peer, offset, 16)], y)
    program.output(y)
    return program


def waiting_for_a():
    """The image of a program that waits, at step WAITING_STEP, for a word
    of its export that card A would add to, and A never does."""
    program = Program()
    x = program.input(16)
    exported = program.export(16)
    program.wait_for(
        program.part(exported, 0, 4), at_least=1, seen=program.scratch(4)
    )
    program.output(x)
    return program.image()


def take_down(switch, port):
    """Steps that have the switch hold one of its ports' links down."""
    yield from switch.write(
        scale_up_switch.PORT_CONTROL + port * 4,
        scale_up_switch.PORT_CONTROL_DOWN,
    )


def let_up(switch, port):
    """Steps that have the switch let one of its ports up again."""
    yield from switch.write(scale_up_switch.PORT_CONTROL + port * 4, 0)


def port_status(switch, port):
    """Steps that read the status of one of the switch's ports."""
    status = yield from switch.read(scale_up_switch.PORT_STATUS + port * 4)
    return status


def clear_changed(switch, port):
    """Steps that clear one of the switch's ports' CHANGED."""
    yield from switch.write(
        scale_up_switch.PORT_STATUS + port * 4,
        scale_up_switch.PORT_STATUS_CHANGED,
    )


def soon(look, until):
    """Steps that call `look` until what it gives satisfies `until`, for
    SOON at most, and return the last it gave."""
    waited = 0
    while True:
        seen = yield from look()
        if until(seen) or waited >= SOON:
            return seen
        yield sp.wait(sp.us(1))
        waited += sp.us(1)


def failure_of(steps):
    """Steps that carry out `steps` and return the AcceleratorError they
    raise, or fail if they raise none."""
    try:
        yield from steps
    except AcceleratorError as error:
        return error
    raise AssertionError("The card did what it was asked, and should not.")
