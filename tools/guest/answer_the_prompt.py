"""🐧 A program in the QEMU guest that has the blade answer M45's prompt.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound each card. It brings the blade up as
bring_up_the_blade.py does: the cards through their driver, the switch's
management function through sysfs, the fabric made by the fabric manager.
Then it has the cards answer the prompt of M45's small transformer
(socpuppet.transformer), which is numpy's, in each of the ways a model
is split, and says the tokens each gave:

    guest: tokens tensor parallel: <letters>
    guest: tokens pipeline parallel: <letters>
    guest: tokens one card: <letters>

🎓 They are the letters the model answers with wherever it runs: the
blade's own host gives them in the simulation (test_blade.py) and this
machine's Python does (test_blade_from_this_machine.py). The program is
the host's code, as `socpuppet.transformer.answer` has it, carried out
by `UserSpaceHost` as the blade's driver stack carries it out.
"""

from bring_up_the_blade import the_blade_brought_up

from socpuppet import transformer
from socpuppet.accelerator_host import Card
from socpuppet.accelerator_program import Program
from socpuppet.user_space import UserSpaceHost


def main() -> None:
    """Bring up the blade, answer the prompt each way, say the tokens."""
    host = UserSpaceHost()
    model = transformer.Transformer()
    with the_blade_brought_up(host) as (cards, ids):

        def say(how: str, on: list[Card], programs: list[Program]) -> None:
            tokens = host.carry_out(
                transformer.answer(
                    on,
                    programs,
                    transformer.encode(transformer.PROMPT),
                    transformer.TOKENS,
                )
            )
            print(
                f"guest: tokens {how}: {transformer.decode(tokens)}", flush=True
            )

        for split in transformer.SPLITS:
            say(split, cards, transformer.programs(split, model, ids))
        say("one card", cards[:1], [model.one_card()])


if __name__ == "__main__":
    main()
