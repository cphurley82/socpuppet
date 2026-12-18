"""A piece of memory handed out in pieces, and taken back.

The 🎭 stand-ins that keep things in a memory of their own use it: the
accelerator card's firmware for its programs, and the host's runtime for
its rings and buffers. It is first fit, the simplest way there is: a
piece goes in the first gap it fits.
"""

from __future__ import annotations

#: Where each piece starts: at a multiple of this, so that a tensor of
#: floats in it is aligned however it is read.
_ALIGNMENT = 16


class Arena:
    """`size` bytes from `base`, handed out in pieces."""

    def __init__(self, base: int, size: int) -> None:
        self.base = base
        self.size = size
        #: Each piece handed out, by where it starts: how long it is.
        self._allocated: dict[int, int] = {}

    @property
    def free(self) -> int:
        """How many bytes are not handed out."""
        return self.size - sum(self._allocated.values())

    def allocate(self, length: int) -> int | None:
        """Hand out `length` bytes. Returns where, or None if no gap fits."""
        length = -(-max(length, 1) // _ALIGNMENT) * _ALIGNMENT
        at = self.base
        for start in sorted(self._allocated):
            if start - at >= length:
                break
            at = start + self._allocated[start]
        if at + length > self.base + self.size:
            return None
        self._allocated[at] = length
        return at

    def release(self, at: int) -> None:
        """Take back the piece that starts at `at`."""
        del self._allocated[at]

    def release_everything(self) -> None:
        """Take back every piece."""
        self._allocated.clear()
