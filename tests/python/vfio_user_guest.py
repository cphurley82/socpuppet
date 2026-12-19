"""🎭 The tests' guest: a thread in QEMU's place, beside the pumped platform.

QEMU's `vfio-user-pci` device is the client a real run has. The tests play
its part with socpuppet's own client (`socpuppet.vfio_user`), from a thread
of their own while the platform is pumped in pytest's, so that they run
without QEMU and with nothing hidden between the test and the protocol.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Sequence

import pytest

from socpuppet.platform import Platform
from socpuppet.pump import PumpedFarEnd, pump


def as_the_guest[Result](
    platform: Platform,
    far_ends: Sequence[PumpedFarEnd],
    guest: Callable[[], Result],
    *,
    patience: float,
) -> Result:
    """Run `guest` in a thread, as the guest, while `platform` is pumped.

    Returns what it returns, or raises what it raised. A guest that has
    not finished after `patience` seconds on the wall fails the test.
    """
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            outcome["result"] = guest()
        except BaseException as error:  # noqa: BLE001: raised again below
            outcome["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    started = time.monotonic()
    pump(
        platform,
        far_ends=far_ends,
        until=lambda: (
            not thread.is_alive() or time.monotonic() - started > patience
        ),
    )
    if thread.is_alive():
        pytest.fail(f"The guest was still waiting after {patience} s.")
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome["result"]  # type: ignore[return-value]


def memory_to_share(size: int) -> int:
    """A descriptor of `size` bytes of memory, to share as a guest's."""
    memory = os.memfd_create("guest", 0)
    os.ftruncate(memory, size)
    return memory
