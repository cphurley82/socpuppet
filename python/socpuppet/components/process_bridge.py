"""🧵 One end of a process bridge, for a platform in a process of its own."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, override

from socpuppet.components.base import (
    Component,
    PortSpec,
    initiator,
    not_a_parameter,
    target,
    wire_in,
    wire_out,
)
from socpuppet.placed import PlacedProcessBridgeEnd

if TYPE_CHECKING:
    from socpuppet.platform import Platform

#: What a process bridge carries beyond address and bytes, by the link it
#: stands in for: nothing more, a PCIe link's extensions, or a scale-up
#: link's.
type BridgeExtensions = Literal["none", "pcie", "scale_up"]

#: The number the simulator knows each by.
_EXTENSIONS_NUMBER: dict[BridgeExtensions, int] = {
    "none": 0,
    "pcie": 1,
    "scale_up": 2,
}


class ProcessBridgeEnd(Component):
    """One end of a process bridge: what joins two SoCs in two processes.

    An access made at `target` is made at the far end's `initiator`, in the
    other process, at the same address and with the same data, and its
    response comes back; each of `wire_in0`, `wire_in1` ... is the far
    end's `wire_out` of the same number. Run a platform with ends in it
    with `Platform.run_free()`. See docs/models/process-bridge.md.

    What carries its messages is one of two pipes. `socket` is the number
    of a connected local stream socket, whose other end the far end holds:
    the end takes it, and closes it when done. Or `handed_pipe` is the
    number a SIL Kit pipe was handed over by
    (`socpuppet.silkit.Participant.hand_over_pipe_to`), in a build with SIL
    Kit. `extensions` names the link whose extensions it carries, and is the
    same at both ends: `"none"`, `"pcie"` for a bridge in a PCIe link's
    place, or `"scale_up"` for one in a scale-up link's. `wires` is how many
    wires it has each way.
    """

    implementation = "process_bridge_end"

    socket: int | None = None
    handed_pipe: int | None = None
    extensions: BridgeExtensions = not_a_parameter("none")
    wires: int = 0

    def __post_init__(self) -> None:
        if (self.socket is None) == (self.handed_pipe is None):
            raise ValueError(
                "A process bridge end has one pipe: give it a socket= or a "
                "handed_pipe=, and not both."
            )

    @property
    @override
    def parameters(self) -> dict[str, int]:
        # The simulator takes numbers, so the link goes as one, and the pipe
        # not given is left out.
        given = {
            name: value
            for name, value in super().parameters.items()
            if value is not None
        }
        return {**given, "extensions": _EXTENSIONS_NUMBER[self.extensions]}

    @override
    def place(self, platform: Platform, path: str) -> PlacedProcessBridgeEnd:
        return PlacedProcessBridgeEnd(platform, path, self)

    @property
    def port_specs(self) -> tuple[PortSpec, ...]:
        """The two buses, then each wire in, then each wire out."""
        return (
            target("target", required=False),
            initiator("initiator", required=False),
            *(wire_in(f"wire_in{index}") for index in range(self.wires)),
            *(
                wire_out(f"wire_out{index}", required=False)
                for index in range(self.wires)
            ),
        )
