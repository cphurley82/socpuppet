"""🧵 Boards of several SoCs, each described once, for the tests of placement.

`sp.run_on_cores` calls a board's function in every process it starts, so
each is a function at the top of a module, and what it is given is what
JSON can carry.
"""

import atexit
import functools
import os
import pathlib
import threading

import numpy as np

import forwarding
import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import (
    add_accelerator_behind_an_endpoint,
    bring_up_the_card,
    bring_up_the_cards,
    scripted_firmware,
)
from socpuppet.boards.drive import (
    add_drive_on_another_soc,
    endpoint_ports,
    pcie_link,
    root_complex_ports,
)
from socpuppet.boards.host import host
from socpuppet.boards.scale_up import forwarder_ports, neighbours_link
from socpuppet.boards.scripted_host import (
    ROOT_PORTS_ECAM_BASE,
    add_scripted_host,
)
from socpuppet.boards.ssd import add_ssd_behind_an_endpoint
from socpuppet.regs import scale_up_port

#: Where the script's SoC has its console, and its window onto the far SoC.
UART_BASE = 0x1000_0000
WINDOW_BASE = 0x8000_0000
WINDOW_SIZE = 0x1000
#: What the script writes across, and where.
WRITTEN = 0xC0FFEE
OFFSET = 0x10
#: Where the scale-up port's SoC has its port's registers, and its memory.
PORT_BASE = 0x1001_0000
MEMORY_BASE = 0x4000_0000
#: Which of the switch's ports the card's link is joined to.
SWITCH_PORT = 2
#: What the scripted host has the card run its program on: four floats,
#: two of them below 0.
RELU_INPUT = np.array([-2.0, -0.5, 0.5, 2.0], dtype=np.float32).tobytes()
#: What a ReLU of it is: the two below 0 made 0.
RELU_OUTPUT = np.array([0.0, 0.0, 0.5, 2.0], dtype=np.float32).tobytes()


def a_script_and_a_ram(
    board,
    *,
    ram_writes_its_process_to=None,
    ram_s_process_ends_with=0,
    ram_s_process_sticks=False,
    ram_cannot_be_loaded=False,
    ram_says_it_is_loaded_in=None,
    ram_writes_what_it_hears_to=None,
):
    """A script that writes a number into a RAM on another SoC, and reads it.

        script ─▶ bus ─┬─▶ uart
                       └─▶ window ══ link ══▶ ram     (another SoC)

    The script prints what it read back on its console, "script". The RAM's
    SoC writes the id of the process it is built in to the file
    `ram_writes_its_process_to`, if given, and with `ram_s_process_ends_with` has
    that process end with that status, however its run went. With
    `ram_s_process_sticks` that process sticks once it has written it, and
    builds nothing. With `ram_cannot_be_loaded` its load raises, and with
    `ram_says_it_is_loaded_in` its load makes that file. A line it is told
    goes into the file `ram_writes_what_it_hears_to`, and with None it hears
    nothing.
    """
    board.soc("script", _the_script)
    board.soc(
        "ram",
        functools.partial(
            _the_ram,
            write_to=ram_writes_its_process_to,
            ends_with=ram_s_process_ends_with,
            sticks=ram_s_process_sticks,
            cannot_be_loaded=ram_cannot_be_loaded,
            says_it_is_loaded_in=ram_says_it_is_loaded_in,
            writes_what_it_hears_to=ram_writes_what_it_hears_to,
        ),
    )
    board.link("link", "script", "ram", to_b=("window", "memory"))


def a_script_a_relay_and_a_ram(board):
    """The script and the RAM with a SoC between them that passes it on.

        script ─▶ window ══ link ══▶ relay ══ onward ══▶ ram

    A chain of three: with a process each, the relay's is joined to two far
    processes, and the script's and the RAM's to one each.
    """
    board.soc("script", _the_script)
    board.soc("relay", _the_relay)
    board.soc("ram", _the_ram)
    board.link("link", "script", "relay", to_b=("window", "in"))
    board.link("onward", "relay", "ram", to_b=("out", "memory"))


def _the_relay(platform):
    bus = platform.group("relay").add("bus", sp.Router())
    return sp.Soc(
        ports={
            "in": bus.target,
            "out": bus.add_output(base=0, size=WINDOW_SIZE),
        }
    )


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


def _the_ram(
    platform,
    *,
    write_to=None,
    ends_with=0,
    sticks=False,
    cannot_be_loaded=False,
    says_it_is_loaded_in=None,
    writes_what_it_hears_to=None,
):
    if write_to is not None:
        pathlib.Path(write_to).write_text(str(os.getpid()))
    if sticks:
        threading.Event().wait()
    if ends_with:
        atexit.register(os._exit, ends_with)
    ram = platform.group("ram").add("ram", sp.Memory(size=WINDOW_SIZE))

    def load():
        if cannot_be_loaded:
            raise RuntimeError("this RAM is not to be loaded")
        if says_it_is_loaded_in is not None:
            pathlib.Path(says_it_is_loaded_in).touch()

    return sp.Soc(
        ports={"memory": ram.socket},
        load=load,
        hear=None
        if writes_what_it_hears_to is None
        else pathlib.Path(writes_what_it_hears_to).write_text,
    )


def two_scripts_with_no_link(board):
    """Two SoCs with nothing between them, each a script that says "alone"."""
    for name in ("script", "other"):
        board.soc(name, functools.partial(_a_script_alone, name=name))


def _a_script_alone(platform, *, name):
    def script():
        for byte in b"alone\n":
            yield sp.write(UART_BASE, bytes([byte]))

    place = platform.group(name)
    cpu = place.add("cpu", sp.ScriptedBusMaster(script))
    bus = place.add("bus", sp.Router())
    uart = place.add("uart", sp.Ns16550())
    platform.connect(cpu.socket, bus.target)
    bus.map(uart.socket, base=UART_BASE)
    return sp.Soc(consoles={name: uart})


def two_socs_each_with_an_ear(board, *, directory):
    """The script and the RAM, each with a far end outside the simulation.

    Each SoC's is an `Ear`, on a named pipe in `directory` that is there
    already: "script" and "ram", for the SoC whose it is.
    """
    for name, add in (("script", _the_script), ("ram", _the_ram)):
        pipe = pathlib.Path(directory) / name
        board.soc(name, functools.partial(_with_an_ear, add, pipe))
    board.link("link", "script", "ram", to_b=("window", "memory"))


def _with_an_ear(add, pipe, platform):
    return add(platform)._replace(far_ends=[Ear(pipe)])


class Ear:
    """A far end that is a named pipe: what it hears goes into a file.

    The file is the pipe's name with `.heard` after it.
    """

    def __init__(self, pipe):
        self._pipe = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)
        self._heard = pipe.with_suffix(".heard")

    def fileno(self):
        return self._pipe

    def due_in(self):
        return None

    def service(self):
        self._heard.write_bytes(os.read(self._pipe, 4096))

    def refresh(self):
        pass


def a_scale_up_port_and_a_switch(board):
    """A card's scale-up port, its firmware a script, and 🎭 a switch.

        script ─▶ bus ─┬─▶ uart
                       └─▶ port ══ scale_up ══▶ switch    (another SoC)

    The script trains the link and prints what came of it on its console,
    "script": whether it is up, and which of the switch's ports it is on.
    """
    board.soc("card", _the_card_s_port)
    board.soc("switch", _the_switch)
    to_switch, from_switch = sp.ScaleUpPort.link_ports()
    down, up = sp.ScaleUpSwitch.link_ports(SWITCH_PORT)
    board.link(
        "scale_up",
        "card",
        "switch",
        to_b=(to_switch, up),
        to_a=(down, from_switch),
        extensions="scale_up",
    )


def _the_card_s_port(platform):
    def script():
        yield sp.write32(
            PORT_BASE + scale_up_port.CONTROL, scale_up_port.CONTROL_TRAIN
        )
        status = 0
        while not status & scale_up_port.STATUS_CHANGED:
            yield sp.wait(sp.us(1))
            status = yield sp.read32(PORT_BASE + scale_up_port.STATUS)
        far_end = yield sp.read32(PORT_BASE + scale_up_port.FAR_END)
        up = "up" if status & scale_up_port.STATUS_UP else "down"
        for byte in f"{up} on port {far_end}\n".encode():
            yield sp.write(UART_BASE, bytes([byte]))

    place = platform.group("card")
    cpu = place.add("cpu", sp.ScriptedBusMaster(script))
    bus = place.add("bus", sp.Router())
    uart = place.add("uart", sp.Ns16550())
    memory = place.add("memory", sp.Memory(size=WINDOW_SIZE))
    port = place.add("port", sp.ScaleUpPort())
    platform.connect(cpu.socket, bus.target)
    bus.map(uart.socket, base=UART_BASE)
    bus.map(port.cpu, base=PORT_BASE)
    bus.map(memory.socket, base=MEMORY_BASE)
    platform.connect(port.local, bus.add_input())
    to_switch, from_switch = sp.ScaleUpPort.link_ports()
    return sp.Soc(
        consoles={"script": uart},
        ports={
            to_switch: getattr(port, to_switch),
            from_switch: getattr(port, from_switch),
        },
    )


def _the_switch(platform):
    switch = platform.group("fabric").add(
        "switch", sp.ScaleUpSwitch(port_count=SWITCH_PORT + 1)
    )
    # Nothing manages it: its links train all the same.
    down, up = sp.ScaleUpSwitch.link_ports(SWITCH_PORT)
    return sp.Soc(ports={down: getattr(switch, down), up: getattr(switch, up)})


def the_host_and_its_ssds(
    board, *, ssds, blocks, host_image, ssd_image, processes_to=None
):
    """The host and `ssds` SSDs, each with its firmware, on PCIe links.

        host ─▶ root complex ═╦═ pcie ══ endpoint ─▶ ssd      (another SoC)
                              ╚═ pcie1 ═ endpoint ─▶ ssd1     (and another)

    It is `host(drives=ssds, drive=add_ssd)` as `1 + ssds` SoCs, each SSD
    device 0, 1 and so on of the host's bus. The host's console is "host",
    and each SSD's is named as its SoC is: "ssd", then "ssd1" and so on.
    The board lists the host, then the SSDs from the last device to the
    first: so device 0, the drive the host's firmware uses, is last, and on
    fewer cores than SoCs it is the one across a process bridge.
    With `processes_to`, a directory, each SoC writes the id of the process
    it is built in to a file there named as the SoC is.
    """
    board.soc(
        "host",
        functools.partial(
            _the_host,
            ssds=ssds,
            blocks=blocks,
            image=host_image,
            processes_to=processes_to,
        ),
    )
    for device in reversed(range(ssds)):
        name = f"ssd{device or ''}"
        board.soc(
            name,
            functools.partial(
                _an_ssd,
                name=name,
                blocks=blocks,
                image=ssd_image,
                processes_to=processes_to,
            ),
        )
        pcie_link(board, f"pcie{device or ''}", "host", name, device=device)


def _the_host(platform, *, ssds, blocks, image, processes_to):
    _say_where("host", processes_to)
    board = host(
        platform=platform,
        drive_blocks=blocks,
        drives=ssds,
        drive=add_drive_on_another_soc,
    )
    return sp.Soc(
        consoles={"host": board.uart},
        ports=root_complex_ports(board.drive.root_complex),
        load=lambda: platform.load_elf(image, via=board.cpu.socket),
    )


def _an_ssd(platform, *, name, blocks, image, processes_to):
    _say_where(name, processes_to)
    ssd = add_ssd_behind_an_endpoint(
        platform, blocks=blocks, group=platform.group(name)
    )
    return sp.Soc(
        consoles={name: ssd.cpu_kit.uart},
        ports=endpoint_ports(ssd.endpoint),
        load=lambda: platform.load_elf(image, via=ssd.cpu.socket),
    )


def _say_where(soc, processes_to):
    """Write this process's id to a file named for `soc`, if asked to."""
    if processes_to is not None:
        (pathlib.Path(processes_to) / soc).write_text(str(os.getpid()))


def a_scripted_host_and_a_card(board, *, processes_to=None):
    """A scripted host, and an accelerator card beneath a root port of its.

        host ─▶ root complex ══ root port ══ pcie ══ endpoint ─▶ card

    The card has 🎭 the Python stand-in for its firmware. The host's script
    says on its console, "host", a line for each function its scan finds
    ("found 01:00.0 120000", the bus, device and function then the class),
    then brings the card up and has it run a ReLU on `RELU_INPUT` ("relu"
    and the output's bytes in hex), and then "done". With `processes_to`,
    a directory, each SoC writes the id of the process it is built in to a
    file there named as the SoC is.
    """
    board.soc(
        "host", functools.partial(_the_scripted_host, processes_to=processes_to)
    )
    board.soc("card", functools.partial(_the_card, processes_to=processes_to))
    pcie_link(board, "pcie", "host", "card")


def _the_scripted_host(platform, *, processes_to):
    _say_where("host", processes_to)

    def say(line):
        for byte in f"{line}\n".encode():
            yield sp.write(UART_BASE, bytes([byte]))

    def script():
        found = yield from sp.PcieHost(ecam=ROOT_PORTS_ECAM_BASE).scan()
        for function in found:
            yield from say(f"found {function} {function.class_code:06x}")
        card = yield from bring_up_the_card()
        program = Program()
        x = program.input(len(RELU_INPUT))
        program.step(tensor_operations.RELU, [x], x)
        program.output(x)
        handle = yield from card.load(program.image())
        output = yield from card.run(handle, RELU_INPUT, len(RELU_INPUT))
        yield from say(f"relu {output.hex()}")
        yield from say("done")

    scripted = add_scripted_host(
        platform, script, group=platform.group("host"), root_ports=True
    )
    uart = platform.group("host").add("uart", sp.Ns16550())
    scripted.bus.map(uart.socket, base=UART_BASE)
    return sp.Soc(
        consoles={"host": uart},
        ports=root_complex_ports(scripted.root_complex),
    )


def _the_card(platform, *, processes_to):
    _say_where("card", processes_to)
    card = add_accelerator_behind_an_endpoint(
        platform,
        group=platform.group("card"),
        firmware=scripted_firmware().script,
    )
    return sp.Soc(ports=endpoint_ports(card.endpoint))


def three_cards_in_an_l(board):
    """A scripted host and three cards in an L, with no switch between them.

        host ══ pcie  ══ a ─ port 1 ══ row ══ port 1 ─ b
             ══ pcie1 ══ b ─ port 2 ══ column ══ port 1 ─ c
             ══ pcie2 ══ c

    Each card has 🎭 the Python stand-in for its firmware. The host's
    script has a's program read, write and add to c's memory, forwarded by
    b (`forwarding.py`), and says on its console, "host", what came of it:
    "sum" and a's output, "landed" and the floats a wrote, "counter" and
    the word a added to, a line each, and then "done".
    """
    board.soc("host", _the_l_s_host)
    for number, name in enumerate(forwarding.CARDS):
        board.soc(name, functools.partial(_a_card_in_the_l, number=number))
        pcie_link(board, f"pcie{number or ''}", "host", name, device=number)
    neighbours_link(board, "row", *forwarding.ROW)
    neighbours_link(board, "column", *forwarding.COLUMN)


def _the_l_s_host(platform):
    def say(line):
        for byte in f"{line}\n".encode():
            yield sp.write(UART_BASE, bytes([byte]))

    def script():
        cards = yield from bring_up_the_cards()
        yield from forwarding.bring_up_the_l(cards)
        came_of_it = yield from forwarding.a_reaches_c(cards)
        yield from say(f"sum {came_of_it.total}")
        yield from say(f"landed {came_of_it.landed}")
        yield from say(f"counter {came_of_it.counter}")
        yield from say("done")

    group = platform.group("host")
    scripted = add_scripted_host(
        platform,
        script,
        group=group,
        root_ports=True,
        devices=len(forwarding.CARDS),
    )
    uart = group.add("uart", sp.Ns16550())
    scripted.bus.map(uart.socket, base=UART_BASE)
    return sp.Soc(
        consoles={"host": uart}, ports=root_complex_ports(scripted.root_complex)
    )


def _a_card_in_the_l(platform, *, number):
    card = add_accelerator_behind_an_endpoint(
        platform,
        group=platform.group(forwarding.CARDS[number]),
        firmware=scripted_firmware().script,
        serial_number=number,
        neighbours=forwarding.NEIGHBOURS,
    )
    return sp.Soc(
        ports={
            **endpoint_ports(card.endpoint),
            **forwarder_ports(card.forwarder),
        }
    )
