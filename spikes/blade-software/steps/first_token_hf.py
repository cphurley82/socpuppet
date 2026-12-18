"""The first token of a causal LM, with PyTorch and transformers alone."""

import sys
import time

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

t0 = time.monotonic()
tokenizer = AutoTokenizer.from_pretrained(sys.argv[1])
model = AutoModelForCausalLM.from_pretrained(sys.argv[1], dtype=torch.float32)
t1 = time.monotonic()
ids = tokenizer("The puppet show begins", return_tensors="pt").input_ids
with torch.inference_mode():
    out = model.generate(ids, max_new_tokens=1, do_sample=False)
t2 = time.monotonic()
print("prompt tokens", ids.shape[1], "next", repr(tokenizer.decode(out[0, -1])))
print(f"load {t1 - t0:.1f} s, first token {t2 - t1:.1f} s (guest clock)")
