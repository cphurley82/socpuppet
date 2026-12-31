/* SPDX-License-Identifier: (GPL-2.0-only WITH Linux-syscall-note) OR MIT */
/*
 * The user API of socpuppet's accelerator card driver, socpuppet_accel.
 *
 * Each card is a compute accelerator device, /dev/accel/accelN. A program
 * opens it, enables the card, and then talks to the card's firmware in its
 * own messages: it sends a request and receives the response, each laid
 * out as the card has them (regs/accelerator_request.rdl and
 * regs/accelerator_response.rdl in socpuppet's repository). The driver
 * owns the rings the messages cross by, the card's interrupt and its DMA.
 *
 * The buffers a request names are buffer objects (BOs) the program made
 * with DRM_IOCTL_SOCPUPPET_CREATE_BO and mapped with mmap(2). A request
 * names one by its address: where the BO is in the device file, the offset
 * CREATE_BO gave and mmap(2) maps, plus how far into it the buffer starts.
 * The driver checks that the buffer is inside one of the program's own BOs,
 * puts the address the card's DMA reaches it by in its place, and keeps the
 * BO until the card has answered.
 *
 * Each file opened on a card is a user of its own. A card made with data
 * channels has room for as many files as it has channels: a file has one of
 * them from its open to its close, with its own requests, responses,
 * programs and activations, and no other file can reach them. The close lets go
 * of them all: there is nothing to unload or deactivate first. A card made with
 * none has room for one. With no room, open(2) fails with EBUSY.
 *
 * A file's channel is lost if the card is reset or disabled, by whomever:
 * SEND, RECEIVE and ABORT fail with EIO, and poll(2) says there is something
 * to read. A RECEIVE that waits fails too, unless it was a register written
 * behind the driver's back that did it: then it waits until its timeout, as
 * any does on a card with no data channels. ENABLE starts the file again,
 * with no programs.
 *
 * A card that reports its errors can have one it cannot go on from: it has
 * died. The driver resets it, and boots it if it boots from its host, and every
 * file has lost its channel as after any reset, on a card with no data channels
 * too. STATE says what the card died of, until the file is enabled again. A
 * card that dies time and again, with no request answered in between, is left
 * down: ENABLE fails with ENOTRECOVERABLE until a RESET.
 */

#ifndef SOCPUPPET_ACCEL_H_
#define SOCPUPPET_ACCEL_H_

#include <drm/drm.h>

#if defined(__cplusplus)
extern "C" {
#endif

#define DRM_SOCPUPPET_CREATE_BO		0x00
#define DRM_SOCPUPPET_ENABLE		0x01
#define DRM_SOCPUPPET_STATE		0x02
#define DRM_SOCPUPPET_SEND		0x03
#define DRM_SOCPUPPET_RECEIVE		0x04
#define DRM_SOCPUPPET_ABORT		0x05
#define DRM_SOCPUPPET_RESET		0x06

/**
 * struct drm_socpuppet_create_bo - a buffer the card's DMA reaches
 * @size: in: how many bytes, at most 4 GiB less a page; rounded up to pages
 * @handle: out: the BO's handle, for DRM_IOCTL_GEM_CLOSE
 * @pad: zero
 * @address: out: where the BO is in the device file: the offset to mmap(2)
 *	it at, and the address a request names it by
 */
struct drm_socpuppet_create_bo {
	__u64 size;
	__u32 handle;
	__u32 pad;
	__u64 address;
};

/* The file's channel is enabled: a reset of the card disables it. */
#define DRM_SOCPUPPET_STATE_ENABLED	0x1
/* The card has no flash, and boots from its host: this driver boots it. It
 * is so for as long as the driver has the card, whatever the card is doing.
 */
#define DRM_SOCPUPPET_STATE_BOOTS_FROM_HOST	0x2

/* The images a card with no flash boots from: a loader, which its ROM takes,
 * and what the loader asks for, by the card's own numbers.
 */
#define DRM_SOCPUPPET_BOOT_LOADER	0
#define DRM_SOCPUPPET_BOOT_FIRMWARE	1

/**
 * struct drm_socpuppet_state - how the card is
 * @flags: out: DRM_SOCPUPPET_STATE_*
 * @pad: zero
 * @boot_error: out: how the last boot of a card with no flash ended: 0 if
 *	its firmware runs or is on its way, or the errno that ENABLE and
 *	RESET fail with. Always 0 for a card that boots itself
 * @boot_image: out: which image was the matter, if that is ENOENT, for a
 *	file that is missing, or ENOEXEC, for an image the card refused:
 *	DRM_SOCPUPPET_BOOT_*
 * @boot_result: out: why the card refused it, if that is ENOEXEC: the
 *	card's own LOADER_RESULT or IMAGE_RESULT, whose reasons have the same
 *	numbers (regs/accelerator_rings.rdl)
 * @boot_stage: out: where it stopped, if that is ETIME, for a card that
 *	said nothing for too long, or ECONNRESET, for one that started again
 *	by itself: the card's own BOOT_STAGE
 * @channels: out: how many data channels the card has, and so how many files
 *	can be open on it. 0 is a card with none, on which one can
 * @fatal: out: what the card died of, if that is why the file's channel is
 *	not enabled: the card's own FATAL, and otherwise 0
 * @fatal_where: out: where that was: its own FATAL_WHERE
 *
 * It ends at @pad for a program built before a card could boot from its
 * host, at @boot_stage for one built before a card had channels, and at
 * @channels for one built before a card could say what it died of: each is given
 * that much.
 */
struct drm_socpuppet_state {
	__u32 flags;
	__u32 pad;
	__u32 boot_error;
	__u32 boot_image;
	__u32 boot_result;
	__u32 boot_stage;
	__u32 channels;
	__u32 fatal;
	__u32 fatal_where;
};

/**
 * struct drm_socpuppet_send - a request, for the card
 * @request: in: a pointer to the request, as the card has it
 * @length: in: how many bytes it is, which is the card's request's size
 * @pad: zero
 */
struct drm_socpuppet_send {
	__u64 request;
	__u32 length;
	__u32 pad;
};

/**
 * struct drm_socpuppet_receive - the card's next response
 * @response: in: a pointer to room for the response, as the card has it
 * @length: in: how many bytes there is room for: the card's response's size
 * @timeout_ms: in: how long to wait for one: 0 does not wait
 */
struct drm_socpuppet_receive {
	__u64 response;
	__u32 length;
	__u32 timeout_ms;
};

/**
 * struct drm_socpuppet_abort - runs to stop
 * @id: in: the ID of the last request whose run is to stop: it and every
 *	run sent before it that the card has not answered end ABORTED
 * @pad: zero
 */
struct drm_socpuppet_abort {
	__u32 id;
	__u32 pad;
};

/* Make a BO. */
#define DRM_IOCTL_SOCPUPPET_CREATE_BO \
	DRM_IOWR(DRM_COMMAND_BASE + DRM_SOCPUPPET_CREATE_BO, \
		 struct drm_socpuppet_create_bo)
/* Set the file's rings up and enable its channel, and the card if it is not;
 * return once its firmware is ready, whatever run of another file's is under
 * way. ETIMEDOUT if that takes too long, as when the firmware has hung. EIO if
 * the card was reset, or died, meanwhile: STATE says which, and it may be tried
 * again. ENOTRECOVERABLE for a card that has died too often to try again.
 */
#define DRM_IOCTL_SOCPUPPET_ENABLE \
	DRM_IO(DRM_COMMAND_BASE + DRM_SOCPUPPET_ENABLE)
/* Say how the card is. */
#define DRM_IOCTL_SOCPUPPET_STATE \
	DRM_IOR(DRM_COMMAND_BASE + DRM_SOCPUPPET_STATE, \
		struct drm_socpuppet_state)
/* Put a request in the ring, waiting for room, and ring the doorbell. On a data
 * channel, EPERM for an ASSIGN_ID, which is about the whole card, and ENOENT
 * for a program or an activation that this file was not given the handle of, or
 * has unloaded or deactivated. EINVAL for a request that the driver does not
 * know, and for an ACTIVATE or a DEACTIVATE if the card's firmware does not,
 * which the driver asks the card once after each reset. EREMOTEIO for one of
 * those if the card refuses to say: the driver asks it again at the next. A card
 * with no data channels is not asked, and answers such a request itself.
 */
#define DRM_IOCTL_SOCPUPPET_SEND \
	DRM_IOW(DRM_COMMAND_BASE + DRM_SOCPUPPET_SEND, \
		struct drm_socpuppet_send)
/* Take the next response; EAGAIN, or ETIMEDOUT, if none came. */
#define DRM_IOCTL_SOCPUPPET_RECEIVE \
	DRM_IOW(DRM_COMMAND_BASE + DRM_SOCPUPPET_RECEIVE, \
		struct drm_socpuppet_receive)
/* Stop runs of the file's. */
#define DRM_IOCTL_SOCPUPPET_ABORT \
	DRM_IOW(DRM_COMMAND_BASE + DRM_SOCPUPPET_ABORT, \
		struct drm_socpuppet_abort)
/* Reset the card, as at power-on, and enable it again once it has started. On a
 * card with data channels every file loses its channel, so only a program with
 * CAP_SYS_ADMIN may: EPERM for any other.
 */
#define DRM_IOCTL_SOCPUPPET_RESET \
	DRM_IO(DRM_COMMAND_BASE + DRM_SOCPUPPET_RESET)

#if defined(__cplusplus)
}
#endif

#endif /* SOCPUPPET_ACCEL_H_ */
