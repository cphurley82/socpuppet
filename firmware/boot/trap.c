/* What a boot program says of a trap. */
#include <stdint.h>

#include "say.h"

/*
 * What start.S calls when the CPU traps, with the three registers a
 * RISC-V CPU says of a trap in: why (mcause), the address of the
 * instruction it was at (mepc), and one more thing that depends on why
 * (mtval), which for an access that was refused is the address of it. An
 * image that is to be loaded where there is no memory comes here, and so
 * does one that traps before it has a handler of its own.
 */
void boot_trapped(uintptr_t mcause, uintptr_t mepc, uintptr_t mtval)
{
	say_who();
	say("stopped by a trap: mcause ");
	say_hex(mcause);
	say(", mepc ");
	say_hex(mepc);
	say(", mtval ");
	say_hex(mtval);
	say("\n");
}
