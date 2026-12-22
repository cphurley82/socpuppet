"""A host that boots OpenSBI and the stage after it, either way it can.

🎭 The quick way: Python puts `fw_jump`, the next stage and the devicetree
in RAM where `fw_jump` expects them, and QEMU's reset vector in the ROM
hands `fw_jump` the hart's number and the devicetree's address. And the
way silicon boots: the three are one image in the flash, which the boot
ROM copies to RAM, checks, and starts with the devicetree's address from
the image's header. The OpenSBI tests boot its payloads both ways, and the
UEFI tests boot EDK2.
"""

from cast import FW_JUMP_BIN, ROM_FOR_A_64_BIT_CPU
from socpuppet import devicetree, opensbi
from socpuppet.boards.boot import ROM_BASE, from_rom
from socpuppet.boards.host import MODEL, RAM_BASE, RAM_SIZE, host


def a_host_with_opensbi(
    firmware,
    payload,
    *,
    virtio=None,
    bootargs=None,
    ram=RAM_SIZE,
    gdb_port=0,
    initrd=None,
    drive_blocks=None,
    drives=1,
    root_ports=False,
    pcie_switch=False,
    cards=0,
    card=None,
    scale_up=False,
    iommu=False,
    drive=None,
    manager=None,
):
    """A host described for OpenSBI and built, and OpenSBI's layout for it.

    `payload` is the file of the stage OpenSBI is to start. `virtio` is
    what the host's virtio devices are told, if it is to have them
    (`socpuppet.boards.virtio.Virtio`). `bootargs` is the kernel's command
    line, if the devicetree is to carry one, and `initrd` an initramfs for
    it, if any. `ram` is how many bytes of RAM the host has. With a
    `gdb_port`, the CPU waits for a debugger on it. `drive_blocks`, if
    any, is how big the host's drive is, `drives` how many it has,
    `root_ports` whether each is beneath a root port of its own,
    `pcie_switch` whether they share one through a PCIe switch, `cards`
    how many accelerator cards it has beneath ports of their own,
    `scale_up` whether 🎭 a switch joins them, `iommu` whether the drives
    are behind an IOMMU, and `drive`, `card` and `manager` are what `host()`
    adds the drive, each card and the IO manager with.
    """
    board = host(
        boot=from_rom,
        sbi=True,
        virtio=virtio,
        ram=ram,
        gdb_port=gdb_port,
        drive_blocks=drive_blocks,
        drives=drives,
        root_ports=root_ports,
        pcie_switch=pcie_switch,
        cards=cards,
        card=card,
        scale_up=scale_up,
        iommu=iommu,
        drive=drive,
        manager=manager,
    )
    span = None if initrd is None else opensbi.initrd_span(initrd, ram=RAM_BASE)
    layout = opensbi.lay_out(
        firmware(FW_JUMP_BIN).read_bytes(),
        firmware(payload).read_bytes(),
        devicetree.compile(
            board.platform.devicetree(
                board.cpu.socket,
                dialect="linux",
                model=MODEL,
                bootargs=bootargs,
                initrd=span,
            )
        ),
        ram=RAM_BASE,
        initrd=initrd,
    )
    board.platform.build()
    return board, layout


def loaded_by_python(board, layout, firmware):
    """🎭 Put `layout` in the host's RAM, and QEMU's reset vector in its ROM."""
    opensbi.load(board.platform, layout, rom=ROM_BASE, via=board.cpu.socket)


def in_the_flash(board, layout, firmware):
    """Load the host's ROM, and `layout` as one image in its flash.

    Gives the image.
    """
    image = opensbi.flash_image(layout)
    board.platform.load_elf(
        firmware(ROM_FOR_A_64_BIT_CPU), via=board.cpu.socket
    )
    board.platform.poke(
        board.syscon.component.boot_address,
        image.to_bytes(),
        via=board.cpu.socket,
    )
    return image
