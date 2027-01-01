"""🐧 A program in the vLLM guest that has every engine of a card, for now.

    python3 /program/hold_the_engines.py 0

It opens the card of that number, and until the card has no idle engine left,
loads a program that adds two numbers and has it activated, so each engine is
its own (docs/models/card-linux-driver.md#an-engine-of-ones-own). It runs
nothing, and keeps them until its standard input ends.
serve_from_a_shared_card.py starts it before vLLM, and says on the guest's
console the line it prints:

    has the 2 engines of card 0
"""

import sys

from socpuppet_vllm.accel import devices

from socpuppet.accel import open_card
from socpuppet.accelerator_program import Program
from socpuppet.tensor_operations import ADD
from socpuppet.user_space import UserSpaceHost


def main(card_number: int) -> None:
    """Hold card `card_number`'s engines until standard input ends."""
    program = Program()
    given = program.input(4)
    total = program.scratch(4)
    program.step(ADD, [given, given], total, parameters=(1, 1))
    program.output(total)

    host = UserSpaceHost()
    card = open_card(devices()[card_number])
    try:
        held = 0
        while host.carry_out(card.identify()).idle_engines:
            handle = host.carry_out(card.load(program.image()))
            host.carry_out(card.activate(handle))
            held += 1
        print(f"has the {held} engines of card {card_number}", flush=True)
        sys.stdin.read()
    finally:
        host.carry_out(card.close())


if __name__ == "__main__":
    main(int(sys.argv[1]))
