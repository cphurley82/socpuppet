"""🧵 The reference: plain vLLM serving stories42M on this machine's CPU.

What vLLM answers the prompt with here, greedily, with no plugin of
socpuppet's, is the answer the cards must give through it
(`vllm_serving.REFERENCE`). stories42M is fetched into build/ the first
time (`socpuppet.stories.fetch_stories42m`).
"""

import pytest

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

from socpuppet import stories
from vllm_serving import PROMPT, REFERENCE, STORIES42M, generate_on_the_cpu

pytestmark = pytest.mark.long


def test_plain_vllm_on_the_cpu_answers_with_the_reference(record_property):
    model = stories.fetch_stories42m(STORIES42M)

    answered = generate_on_the_cpu(model)

    record_property(
        "report",
        f"🧵 plain vLLM on the CPU: {PROMPT!r} {answered['prompt']} → "
        f"{answered['tokens']} {answered['text']!r}, the engine started in "
        f"{answered['started']:.1f} s and answered in "
        f"{answered['answered']:.2f} s",
    )
    assert answered["tokens"] == REFERENCE
