"""🐧 A program in the QEMU guest that drives each accelerator card.

The guest's init (tools/guest/init) runs it, as root, once Linux has found
the cards on its PCI bus, with socpuppet's Python package beside it and no
simulator: the cards are in the simulation, on the far side of each
card's sp.VfioUserHost. For each card it takes the card's function from
Linux through VFIO, in its no-IOMMU mode, and a huge page of memory for the
card's DMA (socpuppet.vfio). With the runtime's Card, its steps carried out
by socpuppet.user_space.UserSpaceHost, it loads a program into the card,
runs a job, and says on the console whether the card's answer is the right
one, and how many times the card's interrupt came:

    guest: job on 0000:00:01.0: right; interrupts 2

The job is a matrix multiply with an answer worked out by hand, so the
guest needs no numpy to check it.
"""

import struct
from pathlib import Path

from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator_card import DEVICE_ID, VENDOR_ID
from socpuppet.tensor_operations import MATMUL
from socpuppet.user_space import UserSpaceHost
from socpuppet.vfio import HugePage, VfioFunction

#: Where Linux lists every PCI function it found.
DEVICES = Path("/sys/bus/pci/devices")


def floats(*values: float) -> bytes:
    """`values` as the card keeps them: little-endian 32-bit floats."""
    return struct.pack(f"<{len(values)}f", *values)


#: The 2 by 3 matrix X times the 3 by 2 matrix W is Y.
X = floats(1, 0, 2, 0, 1, 1)
W = floats(1, 2, 3, 4, 5, 6)
Y = floats(11, 14, 8, 10)


def matrices() -> Program:
    """The program the card runs: its input times W."""
    program = Program()
    x = program.input(len(X))
    y = program.scratch(len(Y))
    program.step(MATMUL, [x, program.constant(W)], y, parameters=(2, 3, 2))
    program.output(y)
    return program


def cards() -> list[str]:
    """Each card's PCI address, as Linux names it."""
    return [
        device.name
        for device in sorted(DEVICES.iterdir())
        if int((device / "vendor").read_text(), 16) == VENDOR_ID
        and int((device / "device").read_text(), 16) == DEVICE_ID
    ]


def job_on(address: str) -> tuple[bytes, int]:
    """Run the job on the card at `address`.

    Returns its answer, and how many times its interrupt came.
    """
    with VfioFunction(address) as function, HugePage() as memory:
        host = UserSpaceHost(memory)
        card = host.open_card(function, memory_size=len(memory.view))
        handle = host.carry_out(card.load(matrices().image()))
        answer = host.carry_out(card.run(handle, X, len(Y)))
        host.carry_out(card.close())
        return answer, function.interrupts()


def main() -> None:
    """Run the job on every card, and say how each went."""
    for address in cards():
        answer, interrupts = job_on(address)
        verdict = (
            "right"
            if answer == Y
            else f"wrong, {struct.unpack(f'<{len(answer) // 4}f', answer)}"
        )
        print(
            f"guest: job on {address}: {verdict}; interrupts {interrupts}",
            flush=True,
        )


if __name__ == "__main__":
    main()
