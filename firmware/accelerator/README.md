# The accelerator card's firmware 🧦

A Zephyr application for the board `socpuppet_accelerator`: what runs on the RISC-V core that controls socpuppet's accelerator card. The card's hardware keeps the heads and tails of the host's two rings, copies data and does the arithmetic, and this decides everything else: what each request means, where in the card's memory each program goes, and whether a program is one the card can run.

| File | What is in it |
|---|---|
| `src/main.c` | A word to the host that the firmware runs, and the loop: wait for the frontend, see to a disable or an enable, take each request from the ring and put its response in the other. |
| `src/programs.c` | The requests: IDENTIFY, LOAD, UNLOAD and EXECUTE, and the programs the card holds. |
| `src/card.h` | The card's hardware as the firmware reaches it, and the parts of the firmware as they call each other. |

It reaches the hardware through three drivers in socpuppet's Zephyr module: the frontend and the tensor engine (`python/socpuppet/zephyr_module/drivers/accelerator/`), and the SSD's DMA engine, through `<socpuppet/drivers/accelerator_frontend.h>`, `<socpuppet/drivers/tensor_engine.h>` and `<socpuppet/drivers/dma_engine.h>`.

💡 `python/socpuppet/accelerator_firmware.py` is the same firmware as a Python script, section for section. It stands in for this one where there is no CPU, and the two are held to the same tests, `tests/python/test_accelerator_contract.py`.

Build it as any Zephyr application for the board, or with `firmware/build.py`, which builds every image the tests boot:

```sh
west build -b socpuppet_accelerator firmware/accelerator -- \
    -DZEPHYR_EXTRA_MODULES="$(socpuppet zephyr-module)"
```

💡 It is built for speed (`CONFIG_SPEED_OPTIMIZATIONS` in `prj.conf`), where Zephyr builds for size unless told. The card's CPU is simulated, so every instruction costs time on the wall, and the C library built for size clears and copies a byte at a time: a program that exports a megabyte took 0.4 s of the card's clock to load, and takes 40 ms.

[docs/models/accelerator-card.md](../../docs/models/accelerator-card.md) says what the card is, what it answers and what it leaves out.
