"""🧵 A language model's greedy answer, on the cards and on PyTorch's CPU.

What the tests of `socpuppet.torch_backend` compare: the tokens a model
compiled for the cards answers a prompt with, against those PyTorch's
own greedy search gives, and how far the cards' logits were from
PyTorch's along the way.
"""

import torch

from socpuppet import llama


def answered(model, prompt, logits_of):
    """What `logits_of` answers `prompt` with, and how far each run's
    logits were from `model`'s own on PyTorch's CPU."""
    differences = []

    def checked(tokens):
        logits = logits_of(tokens)
        with torch.no_grad():
            expected = model(tokens).logits
        differences.append(float((logits - expected).abs().max()))
        return logits

    return llama.answer(checked, prompt, llama.TOKENS), differences


def pytorchs_answer(model, prompt):
    """The tokens PyTorch's own greedy search answers `prompt` with."""
    with torch.no_grad():
        made = model.generate(
            torch.tensor([prompt]),
            max_new_tokens=llama.TOKENS,
            min_new_tokens=llama.TOKENS,
            do_sample=False,
        )
    return made[0, len(prompt) :].tolist()


def context():
    """A context of the length the model is compiled for: its shape."""
    return torch.zeros(1, llama.CONTEXT, dtype=torch.long)
