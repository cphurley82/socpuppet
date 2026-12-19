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
from collections.abc import Sequence
from typing import Literal

from socpuppet import boot_image, transformer
from socpuppet.accelerator_host import Card, Handle
from socpuppet.accelerator_messages import WORD
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import (
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
)
from socpuppet.boards.accelerator_card import (
    AcceleratorCard,
    add_accelerator_behind_an_endpoint,
    card_group,
    scripted_firmware,
)
from socpuppet.boards.boot import from_rom
from socpuppet.boards.cpu_kit import BOOT_FLASH_BASE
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
    PcieSwitchDriver,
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
        else functools.partial(_SCRIPTS[scenario], split=split)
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


# ---- What can go wrong, and the host's software mending it.


def _link_down(*, split: Split) -> Steps[None]:
    """The switch takes a card's link down in the middle of a job.

    💡 The host holds the port down straight after it has started the
    cards' runs, so where each run is then depends on the moment: run it
    in one kernel. Every run ends, saying why, whatever the moment.
    """
    cards = yield from bring_up_the_cards()
    switch = yield from bring_up_the_switch()
    fabric = FabricManager(switch, cards)
    yield from fabric.bring_up(IDS)
    split_up = programs(split, transformer.Transformer())
    handles = yield from _load(cards, split_up)
    first = [transformer.context(transformer.encode(PROMPT))] * CARDS
    try:
        yield from _start_and(
            cards, handles, first, split_up, _hold_down(switch, UNLUCKY)
        )
    except CollectiveError as failure:
        yield from _say_how_each_ended(failure)
        handles = yield from _mend_and_load_again(
            cards, fabric, handles, split_up
        )
    yield from _answer_with(cards, handles, split_up)
    yield from _say("done")


def _start_and(
    cards: Sequence[Card],
    handles: Sequence[int],
    inputs: Sequence[bytes],
    split_up: Sequence[Program],
    fault: Steps[None],
) -> Steps[list[bytes]]:
    """Start a group's runs, do `fault` to the blade, and finish them."""
    jobs = yield from start_together(
        cards,
        handles,
        inputs,
        [program.output_length for program in split_up],
    )
    yield from fault
    return (yield from finish_together(cards, jobs))


def _hold_down(switch: PcieSwitchDriver, port: int) -> Steps[None]:
    """The fault: the switch holds `port` down, mid-job.

    The port is held down through the switch's register, not by the fabric
    manager, which would keep it down on purpose: to the manager it is a
    fault, as a cable pulled out would be.
    """
    yield from _say(f"fault: the switch holds port {port} down, mid-job")
    yield from switch.write(
        scale_up_switch.PORT_CONTROL + port * WORD.size,
        scale_up_switch.PORT_CONTROL_DOWN,
    )


def _reset(number: int, when: str) -> Steps[None]:
    """The fault: card `number` is reset through its register, `when`."""
    yield from _say(
        f"fault: card {number} is reset through its register, {when}"
    )
    yield write32(
        card_registers(number) + accelerator_rings.RESET,
        accelerator_rings.RESET_CARD,
    )


def _card_reset(*, split: Split) -> Steps[None]:
    """A card is reset by someone other than the host's runtime.

    The runtime notices as it next starts a run, and the fabric manager
    as it next looks at the links: the card is given its ID and its
    program again, and the other three keep theirs.
    """
    cards, fabric = yield from _the_fabric_up()
    split_up = programs(split, transformer.Transformer())
    handles = yield from _load(cards, split_up)
    yield from _answer_with(cards, handles, split_up)
    yield from _reset(UNLUCKY, "behind the runtime's back")
    try:
        yield from _answer_with(cards, handles, split_up)
    except StaleHandle:
        handles = yield from _mend_and_load_the_stale(
            cards, fabric, handles, split_up
        )
        yield from _answer_with(cards, handles, split_up)
    yield from _say("done")


def _card_reset_mid_job(*, split: Split) -> Steps[None]:
    """A card is reset while the four are in the middle of a collective.

    Its run is lost, for the card has forgotten it, and the others, which
    wait for its part, are aborted. The fabric manager gives the card its
    ID again, every program is loaded again, and the four answer. 💡 Where
    the others' runs are depends on the moment, as in `_link_down`.
    """
    cards, fabric = yield from _the_fabric_up()
    split_up = programs(split, transformer.Transformer())
    handles = yield from _load(cards, split_up)
    first = [transformer.context(transformer.encode(PROMPT))] * CARDS
    try:
        yield from _start_and(
            cards, handles, first, split_up, _reset(UNLUCKY, "mid-job")
        )
    except CollectiveError as failure:
        yield from _say_how_each_ended(failure)
        handles = yield from _mend_and_load_again(
            cards, fabric, handles, split_up
        )
    yield from _answer_with(cards, handles, split_up)
    yield from _say("done")


def _route_to_nobody(*, split: Split) -> Steps[None]:
    """A card's program names an accelerator ID that has no route.

    Its run ends at the step that sends there, the others' that wait for
    it are aborted, and the right programs loaded afterwards answer.
    """
    cards, fabric = yield from _the_fabric_up()
    model = transformer.Transformer()
    split_up = programs(split, model)
    wrong = list(IDS)
    wrong[LATE] = NOBODY
    mistaken = list(split_up)
    mistaken[UNLUCKY] = programs(split, model, wrong)[UNLUCKY]
    yield from _say(
        f"fault: card {UNLUCKY}'s program names ID {NOBODY:#x} for card "
        f"{LATE}, and no route leads there"
    )
    handles = yield from _load(cards, mistaken)
    try:
        yield from _answer_with(cards, handles, split_up)
    except CollectiveError as failure:
        yield from _say_how_each_ended(failure)
        handles = yield from _mend_and_load_again(
            cards, fabric, handles, split_up
        )
    yield from _answer_with(cards, handles, split_up)
    yield from _say("done")


def _late_card(*, split: Split) -> Steps[None]:
    """A card's link comes up after the fabric was made without it.

    The work runs on the three cards that are there; once the fourth's
    link comes up the fabric manager brings it in, and what the three
    hold is not disturbed: they all-reduce again, and then the four answer.
    """
    cards = yield from bring_up_the_cards()
    switch = yield from bring_up_the_switch()
    fabric = FabricManager(switch, cards)
    yield from _say(f"fault: card {LATE}'s link is not in yet")
    yield from fabric.hold_down(LATE)
    for number in (yield from fabric.bring_up(IDS, degraded=True)):
        yield from _say(f"saw card {number} left out of the fabric")
    three = cards[:LATE]
    summing = [_summing(rank, IDS[:LATE]) for rank in range(LATE)]
    handles = yield from _load(three, summing)
    yield from _all_reduce_on(three, handles)
    yield from _say(f"fault: card {LATE}'s link is in")
    yield from fabric.let_up(LATE)
    if (yield from fabric.watch()):
        yield from _say("saw a link change")
    yield from _mend(fabric)
    yield from _all_reduce_on(three, handles)
    for card, handle in zip(three, handles, strict=True):
        yield from card.unload(handle)
    split_up = programs(split, transformer.Transformer())
    yield from _answer_with(
        cards, (yield from _load(cards, split_up)), split_up
    )
    yield from _say("done")


_SCRIPTS = {
    "link down": _link_down,
    "card reset": _card_reset,
    "card reset mid-job": _card_reset_mid_job,
    "route to nobody": _route_to_nobody,
    "late card": _late_card,
}


def _the_fabric_up() -> Steps[tuple[list[Card], FabricManager]]:
    """The cards and the switch's fabric manager, the fabric up."""
    cards = yield from bring_up_the_cards()
    fabric = FabricManager((yield from bring_up_the_switch()), cards)
    yield from fabric.bring_up(IDS)
    return cards, fabric


def _load(
    cards: Sequence[Card], loading: Sequence[Program]
) -> Steps[list[Handle]]:
    """Load each card's program, by rank, and return the handles."""
    handles = []
    for card, program in zip(cards, loading, strict=True):
        handles.append((yield from card.load(program.image())))
    return handles


def _answer_with(
    cards: Sequence[Card], handles: Sequence[int], split_up: Sequence[Program]
) -> Steps[None]:
    """Answer the prompt with the loaded programs, and say the tokens."""
    answer = yield from transformer.answer_with(
        cards,
        handles,
        [program.output_length for program in split_up],
        transformer.encode(PROMPT),
        TOKENS,
    )
    yield from _say(f"tokens {transformer.decode(answer)}")


def _say_how_each_ended(failure: CollectiveError) -> Steps[None]:
    """Say how each card's run of a failed group ended."""
    for number, outcome in enumerate(failure.outcomes):
        yield from _say(f"saw card {number}'s run {how_it_ended(outcome)}")


def _mend_and_load_again(
    cards: Sequence[Card],
    fabric: FabricManager,
    handles: Sequence[int],
    loading: Sequence[Program],
) -> Steps[list[Handle]]:
    """Mend the fabric, and load every card's program again.

    🎓 An aborted collective leaves its flags half counted, so every
    program of the group is loaded afresh, as NCCL's communicators are
    made again after one is aborted.
    """
    yield from _mend(fabric)
    for card, handle in zip(cards, handles, strict=True):
        # A card that was reset holds its program no more.
        with contextlib.suppress(StaleHandle):
            yield from card.unload(handle)
    yield from _say("did load every card's program again")
    return (yield from _load(cards, loading))


def _mend_and_load_the_stale(
    cards: Sequence[Card],
    fabric: FabricManager,
    handles: Sequence[Handle],
    loading: Sequence[Program],
) -> Steps[list[Handle]]:
    """Mend the fabric, and load the reset cards' programs again.

    The other cards keep theirs.
    """
    stale = []
    for number, (card, handle) in enumerate(zip(cards, handles, strict=True)):
        try:
            yield from card.check(handle)
        except StaleHandle:
            yield from _say(
                f"saw card {number} was reset: its program's handle is stale"
            )
            stale.append(number)
    yield from _mend(fabric)
    fresh = list(handles)
    for number in stale:
        fresh[number] = yield from cards[number].load(loading[number].image())
        yield from _say(f"did load card {number}'s program again")
    return fresh


def _mend(fabric: FabricManager) -> Steps[None]:
    """Mend the fabric until it is whole, and say what was seen and done."""
    for event in (yield from fabric.mend_until_whole()):
        yield from _say(str(event))


def _summing(rank: int, ids: Sequence[int]) -> Program:
    """The program of card `rank` of `ids` that all-reduces its input."""
    program = Program()
    part = program.input(_SUMMED * 4)
    program.output(Communicator(program, rank=rank, ids=ids).all_reduce(part))
    return program


#: How many floats the late card's scenario all-reduces.
_SUMMED = 4


def _all_reduce_on(
    cards: Sequence[Card], handles: Sequence[int]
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
    yield from _say(
        f"did all-reduce on cards {named} and {len(cards) - 1}, {verdict}"
    )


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
        else lambda: _give(platform, card, image, rom),
    )


def _give(
    platform: Platform, card: AcceleratorCard, image: str, rom: str | None
) -> None:
    """Load `image` into a card's RAM, or with `rom` boot it from flash.

    The boot ROM's program goes in the card's ROM, and `image` in its flash.
    """
    cpu = card.cpu.socket
    if rom is None:
        platform.load_elf(image, via=cpu)
        return
    platform.load_elf(rom, via=cpu)
    platform.poke(BOOT_FLASH_BASE, boot_image.wrap(image), via=cpu)
