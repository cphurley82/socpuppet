"""The accelerator card as a board: how it is described, and its firmware's
first words."""

import pathlib
import re

import pytest

import socpuppet as sp
from card_with_a_cpu import FIRST_WORDS
from devicetree_compiler import dtc_errors, needs_dtc
from elf_files import elf_file
from processes import run_socpuppet
from riscv_program import hangs_with_its_watchdog_on
from socpuppet.boards import accelerator as boards_accelerator
from socpuppet.boards.accelerator import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    FRONTEND_BASE,
    MEMORY_BASE,
    MEMORY_ERRORS_BASE,
    MEMORY_ERRORS_SOURCE,
    MEMORY_SIZE,
    MOST_ENGINES,
    VENDOR_ID,
    accelerator,
    add_accelerator_behind_an_endpoint,
    bring_up_the_card,
    card_registers,
    scripted_firmware,
)
from socpuppet.boards.accelerator_card import (
    WATCHDOG_SOURCE,
    interrupt_lines,
)
from socpuppet.boards.boot import ROM_BASE, from_host, from_rom
from socpuppet.boards.cpu_kit import SRAM_BASE, WATCHDOG_BASE
from socpuppet.boards.scripted_host import ROOT_PORTS_ECAM_BASE, idle_host
from socpuppet.pcie_host import PcieFunction
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_rings,
    accelerator_telemetry,
    memory_error_log,
)
from wiring import what_drives
from zephyr_module import ZEPHYR_MODULE, clock_rate

ACCELERATOR_BOARD = ZEPHYR_MODULE / "boards/socpuppet/socpuppet_accelerator"
ACCELERATOR_DESCRIPTION = pathlib.Path(boards_accelerator.__file__)
#: The card's firmware, built for its board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
PCI_TO_PCI_BRIDGE = 0x06_04_00


class TestACardDescribedToBootFromARom:
    def test_starts_its_cpu_in_a_rom_of_its_own_where_a_boot_rom_is_linked_to_run(
        self,
    ):
        board = accelerator(host=idle_host, boot=from_rom)
        [rom] = [
            each
            for each in board.platform.address_map(via=board.card.cpu.socket)
            if each.component == board.card.cpu_kit.rom.path
        ]

        assert board.card.cpu.component.reset_vector == rom.address
        assert rom.address == ROM_BASE
        assert rom.group == "card"

    def test_with_a_script_for_its_firmware_is_refused_since_it_has_no_cpu(
        self,
    ):
        with pytest.raises(ValueError, match=r"`boot`.*no CPU"):
            accelerator(
                host=idle_host,
                firmware=scripted_firmware().script,
                boot=from_rom,
            )


class TestACardDescribedToBootFromItsHost:
    def test_starts_its_cpu_in_a_rom_of_its_own(self):
        board = accelerator(host=idle_host, boot=from_host)
        [rom] = [
            each
            for each in board.platform.address_map(via=board.card.cpu.socket)
            if each.component == board.card.cpu_kit.rom.path
        ]

        assert board.card.cpu.component.reset_vector == rom.address

    def test_has_no_flash(self):
        card = accelerator(host=idle_host, boot=from_host).card

        assert card.boot_flash is None

    def test_has_its_frontend_strapped_to_say_so(self):
        board = accelerator(host=idle_host, boot=from_host)

        assert board.card.frontend.component.boots_from_host


class TestACardDescribedToBootAnyOtherWay:
    @pytest.mark.parametrize("boot", [None, from_rom])
    def test_has_its_frontend_strapped_to_say_it_boots_itself(self, boot):
        board = accelerator(host=idle_host, boot=boot)

        assert not board.card.frontend.component.boots_from_host


class TestACardWithAScriptForItsFirmware:
    def test_is_refused_a_gdb_port_and_told_there_is_no_cpu_to_debug(self):
        with pytest.raises(ValueError, match=r"gdb_port=1234") as refused:
            accelerator(
                host=idle_host,
                firmware=scripted_firmware().script,
                gdb_port=1234,
            )

        assert "a debugger attaches to a CPU" in str(refused.value)


class TestACardDescribedWithDataChannels:
    def test_has_a_vector_for_the_control_channel_and_then_one_for_each(
        self,
    ):
        card = accelerator(host=idle_host, channels=2).card

        assert card.endpoint.component.vectors == 3
        assert [line.path for line in interrupt_lines(card)] == [
            card.frontend.irq0.path,
            card.frontend.irq1.path,
            card.frontend.irq2.path,
        ]

    def test_has_its_forwarders_vector_after_those_of_its_channels(self):
        card = add_accelerator_behind_an_endpoint(
            sp.Platform(), channels=2, neighbours=1
        )

        assert card.endpoint.component.vectors == 4
        assert interrupt_lines(card)[3].path == card.forwarder.irq0.path


class TestACardDescribedAsReportingItsErrors:
    def test_has_a_vector_for_its_events_after_every_other(self):
        card = add_accelerator_behind_an_endpoint(
            sp.Platform(), channels=2, neighbours=1, errors=True
        )

        assert card.endpoint.component.vectors == 5
        assert interrupt_lines(card)[4].path == card.frontend.event_irq.path

    def test_has_its_watchdog_tell_its_frontend_when_it_bites(self):
        board = accelerator(host=idle_host, errors=True)

        assert what_drives(board.platform, board.card.frontend.bite) == [
            board.card.cpu_kit.wdt.bite.path
        ]

    def test_has_a_log_of_its_memorys_errors_on_its_cpus_bus_and_interrupts(
        self,
    ):
        board = accelerator(host=idle_host, errors=True, memory_size=1 << 20)
        errors = board.card.memory_errors
        [mapped] = [
            each
            for each in board.platform.address_map(via=board.card.cpu.socket)
            if each.component == errors.path
        ]

        assert mapped.address == MEMORY_ERRORS_BASE
        assert errors.component.memory_size == 1 << 20
        assert what_drives(
            board.platform,
            getattr(board.card.cpu_kit.plic, f"source{MEMORY_ERRORS_SOURCE}"),
        ) == [errors.irq.path]

    @pytest.mark.platform
    def test_forgets_its_memorys_errors_when_its_host_resets_it(self):
        registers = card_registers(0)
        statuses = []

        def status():
            return board.platform.peek32(
                MEMORY_ERRORS_BASE + memory_error_log.STATUS,
                via=board.card.cpu.socket,
            )

        def host():
            yield from bring_up_the_card()
            board.card.memory_errors.inject(0x1000, corrected=True)
            statuses.append(status())
            yield sp.write32(
                registers + accelerator_rings.RESET,
                accelerator_rings.RESET_CARD,
            )
            # The reset lasts a microsecond.
            yield sp.wait(sp.us(2))
            statuses.append(status())

        board = accelerator(
            host=host, errors=True, firmware=scripted_firmware().script
        )
        board.platform.build()
        board.platform.run_until(lambda: len(statuses) == 2, timeout=sp.ms(10))

        assert statuses == [memory_error_log.STATUS_PENDING, 0]


class TestACardsWatchdog:
    @pytest.mark.parametrize("errors", [False, True])
    def test_interrupts_by_one_number_whether_or_not_the_card_reports_errors(
        self, errors
    ):
        # One firmware image runs on both, and is told of one number.
        board = accelerator(host=idle_host, errors=errors)
        kit = board.card.cpu_kit

        assert what_drives(
            board.platform, getattr(kit.plic, f"source{WATCHDOG_SOURCE}")
        ) == [kit.wdt.irq.path]


class TestACardWhoseCpuHangsWithItsWatchdogOn:
    @pytest.mark.platform
    def test_says_that_its_firmware_failed_with_no_word_from_it(self, tmp_path):
        board = accelerator(host=idle_host, errors=True)
        board.platform.build()
        program = hangs_with_its_watchdog_on(watchdog=WATCHDOG_BASE)
        board.platform.load_elf(
            elf_file(
                tmp_path,
                xlen=32,
                entry=SRAM_BASE,
                segments=[(SRAM_BASE, program)],
            ),
            via=board.card.cpu.socket,
        )

        board.platform.run(sp.ms(1))

        fatal, unrecorded = (
            board.platform.peek32(
                FRONTEND_BASE + register, via=board.card.cpu.socket
            )
            for register in (
                accelerator_frontend.FATAL,
                accelerator_frontend.EVENTS_LOST,
            )
        )
        assert fatal == accelerator_frontend.FATAL_FIRMWARE
        assert unrecorded == 1


class TestACardsMemory:
    def test_is_as_big_as_the_board_says(self):
        board = accelerator(host=idle_host, memory_size=64 * MEMORY_SIZE)

        assert board.card.memory.component.size == 64 * MEMORY_SIZE

    def test_is_refused_past_the_top_of_its_cpus_address_map(self):
        # The memory starts at MEMORY_BASE, and the CPU's addresses are 32
        # bits wide.
        with pytest.raises(ValueError, match=r"4 GiB"):
            accelerator(host=idle_host, memory_size=(1 << 32) - MEMORY_BASE + 1)


class TestABoardOfSeveralCards:
    def test_is_refused_more_cards_than_the_hosts_window_has_ports_for(self):
        with pytest.raises(ValueError, match=r"room\s+for 1 to 6"):
            accelerator(host=idle_host, cards=7)

    def test_is_refused_one_script_for_the_firmware_of_them_all(self):
        with pytest.raises(ValueError, match=r"a script of its own"):
            accelerator(
                host=idle_host, cards=2, firmware=scripted_firmware().script
            )

    def test_is_refused_a_gdb_port_since_each_card_has_a_cpu(self):
        with pytest.raises(ValueError, match=r"gdb_port=1234"):
            accelerator(host=idle_host, cards=2, gdb_port=1234)


@pytest.mark.platform
class TestAHostScanningItsBus:
    def test_finds_the_card_beneath_a_root_port_by_its_ids_and_class(self):
        found = []

        def host():
            pci = sp.PcieHost(ecam=ROOT_PORTS_ECAM_BASE)
            found.extend((yield from pci.scan()))

        board = accelerator(host=host, firmware=scripted_firmware().script)
        board.platform.build()

        board.platform.run()

        assert [f for f in found if f.class_code != PCI_TO_PCI_BRIDGE] == [
            PcieFunction(
                bus=1,
                device=0,
                function=0,
                vendor_id=VENDOR_ID,
                device_id=DEVICE_ID,
                class_code=ACCELERATOR_CLASS,
            )
        ]


class TestTheZephyrBoardForTheCard:
    # The firmware's view of the card is its own CPU's: the host is not in
    # it. The command is the one that writes the file again.
    def test_its_devicetree_is_what_the_devicetree_command_prints(self):
        printed = run_socpuppet(
            "devicetree",
            str(ACCELERATOR_DESCRIPTION),
            "--via",
            "card.cpu.socket",
        ).stdout

        assert (
            ACCELERATOR_BOARD / "socpuppet_accelerator.dts"
        ).read_text() == printed

    def test_its_frontend_has_the_registers_of_the_most_channels_and_sensors(
        self,
    ):
        # One image runs on a card with any number of channels, and with
        # sensors or without.
        assert (
            bytes_of_registers("card_frontend")
            == accelerator_frontend.SIZE + accelerator_telemetry.SIZE
        )

    def test_it_has_as_many_engines_as_the_biggest_card(self):
        # One image runs on a card with any number of them, too.
        written = (ACCELERATOR_BOARD / "socpuppet_accelerator.dts").read_text()

        assert written.count("socpuppet,tensor-engine") == MOST_ENGINES

    def test_its_clock_rate_is_the_rate_the_cards_timer_counts_at(self):
        timer = accelerator(host=idle_host).card.cpu_kit.timer.component

        assert clock_rate() == timer.parameters["frequency_hz"]

    @needs_dtc
    def test_the_devicetree_compiler_accepts_it(self, tmp_path):
        board = (ACCELERATOR_BOARD / "socpuppet_accelerator.dts").read_text()

        assert dtc_errors(board, tmp_path) == ""


@pytest.mark.platform
class TestTheCardsFirmware:
    def test_says_how_much_of_the_cards_memory_it_has_for_programs(
        self, firmware
    ):
        board = accelerator(host=idle_host)
        board.platform.build()
        board.platform.load_elf(firmware(IMAGE), via=board.card.cpu.socket)
        console = board.card.cpu_kit.uart

        # Zephyr boots and says it in well under a millisecond of simulated
        # time: the limit is for firmware that never does.
        board.platform.run_until(
            lambda: FIRST_WORDS.search(console.output), timeout=sp.ms(10)
        )

        said = FIRST_WORDS.search(console.output)
        assert said, console.output
        assert 0 < int(said["bytes"]) <= MEMORY_SIZE


def bytes_of_registers(label):
    """How many bytes of registers the board's devicetree gives a node."""
    written = (ACCELERATOR_BOARD / "socpuppet_accelerator.dts").read_text()
    node = written.partition(f"{label}: ")[2].partition("}")[0]
    [size] = re.findall(r"reg = <.* (\w+)>;", node)
    return int(size, 0)
