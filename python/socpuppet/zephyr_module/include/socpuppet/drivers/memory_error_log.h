/*
 * The log of the errors that the memory of socpuppet's accelerator card has
 * had, as the card's firmware uses it. The memory finds them by itself, and
 * the log keeps the oldest eight and counts the rest, until the firmware
 * takes them (docs/models/memory-error-log.md).
 *
 * Not every card has one, and the firmware knows which has: nothing here
 * touches the log until one of these functions is called.
 *
 * What a firmware does with it, whenever it looks:
 *
 *	while (memory_error_log_take(dev, &error)) {
 *		... see to `error` ...
 *	}
 *	memory_error_log_take_lost(dev, &lost);
 *	... see to those that are nobody knows where ...
 */

#ifndef SOCPUPPET_DRIVERS_MEMORY_ERROR_LOG_H_
#define SOCPUPPET_DRIVERS_MEMORY_ERROR_LOG_H_

#include <stdbool.h>
#include <stdint.h>

#include <zephyr/device.h>

/* An error of the memory's. */
struct memory_error {
	/* Where it is, in bytes from the memory's start. */
	uint32_t address;
	/* Whether the memory put it right, or what was there is lost. */
	bool corrected;
};

/* How many errors the log had no room for: where they are is not known. */
struct memory_errors_lost {
	uint32_t corrected;
	uint32_t uncorrected;
};

/* Takes the oldest error out of the log. Returns false if it is empty. */
bool memory_error_log_take(const struct device *dev, struct memory_error *error);

/* How many errors the log had no room for since this was last asked. */
void memory_error_log_take_lost(const struct device *dev, struct memory_errors_lost *lost);

/*
 * Has `found` called, once, from an interrupt, when there is an error to take
 * or one was lost: at once if there already is. To be told of the next, take
 * them all and ask again.
 */
void memory_error_log_tell(const struct device *dev, void (*found)(void));

#endif /* SOCPUPPET_DRIVERS_MEMORY_ERROR_LOG_H_ */
