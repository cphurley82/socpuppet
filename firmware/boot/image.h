/*
 * A boot image, as a boot program looks at one: its header
 * (regs/boot_image_header.rdl, which is also what Python writes one from),
 * and the program that goes with it once that is in memory.
 *
 * `header` is where the header is. Each check says what is wrong, on a
 * line of its own, if something is.
 */
#ifndef SOCPUPPET_FIRMWARE_BOOT_IMAGE_H_
#define SOCPUPPET_FIRMWARE_BOOT_IMAGE_H_

#include <stdbool.h>
#include <stdint.h>

#include <socpuppet/regs/boot_image_header.h>

/* Whether a header is there at all, by its first word. Says nothing. */
bool image_is_one(uintptr_t header);

/* Whether it is for a CPU of this one's width. */
bool image_is_for_this_cpu(uintptr_t header);

/* How many bytes the program is, and where in memory its first one goes. */
uint32_t image_length(uintptr_t header);
uintptr_t image_load_address(uintptr_t header);

/*
 * Whether the program's bytes, in memory where its header says they go,
 * are the ones the header was made for.
 */
bool image_is_whole(uintptr_t header);

/* The line that says a program is in memory and is about to be started. */
void image_say_it_starts(uintptr_t header);

/* Jumps to the program, which does not come back. */
void image_start(uintptr_t header);

/* Who is speaking, and the image's name: how a line about an image starts. */
void image_say_name(uintptr_t header);

#endif /* SOCPUPPET_FIRMWARE_BOOT_IMAGE_H_ */
