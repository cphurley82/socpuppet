"""🎭 A memory's error log, with Python for the error and a script for the CPU."""

import pytest

import socpuppet as sp
from socpuppet.regs import memory_error_log

pytestmark = pytest.mark.platform

BASE = 0x1000
MEMORY_SIZE = 0x1_0000


def a_platform_whose_cpu_runs(script):
    """A 🎭 scripted CPU with a memory error log on its bus. Returns the
    platform, built, and the log."""
    platform = sp.Platform()
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script))
    bus = platform.add("bus", sp.Router())
    errors = platform.add("errors", sp.MemoryErrorLog(memory_size=MEMORY_SIZE))
    platform.connect(cpu.socket, bus.target)
    bus.map(errors.cpu, base=BASE)
    platform.connect(errors.irq, cpu.irq)
    platform.build()
    return platform, errors


class TestAnErrorInjectedIntoARunningPlatform:
    def test_interrupts_the_cpu_then_and_says_what_it_is_and_where(self):
        found = []

        def cpu():
            yield sp.write32(
                BASE + memory_error_log.INTERRUPT_ENABLE,
                memory_error_log.INTERRUPT_ENABLE_PENDING,
            )
            yield sp.wait_irq()
            found.extend(
                (
                    platform.time,
                    (yield sp.read32(BASE + memory_error_log.KIND)),
                    (yield sp.read32(BASE + memory_error_log.ADDRESS)),
                )
            )

        platform, errors = a_platform_whose_cpu_runs(cpu)
        platform.run(sp.us(5))

        errors.inject(0x1234, corrected=False)
        platform.run(sp.us(5))

        assert found == [
            sp.us(5),
            memory_error_log.KIND_UNCORRECTED,
            0x1234,
        ]

    def test_can_come_from_a_script_at_a_time_of_its_choosing(self):
        kinds = []

        def cpu():
            yield sp.wait(sp.ns(300))
            errors.inject(0x10, corrected=True)
            kinds.append((yield sp.read32(BASE + memory_error_log.KIND)))

        platform, errors = a_platform_whose_cpu_runs(cpu)

        platform.run()

        assert kinds == [memory_error_log.KIND_CORRECTED]


class TestAnErrorOutsideTheMemory:
    @pytest.mark.parametrize("address", [-1, MEMORY_SIZE])
    def test_is_refused_and_the_error_says_how_big_the_memory_is(self, address):
        _, errors = a_platform_whose_cpu_runs(None)

        with pytest.raises(ValueError, match="0x10000 bytes"):
            errors.inject(address, corrected=True)
