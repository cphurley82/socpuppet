/*
 * Where every program for the DSP core starts, and where its interrupts
 * and its faults arrive.
 *
 * 🎓 The core is of the Hexagon architecture. What to know to read this:
 * - r0 to r31 are its registers; r29 is the stack pointer, and r31 where a
 *   call returns to. p0 to p3 are predicates, the yes or no of a compare.
 * - `##name` is a full 32-bit constant, and `rte` returns from an event.
 * - The core has registers of its own that only a program in charge of it
 *   may name: ssr (this thread's state), syscfg (the whole core's), evb
 *   (where the table below is), elr (where an event came from), badva (the
 *   address an access failed at) and vid (which interrupt it is).
 */

/* The bits of ssr and syscfg set here. */
#define SSR_INTERRUPTS_ON (1 << 18)
#define SSR_VECTORS_ON (1 << 31)
#define SYSCFG_INTERRUPTS_ON (1 << 4)
#define SYSCFG_CYCLES_COUNTED (1 << 6)
#define SYSCFG_VECTORS_OF_128_BYTES (1 << 7)

/* The core's own interrupt 2 is the one its interrupt controller raises. */
#define CONTROLLER_INTERRUPT 2

	/*
	 * The event vector table: 64 instructions, one to an event, which the
	 * core jumps to as the event happens. Event 0 is reset, 1 to 15 are
	 * faults and traps, and 16 on are the core's own interrupts.
	 */
	.section .text.start, "ax"
	.p2align 12
	.globl _start
	.globl dsp_restart
_start:
dsp_restart:
	jump reset
	.rept 15 + CONTROLLER_INTERRUPT
	jump faulted
	.endr
	jump interrupted
	.rept 63 - 16 - CONTROLLER_INTERRUPT
	jump faulted
	.endr

	/*
	 * ⚠️ A reset puts back the thread's registers and not the core's: evb,
	 * syscfg and the record of an interrupt being handled are as the
	 * program before left them. So each is set here whole, before what
	 * relies on it.
	 */
	.text
	.p2align 4
reset:
	/* Until evb says where the table is, an event goes to address 0. */
	r0 = ##_start
	evb = r0
	/* The MMU is off: an address is the bus's. */
	r0 = #(SYSCFG_INTERRUPTS_ON | SYSCFG_CYCLES_COUNTED | SYSCFG_VECTORS_OF_128_BYTES)
	syscfg = r0
	isync
	/* A handler that a reset cut short never said it was done. */
	r0 = #-1
	ciad(r0)
	r29 = ##dsp_stack_top

	/* Zero what C expects to be zero. */
	r0 = ##dsp_bss_start
	r1 = ##dsp_bss_end
	r2 = #0
1:
	p0 = cmp.gtu(r1, r0)
	if (!p0) jump 2f
	memw(r0) = r2
	r0 = add(r0, #4)
	jump 1b
2:
	r0 = ##(SSR_INTERRUPTS_ON | SSR_VECTORS_ON)
	ssr = r0
	isync
	call dsp_main
	/* dsp_main returned: there is nothing more to do. */
halt:
	r0 = #0
	wait(r0)
	jump halt

	/*
	 * void dsp_wait_for_interrupt(unsigned int input)
	 *
	 * Sleeps until the interrupt has come, and forgets that it did.
	 *
	 * ⚠️ Look, then sleep, has a hole in it: an interrupt that comes after
	 * the look and before the sleep has been and gone by the time the core
	 * sleeps, and nothing wakes it. So a handler that finds it came
	 * between `look` and `asleep` goes back to `look`, and not to where it
	 * came from.
	 */
	.p2align 4
	.globl dsp_wait_for_interrupt
	.type dsp_wait_for_interrupt, @function
dsp_wait_for_interrupt:
	r1 = ##arrived
	r1 = add(r1, r0)
look:
	r2 = memub(r1)
	p0 = cmp.eq(r2, #0)
	if (!p0) jump came
asleep:
	wait(r2)
	jump look
came:
	/* The input is off until it is armed again, so nothing races this. */
	r2 = #0
	memb(r1) = r2
	jumpr r31

	/*
	 * An interrupt, from the interrupt controller. All that is done here
	 * is to note which input it was. The program looks when it is ready.
	 * Every register used is put back, the predicates (p3:0) with them.
	 */
	.p2align 4
interrupted:
	r29 = add(r29, #-16)
	memd(r29 + #0) = r1:0
	memw(r29 + #8) = r2
	r2 = p3:0
	memw(r29 + #12) = r2

	r0 = vid
	r0 = zxth(r0)
	r1 = ##arrived
	r1 = add(r1, r0)
	r0 = #1
	memb(r1) = r0

	/* Between the look and the sleep: look again. */
	r0 = elr
	r1 = ##look
	p0 = cmp.gtu(r1, r0)
	if (p0) jump 1f
	r2 = ##asleep
	p0 = cmp.gtu(r0, r2)
	if (p0) jump 1f
	elr = r1
1:
	/* This is dealt with, and the next may come. */
	r0 = #(1 << CONTROLLER_INTERRUPT)
	ciad(r0)

	r2 = memw(r29 + #12)
	p3:0 = r2
	r2 = memw(r29 + #8)
	r1:0 = memd(r29 + #0)
	r29 = add(r29, #16)
	rte

	/*
	 * A fault: tell the program, which has no more to say after it, on a
	 * new stack, as the old one may be what was wrong. A fault in the
	 * telling, which the core reports as one more fault, ends in silence.
	 */
	.p2align 4
faulted:
	r29 = ##dsp_stack_top
	r3 = ##faulting
	r4 = memw(r3)
	p0 = cmp.eq(r4, #0)
	if (!p0) jump halt
	r4 = #1
	memw(r3) = r4
	r0 = ssr
	r0 = and(r0, #255)
	r1 = elr
	r2 = badva
	call dsp_fault
	jump halt

	/* What a program with no dsp_fault of its own has: silence. */
	.weak dsp_fault
	.type dsp_fault, @function
dsp_fault:
	jumpr r31

	/* Whether each input's interrupt has come, a byte to an input. */
	.bss
arrived:
	.space 32
	.p2align 2
faulting:
	.space 4
