"""A board for timing a crossing: a script writes to a RAM on another SoC.

    script ─▶ bus ─┬─▶ uart
                   └─▶ window ══ link ══▶ ram     (another SoC)

The script writes `size` bytes across the link `count` times, then reads
them back as often, and says on its console how long each took by the wall,
in microseconds. On one core the link is a plain connection; on two it is a
process bridge, and the difference is what a crossing costs.
"""

import functools
import time

import socpuppet as sp

UART_BASE = 0x1000_0000
WINDOW_BASE = 0x8000_0000
WINDOW_SIZE = 0x20_0000


def a_script_and_a_ram(board, *, size, count):
    """Describe the script's SoC, the RAM's, and the link between them."""
    board.soc("script", functools.partial(_the_script, size=size, count=count))
    board.soc("ram", _the_ram)
    board.link("link", "script", "ram", to_b=("window", "memory"))


def _the_script(platform, *, size, count):
    def script():
        data = bytes(size)
        started = time.perf_counter()
        for _ in range(count):
            yield sp.write(WINDOW_BASE, data)
        written = time.perf_counter()
        for _ in range(count):
            yield sp.read(WINDOW_BASE, size)
        read = time.perf_counter()
        line = (
            f"write {1e6 * (written - started) / count:.2f} "
            f"read {1e6 * (read - written) / count:.2f}\n"
        )
        for byte in line.encode():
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


def _the_ram(platform):
    ram = platform.group("ram").add("ram", sp.Memory(size=WINDOW_SIZE))
    return sp.Soc(ports={"memory": ram.socket})
