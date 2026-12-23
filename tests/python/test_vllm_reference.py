"""🧵 The reference: plain vLLM serving each model on this machine's CPU.

What vLLM answers the prompt with here, greedily, with no plugin of
socpuppet's, is the answer the cards must give through it
(`vllm_serving.REFERENCE`, of stories42M, and
`vllm_serving.SMOL_LLAMA_220M_REFERENCE`). Each model is fetched into
build/ the first time (`socpuppet.stories.fetch_stories42m`,
`socpuppet.llama.fetch_smol_llama_220m`).
"""

import pytest

pytest.importorskip(
    "vllm",
    reason="🧵 vLLM is not installed: `uv sync --group vllm` brings it",
    exc_type=ImportError,
)

from socpuppet import llama, stories
from vllm_serving import (
    PROMPT,
    REFERENCE,
    SMOL_LLAMA_220M,
    SMOL_LLAMA_220M_REFERENCE,
    STORIES42M,
    generate_on_the_cpu,
)

pytestmark = pytest.mark.long


@pytest.mark.parametrize(
    ("fetch", "into", "reference"),
    [
        pytest.param(
            stories.fetch_stories42m, STORIES42M, REFERENCE, id="stories42M"
        ),
        pytest.param(
            llama.fetch_smol_llama_220m,
            SMOL_LLAMA_220M,
            SMOL_LLAMA_220M_REFERENCE,
            id="smol_llama-220M-GQA",
        ),
    ],
)
def test_plain_vllm_on_the_cpu_answers_with_the_reference(
    fetch, into, reference, record_property
):
    model = fetch(into)

    answered = generate_on_the_cpu(model)

    record_property(
        "report",
        f"🧵 plain vLLM on the CPU, {model.name}: {PROMPT!r} "
        f"{answered['prompt']} → {answered['tokens']} {answered['text']!r}, "
        f"the engine started in {answered['started']:.1f} s and answered in "
        f"{answered['answered']:.2f} s",
    )
    assert answered["tokens"] == reference
