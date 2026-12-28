"""The blade: a host and four accelerator cards on a scale-up link.

    host ══ pcie  ══ card  ─ port ══ scale_up  ══╗
     ║   ══ pcie1 ══ card1 ─ port ══ scale_up1 ══╣
     ║   ══ pcie2 ══ card2 ─ port ══ scale_up2 ══╬═ 🎭 switch
     ║   ══ pcie3 ══ card3 ─ port ══ scale_up3 ══╝     ║
     ╚══════ switch_management ══ endpoint ───────────╝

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

import functools

from socpuppet import transformer
from socpuppet.blade_scenarios import SCENARIOS, Faults, Scenario, play
from socpuppet.boards.accelerator import (
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    wait_for_an_interrupt,
)
from socpuppet.boards.accelerator_card import CardPrograms, card_name
from socpuppet.boards.drive import endpoint_ports, pcie_link, root_complex_ports
from socpuppet.boards.scale_up import (
    add_card_soc,
    add_scale_up_switch_behind_an_endpoint,
    switch_link,
    switch_ports,
)
from socpuppet.boards.scripted_host import add_console, add_scripted_host, say
from socpuppet.errors import FabricNotReady
from socpuppet.fabric_manager import FabricManager, hold_port_down
from socpuppet.ops import Steps
from socpuppet.placement import Board, Soc
from socpuppet.platform import Platform
from socpuppet.transformer import PROMPT, SPLITS, TOKENS, Split, programs

#: How many cards the blade has.
CARDS = 4
#: The accelerator IDs the host's fabric manager gives the cards, by rank.
IDS = (0x0A, 0x2B, 0x3C, 0x4D)
#: The device the switch's management function is on the host's bus:
#: the one after the cards'.
SWITCH_DEVICE = CARDS


def blade(
    board: Board,
    *,
    split: Split,
    card_image: str | None = None,
    card_rom: str | None = None,
    boots_from_host: bool = False,
    held_down: int | None = None,
    scenario: Scenario | None = None,
    cache: bool = False,
) -> None:
    """Describe the blade, the model split across its cards as `split` says.

    Each card runs `card_image`, the Zephyr firmware's ELF file, or 🎭
    with None the Python stand-in for it. With `card_rom`, the boot ROM's
    ELF file, each card boots from its ROM, with `card_image` in its flash:
    ⚠️ a card that is reset needs it, since Zephyr loaded into RAM sets
    its variables only once. With `boots_from_host` the cards have no flash,
    and the host boots each one, 🎭 the stand-ins too: `card_image` is then
    what it hands them, and the ROM and the loader are found beside that
    file, or `card_rom` is the ROM in place of the one there. With `held_down`,
    a port of the switch's, the host holds that card's link down before it
    brings the fabric up, and the fabric manager names the card. With
    `scenario`, something goes wrong, and the host's software mends it
    (`SCENARIOS`). With `cache`, the cards keep a key-value cache
    (`socpuppet.transformer`): a run is one token's, and a fault costs the host
    the cache.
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
    card_programs = CardPrograms(
        card_image, card_rom, from_host=boots_from_host
    )
    board.soc(
        "host",
        functools.partial(
            _the_host,
            card_programs=card_programs,
            split=split,
            held_down=held_down,
            scenario=scenario,
            cache=cache,
        ),
    )
    board.soc("switch", _the_switch)
    for number in range(CARDS):
        board.soc(
            card_name(number),
            functools.partial(
                add_card_soc, number=number, programs=card_programs
            ),
        )
    for number in range(CARDS):
        card = card_name(number)
        pcie_link(board, f"pcie{number or ''}", "host", card, device=number)
        switch_link(
            board, f"scale_up{number or ''}", card, "switch", port=number
        )
    pcie_link(
        board, "switch_management", "host", "switch", device=SWITCH_DEVICE
    )


def _the_host(
    platform: Platform,
    *,
    card_programs: CardPrograms,
    split: Split,
    held_down: int | None,
    scenario: Scenario | None,
    cache: bool,
) -> Soc:
    group = platform.group("host")
    script = (
        functools.partial(
            _answer,
            card_programs,
            split=split,
            held_down=held_down,
            cache=cache,
        )
        if scenario is None
        else functools.partial(
            _play, scenario, card_programs, split=split, cache=cache
        )
    )
    host = add_scripted_host(
        platform,
        script,
        group=group,
        root_ports=True,
        devices=CARDS + 1,
    )
    return Soc(
        consoles={"host": add_console(host, group)},
        ports=root_complex_ports(host.root_complex),
    )


def _answer(
    card_programs: CardPrograms,
    *,
    split: Split,
    held_down: int | None,
    cache: bool,
) -> Steps[None]:
    """The host's script: the fabric brought up, and the prompt answered."""
    cards = yield from bring_up_the_cards(images=card_programs.images())
    switch = yield from bring_up_the_switch()
    fabric = FabricManager(switch, cards, interrupt=wait_for_an_interrupt)
    split_up = programs(split, transformer.Transformer(), IDS, cache=cache)
    try:
        yield from cards[0].load(split_up[0].image())
    except FabricNotReady as refusal:
        yield from say(f"refused {refusal}")
    if held_down is not None:
        yield from hold_port_down(switch, held_down)
    try:
        yield from fabric.bring_up(IDS)
    except TimeoutError as refusal:
        yield from say(f"refused {refusal}")
        yield from say("done")
        return
    answer = yield from transformer.answer(
        cards, split_up, transformer.encode(PROMPT), TOKENS, cache=cache
    )
    yield from say(f"tokens {transformer.decode(answer)}")
    for number, sent in enumerate((yield from fabric.traffic())):
        yield from say(
            f"sent {card_name(number)}: {sent.writes} writes, {sent.atomics} "
            f"atomics, {sent.reads} reads, {sent.bytes} bytes"
        )
    yield from say("done")


def _play(
    scenario: Scenario,
    card_programs: CardPrograms,
    *,
    split: Split,
    cache: bool,
) -> Steps[None]:
    """The host's script in a scenario: the cards and switch opened."""
    cards = yield from bring_up_the_cards(images=card_programs.images())
    switch = yield from bring_up_the_switch()
    fabric = FabricManager(switch, cards, interrupt=wait_for_an_interrupt)
    faults = Faults([card_registers(n) for n in range(CARDS)], switch)
    yield from play(
        scenario,
        cards,
        fabric,
        faults,
        ids=IDS,
        split=split,
        say=say,
        cache=cache,
    )


def _the_switch(platform: Platform) -> Soc:
    fabric = add_scale_up_switch_behind_an_endpoint(
        platform, ports=CARDS, group=platform.group("switch")
    )
    return Soc(
        ports={
            **endpoint_ports(fabric.endpoint),
            **switch_ports(fabric.switch),
        }
    )
