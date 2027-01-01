"""🧵 Where Triton keeps what it compiles for plain vLLM on the CPU.

Triton, the compiler of vLLM's kernels (the loops it runs over tensors),
keeps each one it has compiled as a shared library. For the CPU, each has
the path of the Triton that compiled it written in, so a kernel that one
checkout of socpuppet compiled fails to load once that checkout is gone.
Each checkout's tests keep their own, then, under build/.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from vllm_serving import its_environment

KEPT_IN = Path(__file__).parents[2] / "build" / "triton-cache"


def test_the_vllm_tests_keep_tritons_kernels_in_their_own_checkout():
    assert its_environment({})["TRITON_CACHE_DIR"] == str(KEPT_IN)


def test_triton_keeps_its_kernels_where_it_is_told():
    pytest.importorskip(
        "triton",
        reason="🧵 Triton is not installed: `uv sync --group vllm` brings it",
        exc_type=ImportError,
    )

    asked = subprocess.run(
        [
            sys.executable,
            "-c",
            "from triton import knobs; print(knobs.cache.dir)",
        ],
        env=its_environment({}),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert asked.stdout.strip() == str(KEPT_IN)
