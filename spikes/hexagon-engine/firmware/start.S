// Where a Hexagon thread starts, and where its interrupts arrive. The core
// starts at the first word of its event vector table, whose first entry is
// reset; interrupt n is entry 16 + n. Bare metal, in monitor mode, with
// the MMU off: every address is the bus's.
    .section .vectors, "ax", @progbits
    .p2align 12
    .globl _start
_start:
    jump reset                // 0: reset
    .rept 17                  // 1 to 17: what this program never expects
    jump unexpected
    .endr
    jump kicked               // 18: interrupt 2, from the L2VIC
    .rept 45
    jump unexpected
    .endr

    .text
    .p2align 5
// Every thread comes this way: thread 0 out of reset, the others as thread
// 0 starts them. Each takes its own stack and its own HVX registers.
reset:
    r0 = htid
    r0 = and(r0, #7)
    r1 = ##_stack_top
    r2 = asl(r0, #16)         // 64 KiB a thread
    r29 = sub(r1, r2)
    r3 = asl(r0, #27)         // SSR.XA: which of the HVX contexts
    r2 = ##0x80040000         // SSR.XE, HVX on, and SSR.IE, interrupts on
    r2 = or(r2, r3)
    ssr = r2
    r1 = ##_start             // where the vector table is, for interrupts
    evb = r1
    isync
    call thread_main
1:
    r0 = #0
    wait(r0)
    jump 1b

// The doorbell's kick, by way of the L2VIC. The program looks at the
// doorbell itself, so all there is to do is to answer the interrupt and to
// go on. ⚠️ An interrupt can arrive after the program looked and before it
// sleeps, and the sleep would then be for ever: so a return to the wait
// itself is made to the instruction after it.
    .p2align 5
kicked:
    crswap(r0, sgp0)
    crswap(r1, sgp1)
    r0 = #4                   // interrupt 2 may arrive again
    ciad(r0)
    r1 = memw(##kicks)
    r1 = add(r1, #1)
    memw(##kicks) = r1
    r1 = p3:0                 // the predicates the program was using
    r0 = elr
    p0 = cmp.eq(r0, ##sleep_here)
    if (p0) r0 = add(r0, #4)
    elr = r0
    p3:0 = r1
    crswap(r1, sgp1)
    crswap(r0, sgp0)
    rte

// Sleeps until an interrupt. What woke it is the doorbell's to say.
    .p2align 5
    .globl sleep_until_kicked
sleep_until_kicked:
    r0 = #1
    .globl sleep_here
sleep_here:
    wait(r0)
    jumpr r31

// Says on the doorbell that the work failed, and why, and stops there.
    .p2align 5
unexpected:
    r0 = ssr
    r1 = elr
    call crashed
1:
    jump 1b

    .data
    .p2align 2
    .globl kicks
kicks:
    .word 0
