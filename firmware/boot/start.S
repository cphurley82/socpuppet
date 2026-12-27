/*
 * Where a CPU starts in a boot program: in a boot ROM, from its reset
 * vector, and in a loader, from the ROM's jump.
 *
 * Neither has memory of its own to write to, so the stack is at the top of
 * the RAM, clear of where the image is about to be copied. A trap here is
 * said as any line is and stops the CPU, and so does a program that has
 * nothing to jump to, once it has said so.
 */
/* STACK_TOP is the board's, whose header the build includes ahead of this. */

	.section .text.start, "ax"
	.globl _start
_start:
	la	t0, trapped
	csrw	mtvec, t0
	li	sp, STACK_TOP
	call	boot_main
	/* boot_main returns when there is no image to jump to. */
	j	halt

	/*
	 * A trap vector's address has its low two bits clear: in mtvec they
	 * say how the vector is used.
	 *
	 * The CPU says why it trapped, at which instruction, and for an
	 * access that was refused at which address. Saying so starts on a
	 * new stack: nothing is gone back to, and the program that trapped
	 * may have left none. The vector goes to `halt` first, so that a
	 * trap in the saying, as there would be with no UART or no RAM, puts
	 * the CPU to sleep there. With the vector left here it would trap
	 * again and again, which says no more and keeps a simulator busy.
	 */
	.balign	4
trapped:
	la	t0, halt
	csrw	mtvec, t0
	li	sp, STACK_TOP
	csrr	a0, mcause
	csrr	a1, mepc
	csrr	a2, mtval
	call	boot_trapped
	/* boot_trapped returns when it has said so. */
	j	halt

	.balign	4
halt:
	wfi
	j	halt
