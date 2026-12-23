"""🧵 A fabric's registers, with a count of how often a manager reads them."""


class CountingReads:
    """`registers`, a `socpuppet.fabric_manager.FabricRegisters`, passed on
    to, with a count of the `reads` of them."""

    def __init__(self, registers):
        self._registers = registers
        self.reads = 0

    def read(self, register):
        self.reads += 1
        return self._registers.read(register)

    def write(self, register, value):
        return self._registers.write(register, value)
