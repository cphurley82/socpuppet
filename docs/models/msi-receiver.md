# 🎭 MSI receiver

`sp.MsiReceiver()` · C++ `socpuppet::MsiReceiver` · registry name `msi_receiver`

## What it stands in for

🎭 A stand-in is a simplified model: it holds the real block's place on stage so that the rest of the cast can rehearse against it, and it says here what it leaves out.

The part of a host's interrupt controller that takes message-signalled interrupts (MSIs). A PCIe device interrupts by writing a message to an address the host chose (see the [endpoint](pcie-endpoint.md)), and something at that address has to turn the write back into an interrupt for the CPU. On a RISC-V host that is an IMSIC (incoming message-signalled interrupt controller), and on a PC it is the local APIC.

💡 This is for a host with no CPU and no interrupt controller: a script reads the register to learn which vector woke it. The host board, which runs real firmware, has an [IMSIC](imsic.md) in this place, which is the real thing: an interrupt controller that is sent messages.

## What it does

```python
msi = compute.add("msi", sp.MsiReceiver())
bus.map(msi.socket, base=0x2000_0000)
platform.connect(msi.irq, cpu.irq)
```

It is one 32-bit register and one wire.

| | |
|---|---|
| **A write** | is a message. Its data is the number of a vector (🎓 an interrupt's number, as the host hands them out), 0 to 31, and that vector is then waiting. |
| **`irq`** | is high while any vector is waiting. |
| **A read** | returns the waiting vectors, one bit each, and none is waiting afterwards, so `irq` falls. |

So the host tells a device to send every interrupt to this register's address, with the vector's own number as the data. With two devices sending here, each is given numbers of its own (the second drive's two vectors 2 and 3, say), so that the bit says which device it was. A host with more devices than numbers can give two the same, if its drivers look at the device itself to see what it has to say: `bring_up_the_cards()` does that past 32 accelerator cards. 🧵 In a script, [`sp.MsiHost`](pcie-host.md) is the host's side of this: it says what a device is to be told, and it waits for the line and reads the register.

## What it leaves out

- **Everything a real interrupt controller has**: priorities, enables, a separate file of interrupts per CPU, claiming and completing.
- **More than 32 vectors.** A message naming a higher one gets a bus error.
- **Telling devices apart.** Two devices that are given the same vector numbers cannot be told apart.

## Under the hood

`src/socpuppet/models/msi_receiver.h`. The line is driven by one process of its own, because a message arrives in the device's process and a read in the host's, and a SystemC signal takes one writer at a time.
