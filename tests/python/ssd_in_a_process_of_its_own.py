"""🧵 The SSD with its Zephyr firmware, as the far side of a process bridge.

`sp.FarSide.start(ssd_with_its_firmware, ...)` builds it in a process of its
own.
"""

import socpuppet as sp
from socpuppet.boards.ssd import add_ssd_across_a_process_bridge


def ssd_with_its_firmware(socket, *, blocks, image):
    """The SSD on its side of the PCIe link, built, with `image` loaded.

    `socket` is the far side's half of the link, and `image` the path of
    the SSD's firmware. Its console is "ssd".
    """
    platform = sp.Platform()
    ssd, _ = add_ssd_across_a_process_bridge(
        platform, socket, blocks=blocks, group=platform.group("ssd")
    )
    platform.build()
    platform.load_elf(image, via=ssd.cpu.socket)
    return sp.FarBoard(platform, {"ssd": ssd.cpu_kit.uart})
