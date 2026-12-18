# Accelerator card

`socpuppet.boards.accelerator` · the 🧵 runtime is `socpuppet.accelerator_host`

## What it stands for

🚧 Written as the card is built.

### A request

<!-- regs:accelerator_request start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `OPCODE` | read, write | What the host asks for. 1 `IDENTIFY`: Write the card's identity (regs/accelerator_identity.rdl) into the buffer `TO_HOST` says. 2 `LOAD`: Copy the program in the buffer `FROM_HOST` says into the card's memory, and answer with a handle for it. 3 `UNLOAD`: Forget the program `HANDLE` names, and give its memory back. 4 `EXECUTE`: Run the program `HANDLE` names once, on the input in the buffer `FROM_HOST` says, and put its output in the buffer `TO_HOST` says. |
| `0x04` | `ID` | read, write | The host's own number for the request, which the response to it has too. |
| `0x08` | `HANDLE` | read, write | Which program: the handle the card answered a `LOAD` with. |
| `0x10` | `FROM_HOST_LOW` | read, write | Where in the host's memory the buffer the card reads is, the low 32 bits: a `LOAD`'s program, an `EXECUTE`'s input. |
| `0x14` | `FROM_HOST_HIGH` | read, write | The high 32 bits of where it is. |
| `0x18` | `FROM_HOST_LENGTH` | read, write | How many bytes the buffer the card reads is. |
| `0x20` | `TO_HOST_LOW` | read, write | Where in the host's memory the buffer the card writes is, the low 32 bits: an `EXECUTE`'s output, an `IDENTIFY`'s identity. |
| `0x24` | `TO_HOST_HIGH` | read, write | The high 32 bits of where it is. |
| `0x28` | `TO_HOST_LENGTH` | read, write | How many bytes the buffer the card writes is. |

<!-- regs:accelerator_request end -->

### A response

<!-- regs:accelerator_response start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `ID` | read, write | The `ID` of the request this answers. |
| `0x04` | `STATUS` | read, write | How the request went. 0 `OK`: Done as asked. 1 `UNKNOWN_OPCODE`: The request's opcode is not one the card knows. 2 `BAD_HANDLE`: No program the card holds has the request's handle. 3 `BAD_LENGTH`: A buffer is not the length the request needs: a `LOAD`'s is its image's `IMAGE_LENGTH`, an `EXECUTE`'s input and output are the lengths its program says, and an `IDENTIFY`'s has room for the card's identity. 4 `BAD_PROGRAM`: What a `LOAD` was given is not a program the card can run: its header is not one, or it names memory outside its own. 5 `NO_ROOM`: The card has no room for the program: not enough of its memory is free, or it holds as many programs as it can. 6 `HOST_MEMORY`: The card could not read or write a buffer in the host's memory. 7 `ENGINE_FAULT`: The tensor engine could not carry out a step of the program. `DETAIL` says which, counted from 0. |
| `0x08` | `HANDLE` | read, write | A `LOAD`'s answer: the handle the program is known by from now on. Never 0. |
| `0x0C` | `DETAIL` | read, write | More about a failure, where `STATUS` says what. |

<!-- regs:accelerator_response end -->

### The card's identity

<!-- regs:accelerator_identity start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `MEMORY_SIZE` | read, write | How many bytes of memory the card has for programs. |
| `0x04` | `MEMORY_FREE` | read, write | How many of those bytes no program has. |
| `0x08` | `PROGRAMS` | read, write | How many programs the card holds. |
| `0x0C` | `MOST_PROGRAMS` | read, write | The most programs it can hold at once. |

<!-- regs:accelerator_identity end -->

### A program's header

<!-- regs:accelerator_program start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x00` | `MAGIC` | read, write | What says this is a program at all. 1296519251 `NUMBER`: The four bytes `SPGM`, which as a little-endian number is 0x4D475053. |
| `0x04` | `VERSION` | read, write | Which layout the image is in. 1 `FIRST`: The header, then the rest of the program's image, laid out as its offsets say: its steps, as tensor descriptors, and its weights. |
| `0x08` | `MEMORY` | read, write | How many bytes of the card's memory the program takes: its image, and the room after it for its input, its output and what it works out on the way. No less than `IMAGE_LENGTH`. |
| `0x0C` | `STEPS_OFFSET` | read, write | Where its steps start, counted from the image's first byte: a list of tensor descriptors, each 64 bytes. |
| `0x10` | `STEPS` | read, write | How many steps it has. |
| `0x14` | `INPUT_OFFSET` | read, write | Where an `EXECUTE`'s input goes, counted from the image's first byte. |
| `0x18` | `INPUT_LENGTH` | read, write | How many bytes the input is. |
| `0x1C` | `OUTPUT_OFFSET` | read, write | Where its output is once its steps are done, counted from the image's first byte. |
| `0x20` | `OUTPUT_LENGTH` | read, write | How many bytes the output is. |
| `0x24` | `IMAGE_LENGTH` | read, write | How many bytes the image is, this header among them: what a `LOAD` copies, and the length of its buffer. |

<!-- regs:accelerator_program end -->
