/*
 * A program for the DSP core is all in one memory: the table of its events
 * first, which is where the core starts, and its stack at the end. The
 * build says where the memory is, and how long (cmake/DspFirmware.cmake).
 */
ENTRY(_start)

SECTIONS
{
	. = dsp_memory_base;
	.text : { KEEP(*(.text.start)) *(.text .text.*) }
	.rodata : { *(.rodata .rodata.*) }
	.data : { *(.data .data.* .sdata .sdata.*) }
	.bss (NOLOAD) : ALIGN(8) {
		dsp_bss_start = .;
		*(.bss .bss.* .sbss .sbss.* .scommon .scommon.* COMMON)
		. = ALIGN(8);
		dsp_bss_end = .;
	}
	dsp_stack_top = dsp_memory_base + dsp_memory_size;
	ASSERT(dsp_bss_end + 4K <= dsp_stack_top, "The program leaves no room for its stack.")

	/DISCARD/ : { *(.comment) *(.note.*) *(.eh_frame .eh_frame.*) }
}
