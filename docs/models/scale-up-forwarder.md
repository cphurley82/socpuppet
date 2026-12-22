# Scale-up forwarder

<!-- regs:scale_up_forwarder start -->

| Offset | Name | Access | What it is |
| --- | --- | --- | --- |
| `0x000` | `PORTS` | read | How many ports the forwarder has: port 0, which is this card's own scale-up port, and one for each neighbour. 2 to 32. |
| `0x004` | `ROUTE_ID` | read, write | Which accelerator ID `ROUTE` is about. Bits 9 to 0 `ID`: The ID, ten bits. |
| `0x008` | `ROUTE` | read, write | The route to the accelerator ID `ROUTE_ID` names: writing it writes the table, and reading it reads it. Bits 7 to 0 `PORT`: Which port an access for the ID goes out of: 0 for this card's own ID, and a neighbour's port for any other. Bit 31 `VALID`: There is a route. An access for an ID with none is refused as having no route. |
| `0x080` | `PORT_STATUS[32]` | read, write | How each port's link is. Bit 0 `UP` (read only): The link is up: both ends have asked for it, and neither has taken it down since. Bit 1 `CHANGED` (write one to clear): The link has come up or gone down since the host last cleared this. |
| `0x100` | `PORT_FAR_END[32]` | read | What the far end of each port said it was, as the link was trained: the serial number of the card there. Zero for a port whose link has never come up. |
| `0x180` | `PORT_CONTROL[32]` | read, write | What the host asks of each port. Bit 0 `DOWN`: Hold the link down: a link that is up goes down, and the far end is told; none comes up while this is set. Clearing it lets the port up again, and the far end is told that too, so that it trains the link again. |
| `0x200` | `PORT_REFUSED[32]` | read | The last access that came in by each port and was refused, here or further on: port 0's is the last of this card's own. Zero if none was since the card's reset. Bits 9 to 0 `ID`: Which accelerator ID it was for. Bits 23 to 16 `PORT`: Which port its route here names, or zero if it has none. If the link it came in by is the one that is down, that port. Bits 25 to 24 `REASON`: Why. 0 `NONE`: None has been refused. 1 `OUTSIDE_WINDOW`: It reached outside the window of the card it was for. 2 `NO_ROUTE`: No route leads to its ID, or the route leads back or round. 3 `LINK_DOWN`: A link on its way is down. Bit 31 `BEYOND`: It was refused further on: this forwarder sent it out of `PORT`, and the refusal came back. Clear if it was refused here. |
| `0x280` | `PORT_READS[32]` | read | How many reads each port has sent out, counted where they leave. Each count wraps at 32 bits. |
| `0x300` | `PORT_WRITES[32]` | read | How many writes each port has sent out. |
| `0x380` | `PORT_ATOMICS[32]` | read | How many atomics each port has sent out: adds, and compares and swaps. |
| `0x400` | `PORT_BYTES[32]` | read | How many bytes of data those reads, writes and atomics carried, either way: what a read brought back, what a write took, and an atomic's word. |
| `0x480` | `PORT_FORWARDED[32]` | read | How many of the accesses each port has sent out were forwarded: they came in from one neighbour and went out to another. The rest were this card's own. Zero for port 0, whose accesses have arrived. |
| `0x500` | `PORT_FORWARDED_BYTES[32]` | read | How many of the bytes in `PORT_BYTES` were those accesses'. |

<!-- regs:scale_up_forwarder end -->
