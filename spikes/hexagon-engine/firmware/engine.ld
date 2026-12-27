/* The engine's own memory: 1 MiB at 0xF000_0000 on the core's bus
 * (spikes/hexagon-engine/hexagon_engine.h), the vector table first and the
 * threads' stacks at the top. */
ENTRY(_start)

MEMORY
{
    program (rwx) : ORIGIN = 0xF0000000, LENGTH = 1M
}

SECTIONS
{
    .text : { *(.vectors) *(.text .text.*) } > program
    .rodata : { *(.rodata .rodata.*) } > program
    .data : { *(.data .data.* .sdata .sdata.*) } > program
    .bss : { *(.bss .bss.* .sbss .sbss.* COMMON) *(.scommon .scommon.*) }
        > program
    _stack_top = ORIGIN(program) + LENGTH(program) - 256;
    /DISCARD/ : { *(.eh_frame .eh_frame.* .comment .note.*) }
}
