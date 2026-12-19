"""🧵 A tiny Llama of SmolLM2's shape, compiled for a card.

`socpuppet.llama.tiny` is a language model built by transformers from a
config of small sizes, its weights from a seed. Compiled for a card
(`socpuppet.torch_backend.capture`) and run on 🎭 a card in numpy
(numpy_card.py), it must answer a prompt with the tokens PyTorch gives
on the CPU, greedily. The largest difference between the card's logits
and PyTorch's goes into the test report.
"""

import pytest

torch = pytest.importorskip(
    "torch",
    reason="🧵 PyTorch is not installed: `uv sync --group pytorch` brings it",
)

import numpy_card  # noqa: E402
from socpuppet import llama  # noqa: E402
from socpuppet.torch_backend import capture  # noqa: E402

pytestmark = pytest.mark.usefixtures("fresh_dynamo")


@pytest.mark.long
class TestTheTinyModelOnACard:
    def test_answers_the_prompt_with_pytorchs_tokens(self, record_property):
        model = llama.tiny()
        lowered = capture(model, context())
        differences = []

        def on_the_card(tokens):
            output = numpy_card.run(
                lowered.program.image(), lowered.input_bytes([tokens])
            )
            logits = lowered.output_tensor(output)
            with torch.no_grad():
                expected = model(tokens).logits
            differences.append(float((logits - expected).abs().max()))
            return logits

        answer = llama.answer(on_the_card, prompt(), llama.TOKENS)

        record_property(
            "report",
            f"🧦 the tiny Llama on a card in numpy: tokens {answer}, logits "
            f"within {max(differences):.2g} of PyTorch's",
        )
        assert answer == pytorchs_answer(model)


def pytorchs_answer(model):
    """The tokens PyTorch's own greedy search answers the prompt with."""
    with torch.no_grad():
        made = model.generate(
            torch.tensor([prompt()]),
            max_new_tokens=llama.TOKENS,
            min_new_tokens=llama.TOKENS,
            do_sample=False,
        )
    return made[0, len(prompt()) :].tolist()


def prompt():
    """The prompt, as the tiny model's tokens."""
    return llama.encode(llama.PROMPT)


def context():
    """A context of the length the model is compiled for: its shape."""
    return torch.zeros(1, llama.CONTEXT, dtype=torch.long)
