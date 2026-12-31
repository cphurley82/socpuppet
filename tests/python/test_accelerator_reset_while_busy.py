"""An accelerator card that its host resets while its CPU is busy.

    host ─▶ card.bar0        the card's CPU runs a few instructions of
                             machine code, and nearly all are writes to
     (🎭 a script)           one register of one block of the card

🎓 A reset takes the CPU and the blocks around it at once, so nothing the old
firmware was doing may reach a block that has just been reset: the new
firmware would find it in a state nobody put it in. The CPU here never
pauses, so whenever the reset comes, a write is on its way.
"""

import pytest

import socpuppet as sp
from socpuppet.boards.accelerator_card import (
    FRONTEND_BASE,
    PORT_BASE,
    add_accelerator_function,
    engine_base,
)
from socpuppet.boards.cpu_kit import SRAM_BASE
from socpuppet.regs import (
    accelerator_frontend,
    accelerator_rings,
    scale_up_port,
    tensor_engine,
)

pytestmark = pytest.mark.platform

#: Where the host has the card's registers.
REGISTERS = 0x4000_0000
#: How far the CPU may run ahead of the clock, which is the most a platform
#: lets it unless told.
QUANTUM = sp.us(100)


def writes_ones_until_reset_then_sleeps(register):
    """The program, at the start of the SRAM. It leaves word that it has run,
    512 bytes on, by which it knows after the reset not to write again."""
    page, within = register & ~0xFFF, register & 0xFFF
    write = within >> 5 << 25 | 0x0074_2023 | (within & 0x1F) << 7
    return b"".join(
        word.to_bytes(4, "little")
        for word in (
            SRAM_BASE | 0x2B7,  # lui  t0, SRAM
            0x2002A303,  # lw   t1, 0x200(t0)   has it run before?
            0xFFF00393,  # li   t2, -1          every bit of the register
            0x2072A023,  # sw   t2, 0x200(t0)
            page | 0x437,  # lui  s0, the register's page
            0x02031463,  # bnez t1, +40         if it has, to the wfi
            *[write] * 8,  # sw   t2, the register(s0)
            0xFE1FF06F,  # j    -32             to the first of the eight
            0x10500073,  # wfi
            0xFFDFF06F,  # j    -4
        )
    )


@pytest.mark.parametrize(
    "register",
    [
        pytest.param(
            FRONTEND_BASE + accelerator_frontend.CHANNEL_INTERRUPT_ENABLE,
            id="the-frontends",
        ),
        pytest.param(
            engine_base(0) + tensor_engine.INTERRUPT_ENABLE,
            id="an-engines",
        ),
        pytest.param(
            PORT_BASE + scale_up_port.INTERRUPT_ENABLE,
            id="the-ports",
        ),
    ],
)
@pytest.mark.parametrize(
    ("moment", "turns"),
    [
        # The CPU is let run on in the very instant of the reset, and its
        # writes and the reset take turns, a delta cycle each: SystemC's
        # smallest step, in which no time passes. The CPU gives two away
        # after a write, so the reset comes in the one and in the other.
        pytest.param(3 * QUANTUM, 0, id="as-it-writes"),
        pytest.param(3 * QUANTUM, 1, id="as-it-writes-a-turn-later"),
        # The CPU is ahead of the clock, with a write that waits for the
        # clock to catch up. The reset is over long before it has.
        pytest.param(3 * QUANTUM + QUANTUM // 2, 0, id="as-a-write-waits"),
    ],
)
class TestACardResetWhileItsCpuWritesToARegister:
    def test_has_that_register_as_at_power_on_afterwards(
        self, register, moment, turns
    ):
        def host():
            yield sp.wait(moment)
            for _ in range(turns):
                yield sp.wait(0)
            before.append(platform.peek32(register, via=card.cpu.socket))
            yield sp.write32(
                REGISTERS + accelerator_rings.RESET,
                accelerator_rings.RESET_CARD,
            )

        before = []
        platform = sp.Platform()
        master = platform.add("host", sp.ScriptedBusMaster(host))
        bus = platform.add("host_bus", sp.Router())
        card = add_accelerator_function(platform, group=platform.group("card"))
        platform.connect(master.socket, bus.target)
        bus.map(card.bar0, base=REGISTERS)
        platform.connect(card.frontend.irq0, master.irq)
        platform.connect(card.dma.host, bus.add_input())
        platform.build()
        platform.poke(
            SRAM_BASE,
            writes_ones_until_reset_then_sleeps(register),
            via=card.cpu.socket,
        )

        platform.run(moment + 3 * QUANTUM)

        assert before != [0]
        assert platform.peek32(register, via=card.cpu.socket) == 0
