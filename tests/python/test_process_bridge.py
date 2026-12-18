"""🧵 The process bridge from Python: two platforms, each in a process of its
own, joined so that one's accesses are made on the other's bus.

The bridge's own behaviour is tested in C++ (tests/cpp/contracts/); these
tests are of its Python class and of running free from Python.
"""

import socket
import subprocess
import sys

import pytest

import socpuppet as sp
from processes import environment

# The far side: a RAM behind its end of the bridge, run free until the near
# side says goodbye. Its socket comes as its first argument.
FAR_SIDE = """
import sys
import socpuppet as sp

platform = sp.Platform()
end = platform.add("end", sp.ProcessBridgeEnd(socket=int(sys.argv[1])))
ram = platform.add("ram", sp.Memory(size=0x100))
platform.connect(end.initiator, ram.socket)
platform.build()
platform.run_free(until=lambda: True)
"""


# The far side has said goodbye by the time the near side's run ends, so it
# has only to exit: a hang here, not a slow machine, is what this catches.
ENDS_WITHIN = 60


def a_ram_in_another_process():
    """A RAM behind a bridge's far end, in a process of its own.

    Returns the near half of the socket that joins them, and the process.
    """
    near, far = socket.socketpair()
    with far:
        process = subprocess.Popen(
            [sys.executable, "-c", FAR_SIDE, str(far.fileno())],
            env=environment(),
            pass_fds=(far.fileno(),),
        )
    return near, process


def write_then_read_across(near):
    """Writes 0xC0FFEE across the bridge, reads it back, and runs until done.

    Returns what was read.
    """
    read_back = []

    def script():
        yield sp.write32(0x10, 0xC0FFEE)
        read_back.append((yield sp.read32(0x10)))

    platform = sp.Platform()
    cpu = platform.add("cpu", sp.ScriptedBusMaster(script))
    end = platform.add("end", sp.ProcessBridgeEnd(socket=near.detach()))
    platform.connect(cpu.socket, end.target)
    platform.build()
    platform.run_free(until=lambda: bool(read_back))
    return read_back


@pytest.mark.platform
class TestWhenAScriptWritesAndReadsAcrossAProcessBridge:
    def test_the_far_processes_ram_keeps_what_was_written(self):
        near, far_side = a_ram_in_another_process()

        read_back = write_then_read_across(near)

        assert read_back == [0xC0FFEE]
        far_side.wait(timeout=ENDS_WITHIN)

    def test_the_far_process_ends_cleanly_once_the_near_one_is_done(self):
        near, far_side = a_ram_in_another_process()

        write_then_read_across(near)

        assert far_side.wait(timeout=ENDS_WITHIN) == 0
