"""🧵 Boards of several SoCs, each described once, for the tests of placement.

`sp.run_on_cores` calls a board's function in every process it starts, so
each is a function at the top of a module, and what it is given is what
JSON can carry.
"""

import functools
import os
import pathlib

import socpuppet as sp

#: Where the script's SoC has its console, and its window onto the far SoC.
UART_BASE = 0x1000_0000
WINDOW_BASE = 0x8000_0000
WINDOW_SIZE = 0x1000
#: What the script writes across, and where.
WRITTEN = 0xC0FFEE
OFFSET = 0x10


def a_script_and_a_ram(board, *, ram_writes_its_process_to):
    """A script that writes a number into a RAM on another SoC, and reads it.

        script ─▶ bus ─┬─▶ uart
                       └─▶ window ══ link ══▶ ram     (another SoC)

    The script prints what it read back on its console, "script". The RAM's
    SoC writes the id of the process it is built in to the file
    `ram_writes_its_process_to`.
    """
    board.soc("script", _the_script)
    board.soc(
        "ram", functools.partial(_the_ram, write_to=ram_writes_its_process_to)
    )
    board.link("link", "script", "ram", to_b=("window", "memory"))


def _the_script(platform):
    def script():
        yield sp.write32(WINDOW_BASE + OFFSET, WRITTEN)
        read_back = yield sp.read32(WINDOW_BASE + OFFSET)
        for byte in f"read {read_back:#x}\n".encode():
            yield sp.write(UART_BASE, bytes([byte]))

    place = platform.group("script")
    cpu = place.add("cpu", sp.ScriptedBusMaster(script))
    bus = place.add("bus", sp.Router())
    uart = place.add("uart", sp.Ns16550())
    platform.connect(cpu.socket, bus.target)
    bus.map(uart.socket, base=UART_BASE)
    return sp.Soc(
        consoles={"script": uart},
        ports={"window": bus.add_output(base=WINDOW_BASE, size=WINDOW_SIZE)},
    )


def _the_ram(platform, *, write_to):
    pathlib.Path(write_to).write_text(str(os.getpid()))
    ram = platform.group("ram").add("ram", sp.Memory(size=WINDOW_SIZE))
    return sp.Soc(ports={"memory": ram.socket})
