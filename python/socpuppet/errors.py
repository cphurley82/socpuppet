"""The exceptions socpuppet raises."""


class ExpectationFailed(AssertionError):
    """A script expected one value in memory and read another."""


class AcceleratorError(RuntimeError):
    """The accelerator card answered a request with a status other than OK.

    `status` is the status, one of `socpuppet.regs.accelerator_response`'s
    `STATUS_*`, and `detail` the response's `DETAIL` word: more about the
    failure.
    """

    def __init__(self, message: str, *, status: int, detail: int) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


class BusError(RuntimeError):
    """A script's read or write was refused by the bus.

    Nothing is mapped at the address, or the target would not take an
    access of that size.
    """


class NvmeError(RuntimeError):
    """An NVMe controller did not do what the host's driver asked."""


class PcieError(RuntimeError):
    """A PCIe device does not have what the host's PCI code needs of it."""


class VirtioError(RuntimeError):
    """A virtio device did not do what its driver expected of it."""


class SlirpUnavailable(RuntimeError):
    """libslirp, which plugs a card into this machine's network, is missing."""
