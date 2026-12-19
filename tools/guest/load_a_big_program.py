"""🐧 A program in the QEMU guest that loads a big program into a card.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound the card, as accel0. It loads a
program that carries 32 MiB of weights through the driver
(socpuppet.accel), runs it, and says whether the card's answer is right:

    guest: a program of 32 MiB on accel0 by its driver: right

🎓 The card reads a program in one DMA, from one stretch of the host's
memory, and the kernel's page allocator hands out at most 4 MiB in one
piece. So the driver's buffers come from the contiguous memory allocator
(CMA), which the guest's kernel sets aside at boot: a model's weights are
far bigger than 4 MiB.
"""

import struct

from socpuppet import tensor_operations
from socpuppet.accel import open_card
from socpuppet.accelerator_program import Program
from socpuppet.user_space import UserSpaceHost

DEVICE = "/dev/accel/accel0"
MIB = 1024 * 1024
#: How big the program's weights are, and how many floats its input has.
WEIGHTS = 32 * MIB
FLOATS = 4


def big_program() -> Program:
    """A program that adds the last of its weights to its input.

    Its weights are each 2.0 but the last four, which are 5.0: so a
    program cut short on its way to the card answers wrong.
    """
    program = Program()
    x = program.input(FLOATS * 4)
    weights = program.constant(
        struct.pack("<f", 2.0) * (WEIGHTS // 4 - FLOATS)
        + struct.pack(f"<{FLOATS}f", *[5.0] * FLOATS)
    )
    total = program.scratch(FLOATS * 4)
    program.step(
        tensor_operations.ADD,
        [x, program.part(weights, WEIGHTS - FLOATS * 4, FLOATS * 4)],
        total,
        parameters=(1, FLOATS),
    )
    program.output(total)
    return program


def main() -> None:
    """Load the big program, run it, and say how it went."""
    host = UserSpaceHost()
    card = open_card(DEVICE)
    try:
        program = big_program()
        handle = host.carry_out(card.load(program.image()))
        answer = host.carry_out(
            card.run(
                handle,
                struct.pack(f"<{FLOATS}f", 1, 2, 3, 4),
                program.output_length,
            )
        )
        right = struct.pack(f"<{FLOATS}f", 6, 7, 8, 9)
        verdict = "right" if answer == right else "wrong"
    finally:
        host.carry_out(card.close())
    print(
        f"guest: a program of {WEIGHTS // MIB} MiB on accel0 by its driver: "
        f"{verdict}",
        flush=True,
    )


if __name__ == "__main__":
    main()
