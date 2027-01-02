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
  that uses the link before the fabric is up, and is refused. With two
  users of cards of one engine, the second is refused a program that other
  cards reach; and with several engines a third user is refused one if
  none is idle.
- `fault ...`: in a `scenario`, what goes wrong, which the host's own
  script does to the blade as a person at its console would.
- `saw ...` and `did ...`: what the host's software saw of it, and what
  it did to mend it; or what it did to make room for a third user.
- `in use ...`: with two users, which data channels of each card its host
  has enabled, as the card's registers say.
- `engines idle: ...`: on cards of several engines, how many of each card's
  are idle once every workload has its own.
- `meanwhile ...`: with two users and several engines, what the fabric
  manager reads while the first user's run waits.
- `tokens ...`: the letters the cards answered the prompt with.
- `beside ...`: with two users, the letters a card answered the second
  with meanwhile, a line for each card it is on; and in a scenario, what
  it answers with before the mend and after.
- `then ...`: with several engines and a third user, the letters that one
  is answered with, once it has an engine, and the second after it.
- `engines idle again: ...`: with several engines and two users or more, how
  many of each card's are idle once the users have gone.
- `sent card...`: what each card sent across the scale-up link, as the
  switch counted it: writes, atomics, reads and bytes.
- `done`, once it has finished, whatever came of it.

Given a `script` (`HostScript`) it does that in place of all this, and says
`sent ...` and `done` after whatever the script says.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence

from socpuppet import transformer
from socpuppet.accelerator_host import Card
from socpuppet.accelerator_program import Program
from socpuppet.blade_scenarios import (
    SCENARIOS,
    SHARED_SCENARIOS,
    Faults,
    Scenario,
    play,
)
from socpuppet.boards.accelerator import (
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    wait_for_an_interrupt,
)
from socpuppet.boards.accelerator_card import CardPrograms, card_name
from socpuppet.boards.drive import endpoint_ports, pcie_link, root_complex_ports
from socpuppet.boards.scale_up import (
    PlacedCards,
    add_card_soc,
    add_scale_up_switch_behind_an_endpoint,
    switch_link,
    switch_ports,
)
from socpuppet.boards.scripted_host import add_console, add_scripted_host, say
from socpuppet.collectives import (
    activate_together,
    deactivate_together,
    load_together,
)
from socpuppet.components import Script
from socpuppet.errors import AcceleratorError, FabricNotReady, NoEngine
from socpuppet.fabric_manager import (
    FabricManager,
    FabricRegisters,
    hold_port_down,
)
from socpuppet.ops import Steps, read32
from socpuppet.placement import Board, Soc
from socpuppet.platform import Platform
from socpuppet.regs import accelerator_rings
from socpuppet.transformer import PROMPT, SPLITS, TOKENS, Split, programs
from socpuppet.workloads import Group, Instances, answer_around

#: How many cards the blade has.
CARDS = 4
#: The accelerator IDs the host's fabric manager gives the cards, by rank.
IDS = (0x0A, 0x2B, 0x3C, 0x4D)
#: The device the switch's management function is on the host's bus:
#: the one after the cards'.
SWITCH_DEVICE = CARDS
#: The card a second user has a channel of, on a blade whose cards have them.
SHARED = 2

#: What the host does, in place of what the blade has it do: steps, given the
#: cards by rank, opened, the switch's fabric manager, which has not brought
#: the fabric up yet, and the accelerator IDs for it to give the cards.
type HostScript = Callable[
    [Sequence[Card], FabricManager, Sequence[int]], Steps[None]
]


def blade(
    board: Board,
    *,
    split: Split | None = None,
    card_image: str | None = None,
    card_rom: str | None = None,
    boots_from_host: bool = False,
    held_down: int | None = None,
    scenario: Scenario | None = None,
    cache: bool = False,
    channels: int = 0,
    errors: bool = False,
    telemetry: bool = False,
    engines: int = 1,
    instances: int = 1,
    script: HostScript | None = None,
) -> PlacedCards:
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

    With `channels`, each card has so many data channels, one for each of
    several users of it. With two or more the host has two users beside its
    fabric manager, which keeps the cards: one answers the prompt on a channel
    of every card, and the other answers it too, on a channel of card `SHARED`
    alone.

    Each card has `engines` tensor engines. With two or more each user
    has its programs activated (`sp.Card.activate`), so an engine of each card
    they are on is its own (docs/models/card-engines.md): of two users, the
    second is answered while a run of the first's waits.
    The second has `instances` of its model, each on a card of its own, from
    card `SHARED` on. With three channels or more a third user wants an engine
    of card `SHARED` afterwards: if there is none, the second leaves that card,
    and goes on with the instances it has elsewhere, if any.

    That is with no `scenario`. In one the host is one user, and activates
    nothing, but in one of `SHARED_SCENARIOS`, with two channels and two
    engines or more: then the second user is there too, with its `instances`.
    There is no third.

    With `errors`, each card reports its errors to its host
    (docs/models/card-errors.md): `card.errors()` has them, and a workload that
    crashes leaves a dump in `card.crash_dumps`. With `telemetry` besides, it
    has sensors, and `card.telemetry()` says how hot it is
    (docs/models/card-telemetry.md). 🧵 What is returned has the cards
    themselves, by number, for Python to do to them what their host cannot:
    `placed[1].sensors` has one hot, and `placed[1].memory_errors` gives its
    memory some errors.

    With a `script` the host does that, once it has opened the cards, in place
    of answering a prompt: so it takes no `split`, `held_down`, `scenario`,
    `cache` or `instances`. 💡 As with
    a grid's, a board of your own, which calls this one with it, is how to run
    one (`socpuppet.boards.grid.grid`).
    """
    if script is not None and (
        split is not None
        or scenario is not None
        or held_down is not None
        or cache
        or instances != 1
    ):
        raise ValueError(
            "The blade was given a script for its host, and something for "
            "what the host does without one. Leave out script=, or else "
            "split=, scenario=, held_down=, cache= and instances=."
        )
    if script is None and split is None:
        raise ValueError(
            "The blade was not told what its host is to do. Give it split=, "
            f"{' or '.join(repr(each) for each in SPLITS)}, to have a prompt "
            "answered, or a script= of your own."
        )
    if script is None and split not in SPLITS:
        raise ValueError(
            f"The blade was asked to split its model {split!r}, and splits "
            f"it {' or '.join(repr(each) for each in SPLITS)}."
        )
    if scenario is not None and scenario not in SCENARIOS:
        raise ValueError(
            f"The blade was asked for the scenario {scenario!r}, and has "
            f"{', '.join(repr(each) for each in SCENARIOS)}."
        )
    if not 1 <= instances <= CARDS:
        raise ValueError(
            f"The blade was asked for {instances} instances of its second "
            f"user's model, and has a card for 1 to {CARDS}."
        )
    if instances > 1 and scenario not in (None, *SHARED_SCENARIOS):
        raise ValueError(
            f"The blade was asked for {instances} instances of its second "
            f"user's model in the scenario {scenario!r}, which has one user. "
            "A second can be there in "
            f"{', '.join(repr(each) for each in SHARED_SCENARIOS)}."
        )
    if instances > 1 and (channels < 2 or engines < 2):
        raise ValueError(
            f"The blade was asked for {instances} instances of its second "
            "user's model, each on an engine of its own: that takes a second "
            "user and a second engine, so channels=2, engines=2 or more."
        )
    card_programs = CardPrograms(
        card_image, card_rom, from_host=boots_from_host
    )
    placed = PlacedCards()
    board.soc(
        "host",
        functools.partial(
            _the_host,
            card_programs=card_programs,
            split=split,
            held_down=held_down,
            scenario=scenario,
            cache=cache,
            two_users=channels >= 2,
            three_users=channels >= 3,
            activates=engines >= 2,
            instances=instances,
            script=script,
        ),
    )
    board.soc("switch", _the_switch)
    for number in range(CARDS):
        board.soc(
            card_name(number),
            functools.partial(
                add_card_soc,
                number=number,
                programs=card_programs,
                placed=placed,
                channels=channels,
                errors=errors,
                telemetry=telemetry,
                engines=engines,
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
    return placed


def _the_host(
    platform: Platform,
    *,
    card_programs: CardPrograms,
    split: Split | None,
    held_down: int | None,
    scenario: Scenario | None,
    cache: bool,
    two_users: bool,
    three_users: bool,
    activates: bool,
    instances: int,
    script: HostScript | None,
) -> Soc:
    group = platform.group("host")
    does: Script
    if script is not None:
        does = functools.partial(_open_and_run, card_programs, script)
    else:
        # `blade` has refused any other.
        assert split is not None
        does = (
            functools.partial(
                _answer,
                card_programs,
                split=split,
                held_down=held_down,
                cache=cache,
                two_users=two_users,
                three_users=three_users,
                activates=activates,
                instances=instances,
            )
            if scenario is None
            else functools.partial(
                _play,
                scenario,
                card_programs,
                split=split,
                cache=cache,
                beside=(
                    _cards_from_the_shared_one(instances)
                    if two_users and activates and scenario in SHARED_SCENARIOS
                    else ()
                ),
            )
        )
    host = add_scripted_host(
        platform,
        does,
        group=group,
        root_ports=True,
        devices=CARDS + 1,
    )
    return Soc(
        consoles={"host": add_console(host, group)},
        ports=root_complex_ports(host.root_complex),
    )


def _open(
    card_programs: CardPrograms,
) -> Steps[tuple[list[Card], FabricRegisters, FabricManager]]:
    """The cards and the switch opened, and a manager for the fabric."""
    cards = yield from bring_up_the_cards(images=card_programs.images())
    switch = yield from bring_up_the_switch()
    fabric = FabricManager(switch, cards, interrupt=wait_for_an_interrupt)
    return cards, switch, fabric


def _open_and_run(
    card_programs: CardPrograms, script: HostScript
) -> Steps[None]:
    """The host's script: one that was given to the blade."""
    cards, _switch, fabric = yield from _open(card_programs)
    yield from script(cards, fabric, IDS)
    yield from _say_what_was_sent(fabric)
    yield from say("done")


def _answer(
    card_programs: CardPrograms,
    *,
    split: Split,
    held_down: int | None,
    cache: bool,
    two_users: bool,
    three_users: bool,
    activates: bool,
    instances: int,
) -> Steps[None]:
    """The host's script: the fabric brought up, and the prompt answered."""
    cards, switch, fabric = yield from _open(card_programs)
    model = transformer.Transformer()
    split_up = programs(split, model, IDS, cache=cache)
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
    if two_users and activates:
        yield from _answer_users_with_engines_of_their_own(
            fabric,
            cards,
            split_up,
            model.one_card(),
            cache=cache,
            instances=instances,
            three_users=three_users,
        )
    elif two_users:
        yield from _answer_two_users_in_turns(
            cards, split_up, model.one_card(), cache=cache
        )
    elif activates:
        yield from _answer_on_engines_of_its_own(cards, split_up, cache=cache)
    else:
        answer = yield from transformer.answer(
            cards, split_up, transformer.encode(PROMPT), TOKENS, cache=cache
        )
        yield from say(f"tokens {transformer.decode(answer)}")
    yield from _say_what_was_sent(fabric)
    yield from say("done")


def _say_what_was_sent(fabric: FabricManager) -> Steps[None]:
    """What each card sent across the scale-up link, a line for each."""
    for number, sent in enumerate((yield from fabric.traffic())):
        yield from say(
            f"sent {card_name(number)}: {sent.writes} writes, {sent.atomics} "
            f"atomics, {sent.reads} reads, {sent.bytes} bytes"
        )


def _answer_on_engines_of_its_own(
    cards: Sequence[Card], split_up: Sequence[Program], *, cache: bool
) -> Steps[None]:
    """The cards answer the prompt, with an engine of each set aside for it."""
    handles = yield from load_together(
        cards, [program.image() for program in split_up]
    )
    activations = yield from activate_together(cards, handles)
    yield from say(f"engines idle: {(yield from _idle_engines(cards))}")
    answer = yield from transformer.answer_with(
        cards,
        activations,
        [program.output_length for program in split_up],
        transformer.encode(PROMPT),
        TOKENS,
        cache=cache,
    )
    yield from say(f"tokens {transformer.decode(answer)}")
    yield from deactivate_together(cards, activations)
    for card, handle in zip(cards, handles, strict=True):
        yield from card.unload(handle)


def _answer_two_users_in_turns(
    cards: Sequence[Card],
    split_up: Sequence[Program],
    whole: Program,
    *,
    cache: bool,
) -> Steps[None]:
    """Two users have the cards answer the prompt at once, a token at a time.

    The first, spam, has the model `split_up` across them, on a channel of
    each. The second, eggs, has the `whole` model on card `SHARED`, on
    another channel of it, and a run of eggs's is under way there as spam's
    next is started. Whoever opened `cards` has them still.

    eggs asks for a program of the split model first, and is refused: other
    cards would reach it, and spam's has the card's one export window.
    """
    spam = []
    for card in cards:
        spam.append((yield from card.open_channel()))
    eggs = yield from cards[SHARED].open_channel()
    yield from say(f"in use {(yield from _channels_in_use())}")
    handles = yield from load_together(
        spam, [program.image() for program in split_up]
    )
    try:
        yield from eggs.load(split_up[SHARED].image())
    except AcceleratorError as refusal:
        yield from say(f"refused card {SHARED}'s other user: {refusal}")
    whole_model = yield from eggs.load(whole.image())
    prompt = transformer.encode(PROMPT)
    spam_tokens, eggs_tokens = list(prompt), list(prompt)
    for answered in range(TOKENS):
        run = yield from eggs.execute(
            whole_model, transformer.context(eggs_tokens), whole.output_length
        )
        spam_tokens += yield from transformer.answer_with(
            spam,
            handles,
            [program.output_length for program in split_up],
            spam_tokens,
            1,
            cache=cache,
            cached=len(spam_tokens) - 1 if answered else 0,
        )
        output = yield from eggs.wait(run)
        eggs_tokens.append(transformer.next_token(output, after=eggs_tokens))
    yield from say(f"tokens {transformer.decode(spam_tokens[len(prompt) :])}")
    yield from say(
        f"beside card {SHARED}'s other user: "
        f"{transformer.decode(eggs_tokens[len(prompt) :])}"
    )
    for channel in (*spam, eggs):
        yield from channel.close()


def _answer_users_with_engines_of_their_own(
    fabric: FabricManager,
    cards: Sequence[Card],
    split_up: Sequence[Program],
    whole: Program,
    *,
    cache: bool,
    instances: int,
    three_users: bool,
) -> Steps[None]:
    """Two users have the cards answer the prompt, neither in the other's way.

    The first, spam, has the model `split_up` across them. The second, eggs,
    has so many `instances` of the `whole` model, each on a card of its own
    from card `SHARED` on. Each has its programs activated. With
    `three_users`, another comes to card `SHARED` afterwards.
    """
    spam = Group(cards, shares=True)
    activations = yield from spam.load(split_up)
    eggs = Instances(cards, whole)
    for number in _cards_from_the_shared_one(instances):
        yield from eggs.start(number)
    yield from say(f"in use {(yield from _channels_in_use())}")
    yield from say(f"engines idle: {(yield from _idle_engines(cards))}")
    answer = yield from answer_around(
        _answer_beside_a_waiting_run(fabric, cards, eggs),
        spam.users,
        activations,
        [program.output_length for program in split_up],
        transformer.encode(PROMPT),
        TOKENS,
        cache=cache,
    )
    yield from say(f"tokens {transformer.decode(answer)}")
    if three_users:
        yield from _answer_a_third_user(cards, eggs, whole)
    for number in eggs.on:
        yield from eggs.leave(number)
    yield from spam.leave()
    yield from say(f"engines idle again: {(yield from _idle_engines(cards))}")


def _answer_a_third_user(
    cards: Sequence[Card], eggs: Instances, whole: Program
) -> Steps[None]:
    """A third user, ham, wants an engine of card `SHARED` for a `whole` model.

    If each is an activation's, the card refuses, and eggs leaves that card.
    Then ham is answered, and eggs by each instance it has left.
    """
    ham = Instances(cards, whole)
    try:
        yield from ham.start(SHARED)
    except NoEngine as refusal:
        yield from say(f"refused card {SHARED}'s third user: {refusal}")
        had = len(eggs.on)
        yield from eggs.leave(SHARED)
        yield from say(
            f"did take card {SHARED}'s other user off it, which has "
            f"{len(eggs.on)} of its {had} instances left"
        )
        yield from ham.start(SHARED)
    yield from say(
        f"then card {SHARED}'s third user: {(yield from _letters(ham, SHARED))}"
    )
    for number in eggs.on:
        yield from say(
            f"then card {number}'s other user: "
            f"{(yield from _letters(eggs, number))}"
        )
    yield from ham.leave(SHARED)


def _cards_from_the_shared_one(count: int) -> list[int]:
    """The numbers of `count` cards: card `SHARED`, and those after it."""
    return [(SHARED + n) % CARDS for n in range(count)]


def _letters(instances: Instances, card: int) -> Steps[str]:
    """What the instance on `card` answers the prompt with."""
    tokens = yield from instances.answer(
        card, transformer.encode(PROMPT), TOKENS
    )
    return transformer.decode(tokens)


def _answer_beside_a_waiting_run(
    fabric: FabricManager, cards: Sequence[Card], eggs: Instances
) -> Steps[None]:
    """Have eggs answer the prompt while a run of spam's waits.

    At one engine, with nothing activated, eggs's run would wait behind it.
    Meanwhile the fabric manager has card `SHARED` say who it is, and reads
    how much the first card has sent.
    """
    beside = {}
    for number in eggs.on:
        beside[number] = yield from _letters(eggs, number)
    identity = yield from cards[SHARED].identify()
    sent = (yield from fabric.traffic())[0]
    yield from say(
        f"meanwhile the fabric manager finds {card_name(SHARED)} is number "
        f"{identity.serial_number}, and that {card_name(0)} has sent "
        f"{sent.bytes} bytes"
    )
    for number, answer in beside.items():
        yield from say(f"beside card {number}'s other user: {answer}")


def _idle_engines(cards: Sequence[Card]) -> Steps[str]:
    """How many of each card's engines are idle: "card: 1 of 2, ..."."""
    idle = []
    for number, card in enumerate(cards):
        identity = yield from card.identify()
        idle.append(
            f"{card_name(number)}: {identity.idle_engines} of "
            f"{identity.engines}"
        )
    return ", ".join(idle)


def _channels_in_use() -> Steps[str]:
    """Each card's enabled data channels, in words: "card channel 1, ..."."""
    cards = []
    for number in range(CARDS):
        enabled = yield from _enabled_channels(number)
        plural = "s" if len(enabled) != 1 else ""
        channels = " and ".join(map(str, enabled))
        cards.append(f"{card_name(number)} channel{plural} {channels}")
    return ", ".join(cards)


def _enabled_channels(card: int) -> Steps[list[int]]:
    """Which data channels of card number `card` the host has enabled."""
    registers = card_registers(card)
    status = yield read32(registers + accelerator_rings.STATUS)
    count = (
        status & accelerator_rings.STATUS_CHANNELS_MASK
    ) >> accelerator_rings.STATUS_CHANNELS_SHIFT
    enabled = []
    for number in range(1, count + 1):
        control = yield read32(
            registers
            + number * accelerator_rings.CHANNEL_STRIDE
            + accelerator_rings.CHANNEL_CONTROL
        )
        if control & accelerator_rings.CHANNEL_CONTROL_ENABLE:
            enabled.append(number)
    return enabled


def _play(
    scenario: Scenario,
    card_programs: CardPrograms,
    *,
    split: Split,
    cache: bool,
    beside: Sequence[int],
) -> Steps[None]:
    """The host's script in a scenario: the cards and switch opened."""
    cards, switch, fabric = yield from _open(card_programs)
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
        beside=beside,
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
