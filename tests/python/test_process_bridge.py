"""🧵 The process bridge from Python: two platforms, each in a process of its
own, joined so that one's accesses are made on the other's bus.

The bridge's own behaviour is tested in C++ (tests/cpp/contracts/); these
tests are of its Python class and of running free from Python.
"""

import pytest

import socpuppet as sp

# The far side has said goodbye by the time the near side's run ends, so it
# has only to exit: a hang here, not a slow machine, is what this catches.
ENDS_WITHIN = 60


def a_ram(socket):
    """A RAM behind a bridge's end: the far side, built by `sp.FarSide`."""
    platform = sp.Platform()
    end = platform.add("end", sp.ProcessBridgeEnd(socket=socket))
    ram = platform.add("ram", sp.Memory(size=0x100))
    platform.connect(end.initiator, ram.socket)
    platform.build()
    return sp.FarBoard(platform, consoles={})


def a_ram_in_another_process():
    """A RAM behind a bridge's far end, in a process of its own."""
    return sp.FarSide.start(a_ram)


def write_then_read_across(far_side):
    """Writes 0xC0FFEE across the bridge, reads it back, and runs until done.

    Returns what was read.
    """
    read_back = []

    def script():
        yield sp.write32(0x10, 0xC0FFEE)
        read_back.append((yield sp.read32(0x10)))

    platform = sp.Platform()
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script))
    end = platform.add("end", sp.ProcessBridgeEnd(socket=far_side.socket))
    platform.connect(cpu.socket, end.target)
    platform.build()
    platform.run_free(until=lambda: bool(read_back))
    return read_back


@pytest.mark.platform
class TestWhenAScriptWritesAndReadsAcrossAProcessBridge:
    def test_the_far_processes_ram_keeps_what_was_written(self):
        far_side = a_ram_in_another_process()

        read_back = write_then_read_across(far_side)

        assert read_back == [0xC0FFEE]
        far_side.wait(timeout=ENDS_WITHIN)

    def test_the_far_process_ends_cleanly_once_the_near_one_is_done(self):
        far_side = a_ram_in_another_process()

        write_then_read_across(far_side)

        assert far_side.wait(timeout=ENDS_WITHIN) == 0
