"""🧵 The runtime boots a card that has no flash, from its host.

The runtime hands the card's ROM a loader, serves the loader the card's
firmware, keeps what both of them say, and then enables the card as it
does any other (docs/models/accelerator-card.md, "A boot from the host").
Here the host is scripted, and 🎭 the stand-in for the card's firmware
plays its ROM and its loader first. What passes between the two sides is
the frontend's contract (test_accelerator_boot_contract.py).
"""

import numpy as np
import pytest

import socpuppet as sp
from accelerator_mlp import (
    OUTPUT_LENGTH,
    Mlp,
    a_small_mlp,
    an_input,
    from_floats,
)
from bad_images import bad_images, with_a_damaged_firmware
from cpu_with_a_watchdog import ACpuWithAWatchdog
from socpuppet.accelerator_boot import images_in, name_of
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.boards.accelerator import (
    FRONTEND_BASE,
    MEMORY_BASE,
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    card_registers,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host
from socpuppet.regs import accelerator_frontend
from socpuppet.regs import accelerator_rings as rings

pytestmark = pytest.mark.platform

#: Memory for the driver's rings, the images and an identity, and not for
#: the 4 KiB the runtime would give a boot log.
LESS_THAN_A_LOG = 2048


def play(steps, *, card=None, cards=1, boot=from_host, channels=0):
    """Plays `steps`, the host's, to their end, on a board with `cards` cards
    of so many data `channels`.

    A card's CPU plays `card`, or the stand-in for its firmware. Returns
    what the steps return.
    """
    returned = []

    def host():
        returned.append((yield from steps))

    board = accelerator(
        host=host,
        cards=cards,
        firmware=[card or scripted_firmware().script for _ in range(cards)],
        boot=boot,
        channels=channels,
    )
    board.platform.build()
    # The scripts take next to no simulated time, but for the few seconds
    # the runtime gives a silent card: a minute ends a boot that is stuck.
    board.platform.run_until(lambda: bool(returned), timeout=sp.s(60))
    assert returned, "The host's script did not get to its end."
    return returned[0]


def silent_after(stage):
    """A script for a card's CPU: the stand-in's, until it has said it is at
    `stage`, and no more. With None, it says nothing at all."""

    def script():
        if stage is not None:
            yield from until_it_says(stage)
        yield from ()

    return script


def starting_again_after(stage):
    """A script for a card's CPU that starts again by itself, once, as one
    its watchdog has bitten does: when it has said it is at `stage`."""

    def script():
        yield from until_it_says(stage)
        yield from scripted_firmware().script()

    return script


def until_it_says(stage):
    """The stand-in's steps, up to the one that says it is at `stage`."""
    saying_it = sp.write32(
        FRONTEND_BASE + accelerator_frontend.BOOT_STAGE, stage
    )
    steps = scripted_firmware().script()
    operation = next(steps)
    while operation != saying_it:
        operation = steps.send((yield operation))
    yield saying_it


def reset_after_the_offer(steps):
    """`steps`, a host's, with a reset of the card by someone else as soon
    as they have offered it a loader."""
    offering = card_registers(0) + rings.LOADER_LENGTH
    operation = next(steps)
    while operation.operands[:1] != (offering,):
        operation = steps.send((yield operation))
    yield operation
    yield from reset_through_its_register(card_registers(0))
    return (yield from steps)


def register(name):
    """Steps that read one of the card's registers for its host, by name."""
    return (yield sp.read32(card_registers(0) + getattr(rings, name)))


def refused(images):
    """Steps that bring the card up with `images`, and return the error that
    the card refused one of them."""
    with pytest.raises(sp.CardBootRefused) as refusal:
        yield from bring_up_the_card(images=images)
    return refusal.value


def the_answer_of(card, mlp, x):
    """Steps that load the network's program into the card and run it."""
    handle = yield from card.load(mlp.program.image())
    return (yield from card.run(handle, x, OUTPUT_LENGTH))


class TestWhenTheHostBringsUpACardThatBootsFromIt:
    def test_the_card_runs_a_program_as_numpy_does(self):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            return (yield from the_answer_of(card, mlp, x))

        np.testing.assert_array_equal(from_floats(play(steps())), mlp.numpy(x))

    def test_what_its_rom_and_its_loader_said_is_the_cards_boot_log(self):
        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            return card.boot_log

        # Word for word what the real two say of an image they start.
        assert play(steps()) == (
            "rom: stand-in loader: 25 bytes to 0x40001000, "
            "jumping to 0x40001000\n"
            "loader: stand-in firmware: 27 bytes to 0x40001100, "
            "jumping to 0x40001100\n"
        )

    def test_the_card_has_no_room_for_a_log_once_the_host_has_it_back(self):
        # A ROM that started again by itself would write in memory the
        # runtime has since given to something else.
        def steps():
            yield from bring_up_the_card(images=scripted_images())
            return (yield from register("BOOT_LOG_SIZE"))

        assert play(steps()) == 0

    def test_only_another_stage_interrupts_the_host_from_then_on(self):
        # A stage is news once the firmware runs: the card's CPU has started
        # again by itself. Nothing else of a boot is, and a bit of it left
        # enabled and unacknowledged would hide the card's responses.
        def steps():
            yield from bring_up_the_card(images=scripted_images())
            return (yield from register("BOOT_INTERRUPT_ENABLE"))

        assert play(steps()) == rings.BOOT_INTERRUPT_ENABLE_STAGE


class TestWhenTheHostHasNoRoomForABootLog:
    def test_the_card_boots_without_one(self):
        def steps():
            card = yield from bring_up_the_card(
                images=scripted_images(), memory_size=LESS_THAN_A_LOG
            )
            yield from card.identify()
            return card.boot_log

        assert play(steps()) == ""


class TestWhenTheHostHasNoRoomForAnImage:
    def test_the_error_says_how_much_was_wanted(self):
        memory_size = 2048
        loader = bytes(memory_size)

        def steps():
            with pytest.raises(MemoryError, match=f"{len(loader)} bytes"):
                yield from bring_up_the_card(
                    images=scripted_images()._replace(loader=loader),
                    memory_size=memory_size,
                )

        play(steps())


class TestWhenTheHostBringsUpACardThatBootsItself:
    def test_it_needs_no_images_and_the_card_has_no_boot_log(self):
        def steps():
            card = yield from bring_up_the_card()
            return card.boot_log

        assert play(steps(), boot=None) == ""


class TestWhenTheHostBringsUpFourCardsThatBootFromIt:
    def test_each_boots_and_runs_a_program_of_its_own_as_numpy_does(self):
        mlps = [Mlp(seed=number) for number in range(4)]
        x = an_input(seed=99)

        def steps():
            cards = yield from bring_up_the_cards(images=scripted_images())
            outputs = []
            for card, mlp in zip(cards, mlps, strict=True):
                outputs.append((yield from the_answer_of(card, mlp, x)))
            return outputs

        outputs = play(steps(), cards=4)

        for output, mlp in zip(outputs, mlps, strict=True):
            np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))


class TestWhenOneOfFourCardsRefusesToBootAsTheyAreBroughtUp:
    def test_the_error_says_which(self):
        # Asked for once for each card, in their order.
        images = iter(
            [scripted_images(), scripted_images(), with_a_damaged_firmware()]
        )

        def steps():
            with pytest.raises(sp.CardBootRefused) as refusal:
                yield from bring_up_the_cards(images=lambda: next(images))
            return refusal.value

        refusal = play(steps(), cards=4)

        assert refusal.card == 2
        assert str(refusal).startswith("Card 2: ")


class TestWhenTheCardRefusesAnImage:
    # The addresses are the card's memory's, where the stand-in has room.
    @pytest.mark.parametrize(
        ("which", "image", "reason", "said"),
        bad_images(at=MEMORY_BASE + 0x1000),
    )
    def test_the_error_says_which_and_why_and_ends_with_the_cards_words(
        self, which, image, reason, said
    ):
        refusal = play(refused(scripted_images()._replace(**{which: image})))

        assert (refusal.image, refusal.reason) == (which, reason)
        assert refusal.boot_log.endswith(said)
        assert str(refusal).endswith(refusal.boot_log)

    def test_brought_up_again_with_good_images_the_card_boots(self):
        def steps():
            yield from refused(scripted_images()._replace(firmware=None))
            card = yield from bring_up_the_card(images=scripted_images())
            return (yield from card.identify())

        assert play(steps()).firmware_name == "socpuppet script"

    def test_the_card_is_left_with_nowhere_to_write_in_the_hosts_memory(self):
        def steps():
            yield from refused(scripted_images()._replace(firmware=None))
            return (yield from register("BOOT_LOG_SIZE"))

        assert play(steps()) == 0


class TestWhenTheHostHasNoImagesForACardThatBootsFromIt:
    def test_it_is_told_what_to_give_and_the_card_is_left_as_it_was(self):
        def steps():
            with pytest.raises(ValueError, match=r"images="):
                yield from bring_up_the_card()
            return (yield from register("BOOT_STAGE"))

        assert play(steps()) == rings.BOOT_STAGE_ROM


class TestWhenTheCardSaysNothingMoreInTheMiddleOfItsBoot:
    @pytest.mark.parametrize(
        ("last_word", "stage"),
        [
            (None, rings.BOOT_STAGE_STARTING),
            (rings.BOOT_STAGE_ROM, rings.BOOT_STAGE_ROM),
            (rings.BOOT_STAGE_LOADER, rings.BOOT_STAGE_LOADER),
        ],
        ids=["its ROM never speaks", "its ROM stops", "its loader stops"],
    )
    def test_the_error_names_the_stage_it_stopped_at(self, last_word, stage):
        def steps():
            with pytest.raises(sp.CardBootStalled) as stalled:
                yield from bring_up_the_card(images=scripted_images())
            return stalled.value

        error = play(steps(), card=silent_after(last_word))

        assert error.stage == stage


class TestWhenTheCardStartsAgainInTheMiddleOfItsBoot:
    def test_by_itself_the_error_says_so(self):
        def steps():
            with pytest.raises(sp.CardBootError, match="started again"):
                yield from bring_up_the_card(images=scripted_images())

        play(steps(), card=starting_again_after(rings.BOOT_STAGE_LOADER))

    def test_reset_by_someone_else_the_error_says_so_and_it_boots_next_time(
        self,
    ):
        def steps():
            with pytest.raises(sp.CardBootError, match="started again"):
                yield from reset_after_the_offer(
                    bring_up_the_card(images=scripted_images())
                )
            card = yield from bring_up_the_card(images=scripted_images())
            return (yield from card.identify())

        assert play(steps()).firmware_name == "socpuppet script"


class TestWhenTheHostResetsACardItHasBooted:
    def test_the_card_boots_again_and_runs_a_program_as_numpy_does(self):
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            yield from card.reset()
            return (yield from the_answer_of(card, mlp, x))

        np.testing.assert_array_equal(from_floats(play(steps())), mlp.numpy(x))


class TestWhenTheHostsImagesAreFiles:
    def test_a_card_boots_from_what_is_in_them_at_each_boot(self, tmp_path):
        scripted_images().write_to(tmp_path)

        def steps():
            card = yield from bring_up_the_card(images=images_in(tmp_path))
            with_a_damaged_firmware().write_to(tmp_path)
            with pytest.raises(sp.CardBootRefused) as refusal:
                yield from card.reset()
            return refusal.value

        assert play(steps()).reason == rings.IMAGE_RESULT_BAD_CRC

    def test_one_that_is_not_there_is_named(self, tmp_path):
        with pytest.raises(FileNotFoundError, match=r"accelerator_loader\.img"):
            images_in(tmp_path)()

    def test_a_card_reset_while_one_is_missing_does_not_boot(self, tmp_path):
        scripted_images().write_to(tmp_path)

        def steps():
            card = yield from bring_up_the_card(images=images_in(tmp_path))
            (tmp_path / "accelerator_firmware.img").unlink()
            with pytest.raises(sp.CardBootError) as failure:
                yield from card.reset()
            return failure.value

        assert "accelerator_firmware.img" in str(play(steps()))

    def test_images_without_a_firmware_are_not_written(self, tmp_path):
        no_firmware = scripted_images()._replace(firmware=None)

        with pytest.raises(ValueError, match="no firmware"):
            no_firmware.write_to(tmp_path)


class TestWhenTheHostReadsItsImagesAfreshAtEachBoot:
    def test_a_card_that_is_reset_boots_from_what_they_are_by_then(self):
        on_the_host = [scripted_images()]

        def steps():
            card = yield from bring_up_the_card(images=lambda: on_the_host[-1])
            on_the_host.append(scripted_images()._replace(firmware=None))
            with pytest.raises(sp.CardBootRefused) as refusal:
                yield from card.reset()
            return refusal.value

        assert play(steps()).image == "firmware"


class TestWhenTheCardsCpuHasStartedAgainByItself:
    def test_a_check_refuses_a_handle_from_before(self):
        cpu = ACpuWithAWatchdog()

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            handle = yield from card.load(a_small_mlp().program.image())
            yield from cpu.bitten()
            with pytest.raises(sp.StaleHandle):
                yield from card.check(handle)

        play(steps(), card=cpu.script)

    def test_recovered_it_boots_again_and_runs_a_program_as_numpy_does(self):
        cpu = ACpuWithAWatchdog()
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            yield from cpu.bitten()
            yield from card.recover()
            return (yield from the_answer_of(card, mlp, x))

        output = play(steps(), card=cpu.script)

        np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))

    def test_a_run_it_was_given_is_lost_and_the_wait_for_it_says_so(self):
        cpu = ACpuWithAWatchdog()

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            handle = yield from card.load(a_small_mlp().program.image())
            cpu.is_bitten_as_it_next_wakes()
            job = yield from card.execute(
                handle, an_input(seed=1), OUTPUT_LENGTH
            )
            with pytest.raises(sp.CardWasReset):
                yield from card.wait(job)

        play(steps(), card=cpu.script)

    def test_a_channels_user_is_told_that_it_went_with_the_card(self):
        cpu = ACpuWithAWatchdog()

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            channel = yield from card.open_channel()
            yield from cpu.bitten()
            with pytest.raises(sp.ChannelLost):
                yield from channel.load(a_small_mlp().program.image())

        play(steps(), card=cpu.script, channels=1)

    def test_recovered_its_channel_is_there_for_another_user(self):
        cpu = ACpuWithAWatchdog()
        mlp = a_small_mlp()
        x = an_input(seed=1)

        def steps():
            card = yield from bring_up_the_card(images=scripted_images())
            yield from card.open_channel()
            yield from cpu.bitten()
            channel = yield from card.open_channel()
            return (yield from the_answer_of(channel, mlp, x))

        output = play(steps(), card=cpu.script, channels=1)

        np.testing.assert_array_equal(from_floats(output), mlp.numpy(x))


class TestWhenTheRegisterMapHasNoNameForANumber:
    def test_the_number_is_said_and_that_it_has_none(self):
        assert name_of(99, "IMAGE_RESULT_") == (
            "99, which the register map has no name for"
        )
