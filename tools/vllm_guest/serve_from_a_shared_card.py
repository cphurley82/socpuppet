"""🐧 A program in the vLLM guest: two vLLMs share a card, and it is reset.

    python3 /program MODEL --prompt "The puppet show begins" --tokens 8

The guest's init (tools/vllm_guest/init) runs it as it runs
serve_a_prompt.py, whose operator brings the fabric of the blade's four cards
up and tends it here too. The cards have two engines each, and a data channel
for each of three: the operator, and a worker of each vLLM. Card 0 is the one
that is shared, in four scenes:

1. **No engine to have.** Another program has both engines of card 0
   (hold_the_engines.py), and vLLM is started. It ends as it starts, and what
   it wrote says why, the card's refusal among it.
2. **Two vLLMs.** That program goes. One vLLM, spam, has the model split
   across the four cards, and another, eggs, has it whole on card 0. Both are
   asked the prompt at once, and each has an engine of card 0 of its own.
3. **A reset under both.** They are asked again, and card 0 is reset once
   spam's cards are at work. The operator and both vLLMs' workers mend it.
4. **A reset with one of them idle.** Card 0 is reset again, and spam alone is
   asked: it is answered though eggs, which has nothing to do, has not seen to
   its part yet. Then eggs is asked.

What each vLLM answers is a line of JSON, and whose it is comes before it:

    guest: another program has the 2 engines of card 0
    guest: vLLM ended 1 as it started
    guest: spam: {"prompt": [1, 450, ...], "tokens": [29889, 739, ...], ...
    guest: eggs: {"prompt": [1, 450, ...], "tokens": [29889, 739, ...], ...
    guest: fault: card 0 is reset, with both of them asked
"""

import argparse
import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

from serve_a_prompt import FIRST_ID, PATIENCE, RECORD, a_card_is_reset, say
from socpuppet_vllm import cards
from socpuppet_vllm.accel import devices, the_fabric_up
from socpuppet_vllm.conversation import Conversation

#: The card both vLLMs have: a vLLM of one rank has the first.
SHARED = 0


@contextlib.contextmanager
def another_program_has_its_engines() -> Iterator[None]:
    """Within it, no engine of card `SHARED` is idle."""
    with subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("hold_the_engines.py")),
            str(SHARED),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as program:
        assert program.stdout is not None, "It was asked for."
        held = program.stdout.readline().strip()
        if held:
            say(f"another program {held}")
            yield
        program.communicate()
    if program.returncode:
        raise RuntimeError(
            f"The program that was to have card {SHARED}'s engines failed. "
            "What it said of it is above."
        )


def main(arguments: Sequence[str]) -> None:
    """Play the four scenes, as the module's docstring says."""
    parser = argparse.ArgumentParser(prog="serve_from_a_shared_card.py")
    parser.add_argument("--prompt", required=True)
    given, for_vllm = parser.parse_known_args(arguments)
    told = {
        **os.environ,
        cards.WHERE: f"accel:{RECORD}",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
    }
    ids = [FIRST_ID + rank for rank in range(len(devices()))]
    RECORD.mkdir(parents=True, exist_ok=True)
    with the_fabric_up(RECORD, ids) as fabric, fabric.tended(say):
        with another_program_has_its_engines():
            say(
                f"vLLM ended {Conversation(for_vllm, told).end()} as it started"
            )

        across_the_cards = [*for_vllm, "--tensor-parallel", str(len(ids))]
        with (
            Conversation(across_the_cards, told) as spam,
            Conversation(for_vllm, told) as eggs,
        ):
            vllms = {"spam": spam, "eggs": eggs}

            def ask(*names: str) -> None:
                for name in names:
                    vllms[name].ask(given.prompt)

            def tell_the_answers_of(*names: str) -> None:
                for name in names:
                    say(f"{name}: {json.dumps(vllms[name].answer())}")

            ask("spam", "eggs")
            tell_the_answers_of("spam", "eggs")

            ask("spam", "eggs")
            # 💡 Only spam's cards send each other anything.
            fabric.wait_for_traffic(timeout=PATIENCE)
            a_card_is_reset(SHARED, "with both of them asked")
            tell_the_answers_of("spam", "eggs")

            a_card_is_reset(SHARED, "and spam alone is asked")
            for name in ("spam", "eggs"):
                ask(name)
                tell_the_answers_of(name)


if __name__ == "__main__":
    main(sys.argv[1:])
