"""The blade: a host and four accelerator cards on a scale-up link.

    host ══ pcie  ══ card  ─ port ══ scale_up  ══╗
     ║   ══ pcie1 ══ card1 ─ port ══ scale_up1 ══╣
     ║   ══ pcie2 ══ card2 ─ port ══ scale_up2 ══╬═ 🎭 switch
     ║   ══ pcie3 ══ card3 ─ port ══ scale_up3 ══╝     ║
     ╚══════ pcie_switch ══ endpoint ─────────────────╝

🎓 A blade is one server of an AI rack: a host CPU, a few accelerators on
PCIe beneath it, and a switch that joins the accelerators' own fast link,
so that they share a model between them without the host in the way.
NVIDIA's HGX boards are the best known: eight GPUs and NVSwitches beside
a host. This one has four cards, and the switch is 🎭 socpuppet's
stand-in (docs/models/scale-up-switch.md).

It is a board of six SoCs (`sp.Board`), described once and placed onto
any number of cores (`sp.run_on_cores`, docs/placement.md):

- **host**: a 🎭 scripted host, a Python script with root ports and a
  console. It is the switch's fabric manager, and it has the cards
  answer a prompt with the small transformer (`socpuppet.transformer`).
- **switch**: the switch, and the PCIe function the host manages it
  through. 🎓 A real scale-up switch is a chip of its own, so it is a SoC
  of its own here; it is listed after the host, so that on fewer cores
  than SoCs it shares the host's process, the end of every link it has.
- **card** to **card3**: the accelerator cards, each beneath a root port
  of the host's, card n on the switch's port n, with the Zephyr firmware
  (`card_image`) or 🎭 the Python stand-in for it.

The host says what it does on its console, "host", a line each:

- `refused ...`: a refusal, and why: the host first loads a program
  that uses the link before the fabric is up, and is refused.
- `fault ...`: in a `scenario`, what goes wrong, which the host's own
  script does to the blade as a person at its console would.
- `saw ...` and `did ...`: what the host's software saw of it, and what
  it did to mend it.
- `tokens ...`: the letters the cards answered the prompt with.
- `sent card...`: what each card sent across the scale-up link, as the
  switch counted it: writes, atomics, reads and bytes.
- `done`, once it has finished, whatever came of it.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable, Sequence
from typing import Literal

from socpuppet import transformer
from socpuppet.accelerator_host import Card, Handle
from socpuppet.accelerator_messages import WORD
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import (
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
)
from socpuppet.boards.accelerator_card import (
    add_accelerator_behind_an_endpoint,
    card_group,
    scripted_firmware,
)
from socpuppet.boards.boot import from_rom
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.drive import endpoint_ports, pcie_link, root_complex_ports
from socpuppet.boards.host import IO_BASE, UART_OFFSET
from socpuppet.boards.scale_up import add_scale_up_switch_behind_an_endpoint
from socpuppet.boards.scripted_host import (
    add_scripted_host,
)
from socpuppet.collectives import (
    Communicator,
    finish_together,
    how_it_ended,
    run_together,
    start_together,
)
from socpuppet.components import Ns16550, ScaleUpPort, ScaleUpSwitch
from socpuppet.errors import (
    CollectiveError,
    FabricNotReady,
    StaleHandle,
)
from socpuppet.fabric_manager import (
    FabricManager,
    SwitchDriver,
)
from socpuppet.ops import Steps, write, write32
from socpuppet.placement import Board, Soc
from socpuppet.platform import Platform
from socpuppet.regs import accelerator_rings, scale_up_switch

#: How many cards the blade has.
CARDS = 4
#: The accelerator IDs the host's fabric manager gives the cards, by rank.
IDS = (0x0A, 0x2B, 0x3C, 0x4D)
#: What the host asks the cards, and how many tokens they answer with.
PROMPT = "the puppet show begins"
TOKENS = 8
#: The two ways the model is split across the cards: layer by layer, or
#: as a pipeline (`socpuppet.transformer`).
type Split = Literal["tensor parallel", "pipeline parallel"]
SPLITS: tuple[Split, ...] = ("tensor parallel", "pipeline parallel")
#: Where the host has its console: where the host board has its UART.
UART_BASE = IO_BASE + UART_OFFSET
#: The device the switch's management function is on the host's bus:
#: the one after the cards'.
SWITCH_DEVICE = CARDS
#: What can go wrong on the blade, each a scenario of its own
#: (docs/blade.md#when-things-go-wrong).
type Scenario = Literal[
    "link down",
    "card reset",
    "card reset mid-job",
    "route to nobody",
    "late card",
]
SCENARIOS: tuple[Scenario, ...] = (
    "link down",
    "card reset",
    "card reset mid-job",
    "route to nobody",
    "late card",
)
#: The card each scenario goes wrong on, and the switch's port it is on.
UNLUCKY = 2
LATE = 3
#: An accelerator ID no route leads to.
NOBODY = 0x3FF


def blade(
    board: Board,
    *,
    split: Split,
    card_image: str | None = None,
    card_rom: str | None = None,
    held_down: int | None = None,
    scenario: Scenario | None = None,
) -> None:
    """Describe the blade, the model split across its cards as `split` says.

    Each card runs `card_image`, the Zephyr firmware's ELF file, or 🎭
    with None the Python stand-in for it. With `card_rom`, the boot ROM's
    ELF file, each card boots from its ROM, with `card_image` in its flash:
    ⚠️ a card that is reset needs it, since Zephyr loaded into RAM sets
    its variables only once. With `held_down`, a port of the switch's, the
    host holds that card's link down before it brings the fabric up, and
    the fabric manager names the card. With `scenario`, something goes
    wrong, and the host's software mends it (`SCENARIOS`).
    """
    if split not in SPLITS:
        raise ValueError(
            f"The blade was asked to split its model {split!r}, and splits "
            f"it {' or '.join(repr(each) for each in SPLITS)}."
        )
    if scenario is not None and scenario not in SCENARIOS:
        raise ValueError(
            f"The blade was asked for the scenario {scenario!r}, and has "
            f"{', '.join(repr(each) for each in SCENARIOS)}."
        )
    board.soc(
        "host",
        functools.partial(
            _the_host, split=split, held_down=held_down, scenario=scenario
        ),
    )
    board.soc("switch", _the_switch)
    for number in range(CARDS):
        board.soc(
            _card(number),
            functools.partial(
                _a_card, number=number, image=card_image, rom=card_rom
            ),
        )
    to_switch, from_switch = ScaleUpPort.link_ports()
    for number in range(CARDS):
        card = _card(number)
        pcie_link(board, f"pcie{number or ''}", "host", card, device=number)
        down, up = ScaleUpSwitch.link_ports(number)
        board.link(
            f"scale_up{number or ''}",
            card,
            "switch",
            to_b=(to_switch, up),
            to_a=(down, from_switch),
            extensions="scale_up",
        )
    pcie_link(board, "pcie_switch", "host", "switch", device=SWITCH_DEVICE)


def programs(
    split: Split, model: transformer.Transformer, ids: Sequence[int] = IDS
) -> list[Program]:
    """Each card's program, by rank, for the model split as `split` says.

    `ids` are the cards' accelerator IDs as the programs have them.
    """
    if split == "tensor parallel":
        return [
            model.split_layer_by_layer(rank=rank, ids=ids)
            for rank in range(len(ids))
        ]
    return [
        model.split_as_a_pipeline(rank=rank, ids=ids)
        for rank in range(len(ids))
    ]


def _card(number: int) -> str:
    """Card `number`'s SoC's name, which is its group's too."""
    return f"card{number or ''}"


def _the_host(
    platform: Platform,
    *,
    split: Split,
    held_down: int | None,
    scenario: Scenario | None,
) -> Soc:
    group = platform.group("host")
    script = (
        functools.partial(_answer, split=split, held_down=held_down)
        if scenario is None
        else functools.partial(_play, scenario, split=split)
    )
    host = add_scripted_host(
        platform,
        script,
        group=group,
        root_ports=True,
        devices=CARDS + 1,
    )
    uart = group.add("uart", Ns16550())
    host.bus.map(uart.socket, base=UART_BASE)
    return Soc(
        consoles={"host": uart}, ports=root_complex_ports(host.root_complex)
    )


def _answer(*, split: Split, held_down: int | None) -> Steps[None]:
    """The host's script: the fabric brought up, and the prompt answered."""
    cards = yield from bring_up_the_cards()
    switch = yield from bring_up_the_switch()
    fabric = FabricManager(switch, cards)
    split_up = programs(split, transformer.Transformer())
    try:
        yield from cards[0].load(split_up[0].image())
    except FabricNotReady as refusal:
        yield from _say(f"refused {refusal}")
    if held_down is not None:
        yield from switch.write(
            scale_up_switch.PORT_CONTROL + held_down * 4,
            scale_up_switch.PORT_CONTROL_DOWN,
        )
    try:
        yield from fabric.bring_up(IDS)
    except TimeoutError as refusal:
        yield from _say(f"refused {refusal}")
        yield from _say("done")
        return
    answer = yield from transformer.answer(
        cards, split_up, transformer.encode(PROMPT), TOKENS
    )
    yield from _say(f"tokens {transformer.decode(answer)}")
    for number, sent in enumerate((yield from fabric.traffic())):
        yield from _say(
            f"sent {_card(number)}: {sent.writes} writes, {sent.atomics} "
            f"atomics, {sent.reads} reads, {sent.bytes} bytes"
        )
    yield from _say("done")


def _play(scenario: Scenario, *, split: Split) -> Steps[None]:
    """The host's script in a scenario: the cards and switch opened."""
    cards = yield from bring_up_the_cards()
    switch = yield from bring_up_the_switch()
    faults = Faults([card_registers(n) for n in range(CARDS)], switch)
    yield from play(scenario, cards, switch, faults, split=split, say=_say)


# ---- What can go wrong, and the host's software mending it.


#: How the host's software says a line: on the scripted host's console, or
#: wherever a host outside the simulation keeps what it said.
type Say = Callable[[str], Steps[None]]


class Faults:
    """🧵 What goes wrong in a scenario, done to the blade by its host.

    As a person at the host's console would do it: a card reset through its
    own register, behind its runtime's back, and a port of the switch's
    held down through the switch's register, behind the fabric manager's,
    which takes it for a fault, as it would a cable pulled out. `cards` is
    where the host placed each card's registers, by number, and `switch`
    the driver of the switch's management function.
    """

    def __init__(self, cards: Sequence[int], switch: SwitchDriver) -> None:
        self._cards = tuple(cards)
        self._switch = switch

    def reset_card(self, number: int) -> Steps[None]:
        """Reset card `number` through its register."""
        yield write32(
            self._cards[number] + accelerator_rings.RESET,
            accelerator_rings.RESET_CARD,
        )

    def hold_down(self, port: int) -> Steps[None]:
        """Have the switch hold `port`'s link down."""
        yield from self._switch.write(
            scale_up_switch.PORT_CONTROL + port * WORD.size,
            scale_up_switch.PORT_CONTROL_DOWN,
        )

    def let_up(self, port: int) -> Steps[None]:
        """Have the switch let `port`'s link up again."""
        yield from self._switch.write(
            scale_up_switch.PORT_CONTROL + port * WORD.size, 0
        )


def play(
    scenario: Scenario,
    cards: Sequence[Card],
    switch: SwitchDriver,
    faults: Faults,
    *,
    split: Split,
    say: Say,
) -> Steps[None]:
    """🧵 The host's steps in `scenario`, on any host that carries them out.

    The cards are enabled and the switch's function open; the fabric is
    not yet up. `faults` does what goes wrong, and `say` says each line of
    what the host saw and did (docs/blade.md#when-things-go-wrong). In the
    simulation the blade's scripted host carries them out; outside it,
    `socpuppet.user_space.UserSpaceHost` does.
    """
    show = _Scenarios(cards, switch, faults, split=split, say=say)
    yield from {
        "link down": show.link_down,
        "card reset": show.card_reset,
        "card reset mid-job": show.card_reset_mid_job,
        "route to nobody": show.route_to_nobody,
        "late card": show.late_card,
    }[scenario]()
    yield from say("done")


class _Scenarios:
    """The host's software in each scenario, and what they share."""

    def __init__(
        self,
        cards: Sequence[Card],
        switch: SwitchDriver,
        faults: Faults,
        *,
        split: Split,
        say: Say,
    ) -> None:
        self._cards = list(cards)
        self._fabric = FabricManager(switch, cards)
        self._faults = faults
        self._split = split
        self._say = say
        self._programs = programs(split, transformer.Transformer())

    def link_down(self) -> Steps[None]:
        """The switch takes a card's link down in the middle of a job.

        💡 The host holds the port down straight after it has started the
        cards' runs, so where each run is then depends on the moment: run
        it in one kernel. Every run ends, saying why, whatever the moment;
        and if they had all finished first, the fabric is mended all the
        same, as the link is down.
        """
        yield from self._fabric.bring_up(IDS)
        handles = yield from self._load(self._programs)
        yield from self._start_and(handles, self._hold_down(UNLUCKY))
        handles = yield from self._mend_and_load_again(handles)
        yield from self._answer_with(handles)

    def card_reset(self) -> Steps[None]:
        """A card is reset by someone other than the host's runtime.

        The runtime notices as it next starts a run, and the fabric
        manager as it next looks at the links: the card is given its ID
        and its program again, and the other three keep theirs.
        """
        yield from self._fabric.bring_up(IDS)
        handles = yield from self._load(self._programs)
        yield from self._answer_with(handles)
        yield from self._reset(UNLUCKY, "behind the runtime's back")
        try:
            yield from self._answer_with(handles)
        except StaleHandle:
            handles = yield from self._mend_and_load_the_stale(handles)
            yield from self._answer_with(handles)

    def card_reset_mid_job(self) -> Steps[None]:
        """A card is reset while the four are in the middle of a collective.

        Its run is lost, for the card has forgotten it, and the others,
        which wait for its part, are aborted. The fabric manager gives the
        card its ID again, every program is loaded again, and the four
        answer. 💡 Where the others' runs are depends on the moment, as in
        `link_down`.
        """
        yield from self._fabric.bring_up(IDS)
        handles = yield from self._load(self._programs)
        yield from self._start_and(handles, self._reset(UNLUCKY, "mid-job"))
        handles = yield from self._mend_and_load_again(handles)
        yield from self._answer_with(handles)

    def route_to_nobody(self) -> Steps[None]:
        """A card's program names an accelerator ID that has no route.

        Its run ends at the step that sends there, the others' that wait
        for it are aborted, and the right programs loaded afterwards
        answer.
        """
        yield from self._fabric.bring_up(IDS)
        wrong = list(IDS)
        wrong[LATE] = NOBODY
        mistaken = list(self._programs)
        mistaken[UNLUCKY] = programs(
            self._split, transformer.Transformer(), wrong
        )[UNLUCKY]
        yield from self._say(
            f"fault: card {UNLUCKY}'s program names ID {NOBODY:#x} for card "
            f"{LATE}, and no route leads there"
        )
        handles = yield from self._load(mistaken)
        try:
            yield from self._answer_with(handles)
        except CollectiveError as failure:
            yield from self._say_how_each_ended(failure)
            handles = yield from self._mend_and_load_again(handles)
        yield from self._answer_with(handles)

    def late_card(self) -> Steps[None]:
        """A card's link comes up after the fabric was made without it.

        The work runs on the three cards that are there; once the fourth's
        link comes up the fabric manager brings it in, and what the three
        hold is not disturbed: they all-reduce again, and then the four
        answer.
        """
        yield from self._say(f"fault: card {LATE}'s link is not in yet")
        yield from self._faults.hold_down(LATE)
        for number in (yield from self._fabric.bring_up(IDS, degraded=True)):
            yield from self._say(f"saw card {number} left out of the fabric")
        three = self._cards[:LATE]
        summing = [_summing(rank, IDS[:LATE]) for rank in range(LATE)]
        handles = yield from self._load(summing, three)
        yield from self._all_reduce_on(three, handles)
        yield from self._say(f"fault: card {LATE}'s link is in")
        yield from self._faults.let_up(LATE)
        if (yield from self._fabric.watch()):
            yield from self._say("saw a link change")
        yield from self._mend()
        yield from self._all_reduce_on(three, handles)
        for card, handle in zip(three, handles, strict=True):
            yield from card.unload(handle)
        yield from self._answer_with((yield from self._load(self._programs)))

    def _start_and(
        self, handles: Sequence[int], fault: Steps[None]
    ) -> Steps[None]:
        """Start the group's runs, do `fault`, and see how each ended."""
        jobs = yield from start_together(
            self._cards,
            handles,
            [transformer.context(transformer.encode(PROMPT))] * CARDS,
            [program.output_length for program in self._programs],
        )
        yield from fault
        try:
            yield from finish_together(self._cards, jobs)
        except CollectiveError as failure:
            yield from self._say_how_each_ended(failure)

    def _hold_down(self, port: int) -> Steps[None]:
        """The fault: the switch holds `port` down, mid-job."""
        yield from self._say(
            f"fault: the switch holds port {port} down, mid-job"
        )
        yield from self._faults.hold_down(port)

    def _reset(self, number: int, when: str) -> Steps[None]:
        """The fault: card `number` is reset through its register, `when`."""
        yield from self._say(
            f"fault: card {number} is reset through its register, {when}"
        )
        yield from self._faults.reset_card(number)

    def _load(
        self,
        loading: Sequence[Program],
        cards: Sequence[Card] | None = None,
    ) -> Steps[list[Handle]]:
        """Load each card's program, by rank, and return the handles.

        Onto `cards`, or every card.
        """
        handles = []
        for card, program in zip(
            self._cards if cards is None else cards, loading, strict=True
        ):
            handles.append((yield from card.load(program.image())))
        return handles

    def _answer_with(self, handles: Sequence[int]) -> Steps[None]:
        """Answer the prompt with the loaded programs, and say the tokens."""
        answer = yield from transformer.answer_with(
            self._cards,
            handles,
            [program.output_length for program in self._programs],
            transformer.encode(PROMPT),
            TOKENS,
        )
        yield from self._say(f"tokens {transformer.decode(answer)}")

    def _say_how_each_ended(self, failure: CollectiveError) -> Steps[None]:
        """Say how each card's run of a failed group ended."""
        for number, outcome in enumerate(failure.outcomes):
            yield from self._say(
                f"saw card {number}'s run {how_it_ended(outcome)}"
            )

    def _mend_and_load_again(
        self, handles: Sequence[int]
    ) -> Steps[list[Handle]]:
        """Mend the fabric, and load every card's program again.

        🎓 An aborted collective leaves its flags half counted, so every
        program of the group is loaded afresh, as NCCL's communicators are
        made again after one is aborted.
        """
        yield from self._mend()
        for card, handle in zip(self._cards, handles, strict=True):
            # A card that was reset holds its program no more.
            with contextlib.suppress(StaleHandle):
                yield from card.unload(handle)
        yield from self._say("did load every card's program again")
        return (yield from self._load(self._programs))

    def _mend_and_load_the_stale(
        self, handles: Sequence[Handle]
    ) -> Steps[list[Handle]]:
        """Mend the fabric, and load the reset cards' programs again.

        The other cards keep theirs.
        """
        stale = []
        for number, (card, handle) in enumerate(
            zip(self._cards, handles, strict=True)
        ):
            try:
                yield from card.check(handle)
            except StaleHandle:
                yield from self._say(
                    f"saw card {number} was reset: its program's handle is "
                    "stale"
                )
                stale.append(number)
        yield from self._mend()
        fresh = list(handles)
        for number in stale:
            fresh[number] = yield from self._cards[number].load(
                self._programs[number].image()
            )
            yield from self._say(f"did load card {number}'s program again")
        return fresh

    def _mend(self) -> Steps[None]:
        """Mend the fabric until it is whole, and say what was done."""
        for event in (yield from self._fabric.mend_until_whole()):
            yield from self._say(str(event))

    def _all_reduce_on(
        self, cards: Sequence[Card], handles: Sequence[int]
    ) -> Steps[None]:
        """All-reduce on `cards`, and say whether the sums are numpy's."""
        import numpy as np

        parts = [
            np.arange(_SUMMED, dtype="<f4") * (rank + 1)
            for rank in range(len(cards))
        ]
        outputs = yield from run_together(
            cards,
            handles,
            [part.tobytes() for part in parts],
            [_SUMMED * 4] * len(cards),
        )
        total = parts[0]
        for part in parts[1:]:
            total = total + part
        named = ", ".join(str(number) for number in range(len(cards) - 1))
        verdict = (
            "as numpy adds"
            if all(output == total.tobytes() for output in outputs)
            else "not as numpy adds"
        )
        yield from self._say(
            f"did all-reduce on cards {named} and {len(cards) - 1}, {verdict}"
        )


def _summing(rank: int, ids: Sequence[int]) -> Program:
    """The program of card `rank` of `ids` that all-reduces its input."""
    program = Program()
    part = program.input(_SUMMED * 4)
    program.output(Communicator(program, rank=rank, ids=ids).all_reduce(part))
    return program


#: How many floats the late card's scenario all-reduces.
_SUMMED = 4


def _say(line: str) -> Steps[None]:
    """Steps that print `line` on the host's console."""
    for byte in f"{line}\n".encode():
        yield write(UART_BASE, bytes([byte]))


def _the_switch(platform: Platform) -> Soc:
    fabric = add_scale_up_switch_behind_an_endpoint(
        platform, ports=CARDS, group=platform.group("switch")
    )
    return Soc(
        ports={
            **endpoint_ports(fabric.endpoint),
            **{
                name: getattr(fabric.switch, name)
                for number in range(CARDS)
                for name in ScaleUpSwitch.link_ports(number)
            },
        }
    )


def _a_card(
    platform: Platform, *, number: int, image: str | None, rom: str | None
) -> Soc:
    card = add_accelerator_behind_an_endpoint(
        platform,
        group=card_group(platform, number),
        firmware=None if image else scripted_firmware().script,
        # 🎓 A real card's serial number is its own. A stand-in's is its
        # number, as the one-kernel board's are.
        serial_number=number,
        boot=from_rom if image and rom else None,
    )
    # It has one: the card was described behind it.
    assert card.endpoint is not None
    return Soc(
        ports={
            **endpoint_ports(card.endpoint),
            **{
                name: getattr(card.port, name)
                for name in ScaleUpPort.link_ports()
            },
        },
        load=None
        if image is None
        else lambda: load_firmware(
            platform, image, via=card.cpu.socket, rom=rom
        ),
    )
