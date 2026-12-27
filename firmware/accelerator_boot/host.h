/*
 * The card's host, as its boot programs deal with it: through the boot
 * registers of the frontend, and by DMA from the host's memory.
 * docs/models/accelerator-frontend.md says what the registers do.
 */
#ifndef SOCPUPPET_FIRMWARE_ACCELERATOR_BOOT_HOST_H_
#define SOCPUPPET_FIRMWARE_ACCELERATOR_BOOT_HOST_H_

#include <stdint.h>

#include <socpuppet/regs/accelerator_frontend.h>

/* A register of the frontend, by its offset. */
uint32_t frontend_get(uint32_t offset);
void frontend_set(uint32_t offset, uint32_t value);

/* What each program has of its own: its name, "rom: ", for its lines. */
extern const char program_name[];

/* What a boot program does first: tells the host which stage this is. */
void host_start(uint32_t stage);

/*
 * Waits for the host to have done what `happened`, a bit of STATUS, says,
 * and acknowledges it.
 */
void host_wait_for(uint32_t happened);

/*
 * Copies from the host's memory, where the pair of registers that starts
 * at `address_low` says, and `offset` bytes on. Returns
 * ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE, or what went wrong, having said
 * so.
 */
uint32_t host_copy_in(uint32_t address_low, uint32_t offset, uint32_t length, uintptr_t to);

/* For a fetch whose image ends too soon: says so, and returns CUT_SHORT. */
uint32_t host_image_is_cut_short(void);

/*
 * Brings `length` bytes of an image, from `offset`, to `to`. It returns
 * ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE, or why it could not, having said
 * so.
 */
typedef uint32_t (*fetch_t)(uint32_t offset, uint32_t length, uintptr_t to);

/*
 * Brings an image in, its header to `header` and its program to where the
 * header says, if that is in the SRAM and before `end`. Returns what
 * became of it, one of ACCELERATOR_FRONTEND_IMAGE_RESULT_*, which
 * LOADER_RESULT has the same numbers for, having said so.
 */
uint32_t host_take_image(uintptr_t header, uintptr_t end, fetch_t fetch);

#endif /* SOCPUPPET_FIRMWARE_ACCELERATOR_BOOT_HOST_H_ */
