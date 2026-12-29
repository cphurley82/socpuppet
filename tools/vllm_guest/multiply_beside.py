"""🐧 A program in the vLLM guest that uses a card beside vLLM's worker.

    python3 /program/multiply_beside.py 1

It opens the card of that number, and so has a data channel of its own there
(docs/models/card-linux-driver.md#several-users-of-one-card), and has the card
multiply two small matrices over and over until its standard input ends. It
knows nothing of vLLM, whose worker has another channel of the card, nor of the
scale-up link, which its program does not use. serve_a_prompt.py starts it, and
says on the guest's console the two lines it prints:

    multiplies on card 1
    on card 1, 214 of 214 multiplies were right
"""

import select
import sys

import numpy as np
from socpuppet_vllm.accel import devices

from socpuppet.accel import open_card
from socpuppet.accelerator_program import Program
from socpuppet.tensor_operations import MATMUL
from socpuppet.user_space import UserSpaceHost

#: Seconds between a run and the next: a card shared fairly, not a race.
_A_MOMENT = 0.002


def main(card_number: int) -> None:
    """Multiply on card `card_number` until standard input ends."""
    x = np.arange(6, dtype="<f4").reshape(2, 3)
    w = np.arange(12, dtype="<f4").reshape(3, 4)
    program = Program()
    given = program.input(x.nbytes)
    product = program.scratch((x @ w).nbytes)
    program.step(
        MATMUL, [given, program.constant(w)], product, parameters=(2, 3, 4)
    )
    program.output(product)

    host = UserSpaceHost()
    card = open_card(devices()[card_number])
    try:
        handle = host.carry_out(card.load(program.image()))
        print(f"multiplies on card {card_number}", flush=True)
        runs = right = 0
        while not select.select([sys.stdin], [], [], _A_MOMENT)[0]:
            output = host.carry_out(
                card.run(handle, x.tobytes(), program.output_length)
            )
            runs += 1
            right += output == (x @ w).tobytes()
    finally:
        host.carry_out(card.close())
    print(
        f"on card {card_number}, {right} of {runs} multiplies were right",
        flush=True,
    )


if __name__ == "__main__":
    main(int(sys.argv[1]))
