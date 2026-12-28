"""The ROM of a card with no flash, on the card's own CPU.

The host is 🎭 a script (flashless_card.py), and the ROM is the real one
(firmware/accelerator_boot). The loader it is offered here is a few
instructions that say a word on the card's console: the real loader is
test_accelerator_loader.py's.
"""

import zlib

import pytest

import socpuppet as sp
from card_with_a_cpu import (
    BOOT_RAM_BASE,
    NOWHERE_IS_AT,
    an_image,
    damaged,
    leave_it,
    play,
    sleeps,
)
from flashless_card import LOG_AT, NOWHERE, HostThatBootsTheCard, Offer
from riscv_program import T0, T1, ZERO, li, lui, machine_code, says, store
from socpuppet.boards.cpu_kit import SRAM_BASE, SRAM_SIZE, TIMER_BASE, UART_BASE
from socpuppet.regs import (
    accelerator_rings,
    boot_image_header,
)

pytestmark = pytest.mark.platform

ACCEPTED = accelerator_rings.LOADER_RESULT_ACCEPTED
#: Far more than the ROM needs for a loader of a few instructions, and an
#: end to a run that is stuck.
LONG_ENOUGH = sp.ms(20)


#: What the loader here says, and the loader.
WORD = "eggs"
A_PROGRAM = says(WORD, uart=UART_BASE)
GOOD_LOADER = an_image(A_PROGRAM)


def a_host(*offers, **options):
    """A host with loaders to offer, one after the other."""
    return HostThatBootsTheCard(offers=offers, images={}, **options)


def until_a_loader_is_accepted(host):
    """The host's steps until the ROM has accepted a loader of its."""
    yield from host.make_ready()
    while ACCEPTED not in host.loader_results:
        yield from host.see_to(leave_it)


class TestWhenTheHostOffersALoader:
    def test_the_rom_accepts_it_and_it_runs(self, firmware):
        host = a_host(Offer(GOOD_LOADER))

        played = play(
            until_a_loader_is_accepted(host), firmware, timeout=LONG_ENOUGH
        )
        played.platform.run(LONG_ENOUGH)

        assert played.console.endswith(WORD)

    def test_the_host_has_read_what_the_rom_said_by_the_time_it_is_accepted(
        self, firmware
    ):
        host = a_host(Offer(GOOD_LOADER))

        play(until_a_loader_is_accepted(host), firmware, timeout=LONG_ENOUGH)

        assert host.log == (
            f"rom: spam: {len(A_PROGRAM)} bytes to {SRAM_BASE:#x}, "
            f"jumping to {SRAM_BASE:#x}\n"
        )


def that_overwrites_the_roms_line(length):
    """A loader that puts `length` where the ROM has its line's, and traps.

    Its last instruction is four bytes of zeros, which RISC-V keeps as one
    no CPU has.
    """
    return an_image(
        machine_code(
            [
                lui(T0, BOOT_RAM_BASE >> 12),
                li(T1, length),
                store(T1, T0, 0, xlen=32),
                0,
            ]
        )
    )


class TestWhenALoaderOverwritesTheRomsMemoryAndThenTraps:
    @pytest.mark.parametrize("length", [5, 2047])
    def test_the_host_reads_which_trap_and_where(self, length, firmware):
        host = a_host(Offer(that_overwrites_the_roms_line(length)))

        def steps():
            yield from until_a_loader_is_accepted(host)
            while "trap" not in host.log:
                yield from host.see_to(leave_it)

        play(steps(), firmware, timeout=LONG_ENOUGH)

        # mcause 2 is an instruction the CPU does not have.
        assert host.log.endswith(
            "\nrom: stopped by a trap: mcause 0x2, "
            f"mepc {SRAM_BASE + 12:#x}, mtval 0x0\n"
        )


#: Sets the CPU's timer to interrupt at time 0, which is past, enables that
#: interrupt, and traps on four bytes of zeros. The two registers of the
#: timer are the halves of `mtimecmp`, the time it interrupts at.
ENABLE_A_PENDING_INTERRUPT_AND_TRAP = machine_code(
    [
        lui(T0, (TIMER_BASE + 0x4000) >> 12),
        store(ZERO, T0, 0, xlen=32),
        store(ZERO, T0, 4, xlen=32),
        li(T1, 1 << 7),
        0x30431073,  # csrw mie, t1
        0,
    ]
)


class TestWhenALoaderEnablesAnInterruptThatIsPendingAndThenTraps:
    def test_the_cpu_sleeps_once_the_rom_has_said_so(self, firmware):
        host = a_host(Offer(an_image(ENABLE_A_PENDING_INTERRUPT_AND_TRAP)))

        played = play(
            until_a_loader_is_accepted(host), firmware, timeout=LONG_ENOUGH
        )

        assert sleeps(played.platform)
        assert "rom: stopped by a trap" in played.console


class TestWhenTheHostIsLongInOfferingALoader:
    def test_the_card_sleeps_until_it_does(self, firmware):
        host = a_host()
        played = play(host.make_ready(), firmware, timeout=LONG_ENOUGH)

        # With no limit: this ends only when nothing in the simulation is
        # left to do, and a CPU that asked again and again would never.
        played.platform.run()

        assert played.console == ""

    def test_the_card_takes_it_when_it_comes(self, firmware):
        host = a_host(Offer(GOOD_LOADER))

        def steps():
            yield sp.wait(sp.ms(10))
            yield from until_a_loader_is_accepted(host)

        played = play(steps(), firmware, timeout=LONG_ENOUGH)
        played.platform.run(LONG_ENOUGH)

        assert played.console.endswith(WORD)


class TestWhenTheHostHasNoOtherLoaderAfterOneIsRefused:
    def test_the_rom_refuses_it_once_and_sleeps(self, firmware):
        host = a_host(Offer(b"spam" * 100))

        def until_it_is_refused():
            yield from host.make_ready()
            while not host.loader_results:
                yield from host.see_to(leave_it)

        played = play(until_it_is_refused(), firmware, timeout=LONG_ENOUGH)
        # Time enough to refuse it many times over.
        played.platform.run(LONG_ENOUGH)

        assert played.console == "rom: what the host has is not an image\n"
        # With no limit: it ends only if the card is asleep.
        played.platform.run()


class TestWhenTheHostHasRoomForOnlyAFewBytesOfTheBootLog:
    def test_the_rom_writes_as_many_of_what_it_says_and_no_more(self, firmware):
        host = a_host(Offer(GOOD_LOADER), log_size=len("rom: spam"))

        played = play(
            until_a_loader_is_accepted(host), firmware, timeout=LONG_ENOUGH
        )

        assert host.log == "rom: spam"
        assert played.platform.peek(
            LOG_AT + len(host.log), 8, via=played.host.socket
        ) == bytes(8)


def said_to_have(length, image):
    """`image`, with a header that says it has `length` bytes."""
    at = boot_image_header.LENGTH
    return image[:at] + length.to_bytes(4, "little") + image[at + 4 :]


#: So many bytes that adding them to an address comes round to a low one.
NEARLY_ALL_THERE_ARE = 0xFFFF_FFF0
#: The last address of the card's SRAM, where no program fits.
THE_LAST_BYTE = SRAM_BASE + SRAM_SIZE - 1
#: What is wrong with a loader, the reason the ROM gives for refusing it,
#: and its sentence.
REFUSALS = [
    pytest.param(
        Offer(b"spam" * 100),
        accelerator_rings.LOADER_RESULT_NOT_AN_IMAGE,
        "rom: what the host has is not an image",
        id="not an image",
    ),
    pytest.param(
        Offer(an_image(A_PROGRAM, xlen=64)),
        accelerator_rings.LOADER_RESULT_WRONG_WIDTH,
        "rom: spam is a 64-bit image, and this is a 32-bit CPU",
        id="for a 64-bit CPU",
    ),
    pytest.param(
        Offer(damaged(GOOD_LOADER)),
        accelerator_rings.LOADER_RESULT_BAD_CRC,
        "rom: spam: bad CRC: its header says "
        f"{zlib.crc32(A_PROGRAM):#010x}, and its bytes come to "
        f"{zlib.crc32(damaged(A_PROGRAM)):#010x}",
        id="damaged",
    ),
    pytest.param(
        Offer(an_image(A_PROGRAM, at=THE_LAST_BYTE)),
        accelerator_rings.LOADER_RESULT_TOO_BIG,
        f"rom: spam: no room for {len(A_PROGRAM)} bytes at {THE_LAST_BYTE:#x}",
        id="too big for where it goes",
    ),
    pytest.param(
        Offer(said_to_have(NEARLY_ALL_THERE_ARE, GOOD_LOADER)),
        accelerator_rings.LOADER_RESULT_TOO_BIG,
        f"rom: spam: no room for {NEARLY_ALL_THERE_ARE} bytes at "
        f"{SRAM_BASE:#x}",
        id="said to be nearly 4 GiB",
    ),
    pytest.param(
        Offer(an_image(A_PROGRAM, at=0)),
        accelerator_rings.LOADER_RESULT_TOO_BIG,
        f"rom: spam: no room for {len(A_PROGRAM)} bytes at 0x0",
        id="for where there is no memory",
    ),
    pytest.param(
        Offer(GOOD_LOADER[:-1]),
        accelerator_rings.LOADER_RESULT_CUT_SHORT,
        "rom: the host has less of the image than there is",
        id="cut short",
    ),
    pytest.param(
        Offer(GOOD_LOADER, said_to_be_at=NOWHERE),
        accelerator_rings.LOADER_RESULT_HOST_MEMORY,
        f"rom: the host's memory could not be read at {NOWHERE_IS_AT}",
        id="where the host has no memory",
    ),
]


@pytest.mark.parametrize(("bad", "reason", "sentence"), REFUSALS)
class TestWhenTheHostOffersALoaderTheRomCannotStart:
    def test_the_rom_gives_the_reason_and_starts_the_next_one_offered(
        self, bad, reason, sentence, firmware
    ):
        host = a_host(bad, Offer(GOOD_LOADER))

        played = play(
            until_a_loader_is_accepted(host), firmware, timeout=LONG_ENOUGH
        )
        played.platform.run(LONG_ENOUGH)

        assert host.loader_results == [reason, ACCEPTED]
        assert played.console.startswith(f"{sentence}\n")
        assert host.log.startswith(f"{sentence}\n")
        assert played.console.endswith(WORD)
