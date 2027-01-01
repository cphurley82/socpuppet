"""🧵 vLLM serving a prompt from the simulated cards, through socpuppet's plugin.

    the operator: the fabric up ══ vfio-user ══ the simulation's process:
    vLLM's workers, one a rank   ══ vfio-user ══  four cards, 🎭 the switch

The blade's four cards and its switch are served from a process of their
own (`serve_in_a_process`). The operator, this process, brings the fabric
up first, as a blade's fabric manager does before anything runs on it,
and keeps the switch to read its counters (`socpuppet_vllm.vfio_user`).
Then vLLM serves a model split four ways, in a process of its own,
through the plugin: each of its workers is a rank, a vfio-user client of
its own card, and the model is vLLM's own, its weights sharded by vLLM,
its all-reduces carried out by the cards. It must answer with plain
vLLM's tokens on the CPU: stories42M's (`vllm_serving.REFERENCE`), on 🎭
the stand-in for the cards' firmware and on their Zephyr firmware, with
its tokens, its times on the wall and what crossed the scale-up link in
the test report; and a seeded tiny Llama's, on the stand-in. On cards with
several engines each rank's program has one of its own. They need vLLM and
a build with libvfio-user.

Then a card is reset, or its link goes down, between two requests or in
the middle of one, with the operator tending the fabric: every request
must be answered with the same tokens. And with the operator away, the
request a fault comes to must fail alone, and the next be answered once
the operator is back. 💡 That is also how a fault is shown to matter:
with nobody to mend it, its request does not come through.
"""

import contextlib
import re
import tempfile
from types import SimpleNamespace

import pytest

from socpuppet import _core

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

import torch
import transformers
from socpuppet_vllm import cards
from socpuppet_vllm.conversation import Conversation
from socpuppet_vllm.vfio_user import the_fabric_up

from card_with_a_cpu import boots_from_its_host, images_for
from cast import ROM_FOR_A_32_BIT_CPU
from socpuppet import stories
from socpuppet.accelerator_boot import images_in
from socpuppet.blade_scenarios import UNLUCKY
from socpuppet.boards.blade import CARDS, IDS
from socpuppet.boards.guest_accelerator import serve_in_a_process
from vllm_serving import (
    AT_ONCE,
    IN_SEVERAL_RUNS,
    PATIENCE,
    PROMPT,
    REFERENCE,
    STEPS,
    STORIES42M,
    TOKENS,
    generate,
    generate_at_once,
    generate_on_the_cpu,
    its_environment,
    runs_of_one_request,
    runs_sent_again,
    runs_the_cards_said,
    sent_to_each_peer,
)

pytestmark = [
    pytest.mark.skipif(
        not _core.has_vfio_user,
        reason="🐧 this build has no libvfio-user: uv run python "
        "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
    ),
    pytest.mark.long,
]

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
MiB = 1024 * 1024
#: Each card's memory, and each worker's memory its card's DMA reaches:
#: room for its quarter of stories42M, 40 MB, whole, as a load copies it.
CARD_MEMORY = 256 * MiB
SHARED = 96 * MiB
#: The same for a worker whose card has stories42M whole, 170 MB.
ROOM_FOR_THE_WHOLE = 224 * MiB
#: The seconds a worker gives a step where nobody is to mend a fault: little,
#: since the test waits it out, and room for the next request's mending.
A_SHORT_PATIENCE = 20.0


@contextlib.contextmanager
def the_blade(
    firmware,
    cards_run="the stand-in",
    *,
    booted_with=None,
    engines=1,
):
    """🧵 The blade's cards served, the fabric up, and how vLLM finds them.

    `told` is what vLLM's environment needs to be told, `fabric` the
    operator's, and `served` the simulation's process. Zephyr's cards boot
    from their ROMs, as a card that is reset needs. Or `booted_with` is
    a directory of images: the cards have no flash, and the operator and
    vLLM's workers boot them with those. Each card has so many tensor
    `engines`.
    """
    zephyr = cards_run == "Zephyr"
    programs = {
        "card_image": firmware(IMAGE) if zephyr else None,
        "card_rom": firmware(ROM_FOR_A_32_BIT_CPU) if zephyr else None,
    }
    told, images = {}, None
    if booted_with is not None:
        programs = boots_from_its_host(firmware, cards_run)
        told = {cards.IMAGES: str(booted_with)}
        images = images_in(booted_with)
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            cards=CARDS,
            scale_up=True,
            memory_size=CARD_MEMORY,
            engines=engines,
            **programs,
        ) as served,
        the_fabric_up(served.sockets, IDS, images=images) as fabric,
    ):
        yield SimpleNamespace(
            told={
                cards.WHERE: f"vfio-user:{directory}",
                cards.SHARED_MEMORY: str(SHARED),
                **told,
            },
            fabric=fabric,
            served=served,
        )


def crossed(sent):
    """What each card sent across the link, in words."""
    return ", ".join(
        f"card{rank} {each.writes} writes of {each.bytes} bytes"
        for rank, each in enumerate(sent)
    )


EACH_STEP = pytest.mark.parametrize("step", STEPS)
FIRMWARES = pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])


@EACH_STEP
@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
def test_vllm_serves_the_prompt_from_four_cards_with_its_cpu_tokens(
    firmware, cards_run, step, record_property
):
    model = stories.fetch_stories42m(STORIES42M)

    with the_blade(firmware, cards_run) as blade:
        answered = generate(
            model,
            tensor_parallel=CARDS,
            environment={**blade.told, **STEPS[step].told},
        )
        sent = blade.fabric.traffic()

    record_property(
        "report",
        report(f"{cards_run}, a step {step}", answered, crossed(sent)),
    )
    assert answered["tokens"] == REFERENCE
    runs = runs_of_one_request(answered, step)
    assert runs_the_cards_said([answered]) == sorted(runs, reverse=True)
    # 💡 Every card sends each of the other three every part of its own.
    each_peer = sent_to_each_peer(model, runs, columns=CARDS)
    assert {(each.writes, each.bytes) for each in sent} == {
        (
            each_peer.parts * (CARDS - 1),
            each_peer.bytes_to_one_of_its_row * (CARDS - 1),
        )
    }


@pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
def test_vllm_serves_five_prompts_asked_at_once_from_four_cards_in_fewer_runs_than_one_after_another(
    firmware, cards_run, record_property
):
    model = stories.fetch_stories42m(STORIES42M)

    with the_blade(firmware, cards_run) as blade:
        answered = generate_at_once(
            model,
            list(AT_ONCE),
            tensor_parallel=CARDS,
            environment=blade.told,
        )
        sent = blade.fabric.traffic()

    runs = runs_the_cards_said(answered)
    record_property(
        "report",
        f"🧦 vLLM on four cards, {cards_run}, {len(AT_ONCE)} prompts at "
        f"once: answered in {answered[0]['answered']:.1f} s, in "
        f"{len(runs)} runs, {answered[0]['runs']} as positions, answers "
        f"and how many; across the link {crossed(sent)}",
    )
    assert [each["tokens"] for each in answered] == list(AT_ONCE.values())
    # 💡 One after another, each request is a run for its prompt and one
    # for each token after it but the last: 40 runs. Together, a step is
    # of a token of each of the four being served, and the fifth waits
    # for the first to end: the first's eight steps and the fifth's
    # eight after them, a run each. A step of more slots than a run's
    # eight is a run more, and of these prompts, of 6, 5, 4 and 8 tokens
    # before the fifth's, that comes to two more at most, whichever of
    # them vLLM's scheduler had heard of by its first step. Two requests
    # at a time would be 24 steps.
    assert len(runs) <= 2 * TOKENS + 2
    # And nothing crossed the link but what those runs send.
    each_peer = sent_to_each_peer(model, runs, columns=CARDS)
    assert {(each.writes, each.bytes) for each in sent} == {
        (
            each_peer.parts * (CARDS - 1),
            each_peer.bytes_to_one_of_its_row * (CARDS - 1),
        )
    }


@FIRMWARES
def test_vllm_on_cards_of_two_engines_has_one_of_each_and_again_after_a_reset(
    firmware, cards_run
):
    with (
        the_blade(firmware, cards_run, engines=2) as blade,
        blade.fabric.tended() as said,
        vllm_on(blade) as vllm,
    ):
        vllm.ask(PROMPT)
        first = vllm.answer()
        reset_the_card(blade)
        vllm.ask(PROMPT)
        second = vllm.answer()

    assert [first["tokens"], second["tokens"]] == [REFERENCE, REFERENCE]
    assert_it_was_mended(said)
    for answered in (first, second):
        engines = [each["engines"] for each in answered["programs"]]
        assert [len(each) for each in engines] == [1] * CARDS


@FIRMWARES
def test_vllm_of_one_rank_exports_nothing_and_answers_as_on_the_cpu(
    tmp_path, firmware, cards_run
):
    model = seeded_tiny_llama(tmp_path / "tiny")
    prompt = [1, 2, 3, 4, 5]
    on_the_cpu = generate_on_the_cpu(model, prompt_tokens=prompt)

    with the_blade(firmware, cards_run) as blade:
        answered = generate(model, environment=blade.told, prompt_tokens=prompt)

    assert answered["tokens"] == on_the_cpu["tokens"]
    # 💡 vLLM put no collective in its graph, so it wants no room for one.
    (program,) = answered["programs"]
    assert (program["exports"], program["capacity"]) == (False, 0)


@FIRMWARES
def test_vllm_of_one_rank_whose_card_is_reset_is_mended_though_three_have_no_worker(
    blade, cards_run
):
    with (
        blade.fabric.tended() as said,
        vllm_on(
            blade,
            ranks=1,
            told={cards.SHARED_MEMORY: str(ROOM_FOR_THE_WHOLE)},
        ) as vllm,
    ):
        vllm.ask(PROMPT)
        first = vllm.answer()
        blade.served.tell("reset 0")
        vllm.ask(PROMPT)
        second = vllm.answer()

    assert [first["tokens"], second["tokens"]] == [REFERENCE, REFERENCE]
    assert_it_was_mended(said, card=0)


def reset_the_card(blade):
    """Card `UNLUCKY` is reset, and its worker is not told."""
    blade.served.tell(f"reset {UNLUCKY}")


def take_the_link_down(blade):
    """Card `UNLUCKY`'s link goes down, and the operator is not told."""
    blade.fabric.take_a_link_down(UNLUCKY)


FAULTS = pytest.mark.parametrize("fault", [reset_the_card, take_the_link_down])


@pytest.fixture
def blade(firmware, cards_run):
    """The cards served and the fabric up, for something to go wrong with."""
    with the_blade(firmware, cards_run) as blade:
        yield blade


@FIRMWARES
@FAULTS
def test_a_fault_between_two_requests_is_mended_and_both_have_the_cpus_tokens(
    blade, cards_run, fault, record_property
):
    with (
        blade.fabric.tended() as said,
        vllm_on(blade) as vllm,
    ):
        vllm.ask(PROMPT)
        first = vllm.answer()
        sent_before = writes_of(blade.fabric)
        fault(blade)
        vllm.ask(PROMPT)
        second = vllm.answer()

    record_property("report", mending_report(cards_run, fault, said))
    assert [first["tokens"], second["tokens"]] == [REFERENCE, REFERENCE]
    assert_it_was_mended(said)
    assert_every_card_sent_more_than(sent_before, blade.fabric)


@FIRMWARES
@FAULTS
def test_a_fault_in_the_middle_of_a_request_is_mended_and_the_runs_done_again_are_counted(
    blade, cards_run, fault, record_property
):
    with (
        blade.fabric.tended() as said,
        vllm_on(blade, told=STEPS[IN_SEVERAL_RUNS].told) as vllm,
    ):
        before, answered, sent = asked_with_a_fault_in_the_middle(
            vllm, blade, fault
        )
        sent_before = writes_of(blade.fabric)
        vllm.ask(PROMPT)
        after = vllm.answer()

    record_property(
        "report",
        mending_report(cards_run, fault, said)
        + f"\n   each rank ran again: {answered['ran_again']} runs",
    )
    assert [each["tokens"] for each in (before, answered, after)] == (
        [REFERENCE] * 3
    )
    assert_it_was_mended(said)
    assert_every_card_sent_more_than(sent_before, blade.fabric)
    # 💡 The cards had the keys and values of the request's first tokens.
    # A fault that cuts a run short has every program loaded again, which
    # loses them, so every rank runs those tokens again, from position 0:
    # as many runs as crossed the link a second time. ⚠️ One more may have
    # crossed: two runs cut short can have sent a whole run's between them.
    assert before["ran_again"] == [0] * CARDS
    (each_rank,) = set(answered["ran_again"])
    if fault is reset_the_card:
        assert each_rank >= 1
    # 💡 A link is mended before the next run, or not, as the machine has it:
    # the workers are processes of their own, which nothing here can hold in
    # the middle of a step. If it is, no run was cut short and none is done
    # again. test_vllm_rank.py has a link go down in a run for certain.
    sent_again = runs_sent_again(*sent, before, IN_SEVERAL_RUNS)
    assert 0 <= sent_again - each_rank <= 1


@FIRMWARES
def test_a_card_with_no_flash_reset_in_the_middle_of_a_request_is_booted_and_it_has_the_cpus_tokens(
    firmware, cards_run, tmp_path, record_property
):
    images_for(firmware, cards_run).write_to(tmp_path)
    with (
        the_blade(firmware, cards_run, booted_with=tmp_path) as blade,
        blade.fabric.tended() as said,
        vllm_on(blade, told=STEPS[IN_SEVERAL_RUNS].told) as vllm,
    ):
        before, answered, _ = asked_with_a_fault_in_the_middle(
            vllm, blade, reset_the_card
        )

    record_property(
        "report",
        "cards booted from their host, "
        + mending_report(cards_run, reset_the_card, said),
    )
    assert [before["tokens"], answered["tokens"]] == [REFERENCE] * 2
    assert_it_was_mended(said)
    # The card forgot its program, so every rank ran the first tokens again.
    (each_rank,) = set(answered["ran_again"])
    assert each_rank >= 1


@FAULTS
def test_a_fault_in_the_middle_of_a_request_of_whole_contexts_runs_none_again(
    firmware, fault
):
    with (
        the_blade(firmware) as blade,
        blade.fabric.tended() as said,
        vllm_on(blade, told={cards.WHOLE_CONTEXT: "1"}) as vllm,
    ):
        _, answered, _ = asked_with_a_fault_in_the_middle(vllm, blade, fault)

    assert answered["tokens"] == REFERENCE
    assert_it_was_mended(said)
    # A step that keeps nothing on the cards has nothing to run again.
    assert answered["ran_again"] == [0] * CARDS


def asked_with_a_fault_in_the_middle(
    vllm, blade, fault, *, prompts=(PROMPT,), eighths=1
):
    """vLLM's answers to `PROMPT`, asked twice: with nothing wrong, and with
    `fault` once an eighth as much has crossed the link as the first sent.
    And how many writes the cards sent for each of the two.

    💡 With the prompt in several runs, an eighth of the way is in its
    second, and they come one straight after another, so the fault most
    often cuts a run short. Between two steps a link can go down and be
    mended before the next run, which loses nothing. Of whole contexts, a run a
    token, an eighth of the way is the end of the first run.

    With `prompts`, those are asked, at once, and the answers are then a
    list each, in their order; and the fault comes so many `eighths` of
    the way.
    """
    sent_before = blade.fabric.written()
    vllm.ask(*prompts)
    first = [vllm.answer() for _ in prompts]
    a_request = blade.fabric.written() - sent_before
    vllm.ask(*prompts)
    blade.fabric.wait_for_traffic(
        timeout=PATIENCE, writes=a_request * eighths // 8
    )
    fault(blade)
    second = [vllm.answer() for _ in prompts]
    with_the_fault = blade.fabric.written() - sent_before - a_request
    if prompts == (PROMPT,):
        return first[0], second[0], (a_request, with_the_fault)
    return first, second, (a_request, with_the_fault)


def test_a_card_reset_late_in_a_request_has_the_runs_of_both_entries_done_again(
    firmware,
):
    with (
        the_blade(firmware) as blade,
        blade.fabric.tended() as said,
        vllm_on(blade) as vllm,
    ):
        _, answered, _ = asked_with_a_fault_in_the_middle(
            vllm, blade, reset_the_card, eighths=6
        )

    assert answered["tokens"] == REFERENCE
    assert_it_was_mended(said)
    # 💡 Three quarters of the way the cards hold the prompt's run, of the
    # entry for 8 tokens, and five of the entry for 1. A card that is
    # reset forgets its program, between two runs as in the middle of one,
    # so every rank does them again: more than one, so of both entries.
    (each_rank,) = set(answered["ran_again"])
    assert each_rank >= 2


#: Four prompts to ask at once, and plain vLLM's answer to each alone.
FOUR = dict(list(AT_ONCE.items())[:4])


def test_a_card_reset_among_four_requests_runs_is_mended_and_each_has_its_cpu_tokens(
    firmware,
):
    with (
        the_blade(firmware) as blade,
        blade.fabric.tended() as said,
        vllm_on(blade) as vllm,
    ):
        before, answered, _ = asked_with_a_fault_in_the_middle(
            vllm, blade, reset_the_card, prompts=tuple(FOUR), eighths=4
        )

    assert [each["tokens"] for each in before] == list(FOUR.values())
    assert [each["tokens"] for each in answered] == list(FOUR.values())
    assert_it_was_mended(said)
    # Half way, the cards hold the four prompts' runs and some of a token
    # of each.
    (each_rank,) = set(answered[0]["ran_again"])
    assert each_rank >= 2


#: A cache of so many blocks, block 0 among them: four that requests can
#: have, where four requests of a prompt and eight tokens want two each.
TOO_FEW_BLOCKS = 5


def test_vllm_starts_requests_over_for_want_of_blocks_and_each_has_the_tokens_of_being_asked_alone(
    firmware, record_property
):
    with the_blade(firmware) as blade:
        answered = generate_at_once(
            stories.fetch_stories42m(STORIES42M),
            list(FOUR),
            tensor_parallel=CARDS,
            environment=blade.told,
            cache_blocks=TOO_FEW_BLOCKS,
        )

    record_property(
        "report",
        f"🧦 vLLM on four cards with a cache of {TOO_FEW_BLOCKS} blocks: "
        f"four prompts at once, {answered[0]['started_over']} requests "
        f"started over, runs {answered[0]['runs']}",
    )
    # 🎓 vLLM's scheduler stops the request it started last when another
    # has no block for its next token, gives its blocks away, and hands
    # it out again later as a new one, from its first token (preemption).
    assert answered[0]["started_over"] >= 1
    assert [each["tokens"] for each in answered] == list(FOUR.values())


def test_a_card_reset_after_vllm_started_a_request_over_is_mended_and_each_has_its_cpu_tokens(
    firmware,
):
    with (
        the_blade(firmware) as blade,
        blade.fabric.tended() as said,
        vllm_on(blade, cache_blocks=TOO_FEW_BLOCKS) as vllm,
    ):
        before, answered, _ = asked_with_a_fault_in_the_middle(
            vllm, blade, reset_the_card, prompts=tuple(FOUR), eighths=7
        )

    assert [each["tokens"] for each in before] == list(FOUR.values())
    assert [each["tokens"] for each in answered] == list(FOUR.values())
    assert_it_was_mended(said)
    assert before[0]["started_over"] >= 1
    assert answered[0]["started_over"] >= 1
    # 💡 Seven eighths of the way, what is left to run is the end of a
    # request that was started over, so the cards hold the runs of both
    # its starts, and those of the requests whose blocks it has now.
    # ⚠️ When vLLM stops a request is its scheduler's business, and the
    # test cannot see the moment: a card that forgets after a request was
    # started over is held exactly in test_vllm_step.py.
    (each_rank,) = set(answered[0]["ran_again"])
    assert each_rank >= 2


def test_a_fault_nobody_mends_fails_every_request_of_its_step_and_the_next_are_answered(
    firmware,
):
    two = dict(list(AT_ONCE.items())[:2])
    with (
        the_blade(firmware) as blade,
        vllm_on(blade, patience=A_SHORT_PATIENCE) as vllm,
    ):
        vllm.ask(*two)
        blade.fabric.wait_for_traffic(timeout=PATIENCE)
        reset_the_card(blade)
        failed = [vllm.answer() for _ in two]
        with blade.fabric.tended():
            vllm.ask(*two)
            after = [vllm.answer() for _ in two]

    assert [each["ended"] for each in failed] == ["error", "error"]
    assert [each["tokens"] for each in after] == list(two.values())


@FAULTS
def test_a_fault_nobody_mends_fails_its_request_alone_and_the_next_is_answered(
    firmware, fault, record_property
):
    with (
        the_blade(firmware) as blade,
        vllm_on(blade, patience=A_SHORT_PATIENCE) as vllm,
    ):
        vllm.ask(PROMPT)
        blade.fabric.wait_for_traffic(timeout=PATIENCE)
        fault(blade)
        failed = vllm.answer()
        sent_before = writes_of(blade.fabric)
        with blade.fabric.tended() as said:
            vllm.ask(PROMPT)
            after = vllm.answer()
        assert_every_card_sent_more_than(sent_before, blade.fabric)

    record_property("report", mending_report("the stand-in", fault, said))
    assert failed["ended"] == "error"
    assert after["tokens"] == REFERENCE


def vllm_on(blade, *, ranks=CARDS, patience=None, told=None, cache_blocks=None):
    """vLLM, serving stories42M from the blade's cards, to be asked.

    The model is split among the first `ranks` of them.

    `patience` is how long a worker gives a step, in seconds: its own
    default if None. `told` is what else its workers are told, and
    `cache_blocks` how many blocks vLLM's key-value cache has, if not its
    own number.
    """
    told = {**blade.told, **(told or {})}
    if patience is not None:
        told[cards.PATIENCE] = str(patience)
    return Conversation(
        [
            str(stories.fetch_stories42m(STORIES42M)),
            *("--tensor-parallel", str(ranks), "--tokens", str(TOKENS)),
            *(
                ["--cache-blocks", str(cache_blocks)]
                if cache_blocks is not None
                else []
            ),
        ],
        its_environment(told),
        patience=PATIENCE,
    )


def writes_of(fabric):
    """How many writes each card has made across the link, by rank."""
    return [each.writes for each in fabric.traffic()]


def assert_every_card_sent_more_than(before, fabric):
    now = writes_of(fabric)
    assert all(
        later > earlier for earlier, later in zip(before, now, strict=True)
    ), f"The cards had sent {before}, and have sent {now}."


def assert_it_was_mended(said, *, card=UNLUCKY):
    """The operator saw the link of `card` go down, and mended it.

    💡 That is what it always sees, of a reset too. Whether it hears of the
    fault from a worker before that depends on the moment.
    """
    assert any(
        line.startswith(f"saw card {card}'s link go down") for line in said
    ), said
    assert any(
        re.fullmatch(r"did mark generation \d+ ready", line) for line in said
    ), said


def mending_report(cards_run, fault, said):
    """What the operator saw and did, for the test report."""
    return "\n".join(
        [
            f"🧦 vLLM on four cards, {cards_run}, "
            f"{fault.__name__.replace('_', ' ')}:",
            *(f"   {line}" for line in said),
        ]
    )


def report(cards_run, answered, traffic):
    """The run in words: its tokens, its times and what crossed the link."""
    return (
        f"🧦 vLLM on four cards, {cards_run}: {PROMPT!r} → "
        f"{answered['tokens']} {answered['text']!r}, the engine started in "
        f"{answered['started']:.1f} s (the cards' programs compiled and "
        f"loaded) and answered in {answered['answered']:.1f} s; across the "
        f"link {traffic}"
    )


def seeded_tiny_llama(into):
    """A Llama of seeded random weights, with no tokenizer.

    Its 8 query heads and 4 key-value heads split four ways, so that two
    of a card's queries share its key-value head (grouped-query
    attention), and its output layer is its own, not the embedding's:
    two things stories42M has not.
    """
    torch.manual_seed(0)
    config = transformers.LlamaConfig(
        vocab_size=256,
        hidden_size=256,
        intermediate_size=512,
        num_hidden_layers=2,
        num_attention_heads=8,
        num_key_value_heads=4,
        max_position_embeddings=64,
        tie_word_embeddings=False,
        # Weights far from 0, so that no two tokens come close to a tie.
        initializer_range=0.2,
        dtype=torch.float32,
    )
    transformers.LlamaForCausalLM(config).save_pretrained(into)
    return into


@EACH_STEP
def test_vllm_serves_a_seeded_tiny_llama_from_four_cards_as_on_the_cpu(
    tmp_path, firmware, step
):
    model = seeded_tiny_llama(tmp_path / "tiny")
    prompt = [1, 2, 3, 4, 5]
    on_the_cpu = generate_on_the_cpu(model, prompt_tokens=prompt)

    with the_blade(firmware) as blade:
        on_the_cards = generate(
            model,
            tensor_parallel=CARDS,
            environment={**blade.told, **STEPS[step].told},
            prompt_tokens=prompt,
        )

    assert on_the_cards["tokens"] == on_the_cpu["tokens"]
