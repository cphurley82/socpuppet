/*
 * The loader runs from where its image's header says it goes: the end of
 * the card's SRAM, before what a boot program keeps its stack in
 * (../board.h), so that the firmware has the rest. Like a ROM it has no
 * variables but those on its stack, so there is nothing to clear.
 */
ENTRY(_start)

MEMORY
{
	sram (rx) : ORIGIN = 0x2003D000, LENGTH = 8K
}

SECTIONS
{
	.text : {
		KEEP(*(.text.start))
		*(.text .text.*)
		*(.rodata .rodata.* .srodata .srodata.*)
	} > sram

	.data : { *(.data .data.* .sdata .sdata.*) } > sram
	.bss : { *(.bss .bss.* .sbss .sbss.* COMMON) } > sram
	ASSERT(SIZEOF(.data) == 0, "The loader has data, which start.S does not expect.")
	ASSERT(SIZEOF(.bss) == 0, "The loader has zeroed data, and nothing zeroes it.")

	/DISCARD/ : { *(.comment) *(.riscv.attributes) *(.note.*) *(.eh_frame) }
}
