"""The first token of a causal LM, from vLLM's offline engine on the CPU."""

import sys
import time

t0 = time.monotonic()
from vllm import LLM, SamplingParams  # noqa: E402

t1 = time.monotonic()
llm = LLM(
    model=sys.argv[1], dtype="float32", max_model_len=256, enforce_eager=True
)
t2 = time.monotonic()
out = llm.generate(
    ["The puppet show begins"], SamplingParams(max_tokens=1, temperature=0)
)
t3 = time.monotonic()
print("next", repr(out[0].outputs[0].text))
print(
    f"import {t1 - t0:.1f} s, engine {t2 - t1:.1f} s, "
    f"first token {t3 - t2:.1f} s (guest clock)"
)
