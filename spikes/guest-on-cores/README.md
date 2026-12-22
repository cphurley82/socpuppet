# The guest's cards on cores: what it costs 🚧

What a placement of a QEMU guest's cards costs and saves, for M63. The board is in the package ([placement.md](../../docs/placement.md#a-qemu-guests-cards-on-cores)); here are the timings behind the tables in [placement.md](../../docs/placement.md#does-it-pay) and [vllm-in-the-guest.md](../../docs/vllm-in-the-guest.md), and the layout that was not chosen.

⚠️ Nothing here is part of socpuppet, and nothing outside `spikes/` may depend on it.

| Path | What |
|---|---|
| `measure.py` | Boots the guests of the tests with the cards laid out each way, in turn, checks the tokens, and prints how long each part took. |
| `one_server.py` | The layout that was not chosen: one process serves every vfio-user socket, and each register access, DMA and interrupt crosses a process bridge to its card. |

It needs the vfio-user build and the guests, as `tests/python/test_qemu_guest.py` and `tests/python/test_vllm_in_the_guest.py` do:

```sh
uv run python spikes/guest-on-cores/measure.py small --runs 5
uv run python spikes/guest-on-cores/measure.py vllm --runs 3 --layouts 1 5
```
