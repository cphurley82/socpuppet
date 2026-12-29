/*
 * The scale-up port of socpuppet's accelerator card, as the card's
 * firmware uses it: the card's end of a link to a switch that joins it to
 * other cards, so that its tensor engine can reach their memory, and they
 * a window of its own (docs/models/scale-up-port.md). The link trains by
 * itself once asked.
 */

#ifndef SOCPUPPET_DRIVERS_SCALE_UP_PORT_H_
#define SOCPUPPET_DRIVERS_SCALE_UP_PORT_H_

#include <stdbool.h>
#include <stdint.h>

#include <zephyr/device.h>

/* What the port says of itself and its link. */
struct scale_up_port_state {
	/* Whether the card has been given its ID, and the ID if so. */
	bool assigned;
	uint32_t accelerator_id;
	/* Whether the link is up, and the switch's port at its far end. */
	bool up;
	uint32_t far_end;
};

/* How the link is. */
struct scale_up_port_link {
	/* Whether it is up, and the switch's port at its far end if it is. */
	bool up;
	uint32_t far_end;
};

/*
 * Asks the link to train, saying the card is `serial_number`: the switch
 * tells the host so, which is how the host knows which card is on which
 * of its ports. Training goes on by itself; this does not wait for it.
 */
void scale_up_port_train(const struct device *dev, uint32_t serial_number);

/* Gives the card its accelerator ID on the link. Returns -EINVAL if it is
 * more than the link's IDs have room for. */
int scale_up_port_assign_id(const struct device *dev, uint32_t accelerator_id);

/* What the port says now. */
void scale_up_port_state(const struct device *dev, struct scale_up_port_state *state);

/*
 * Whether the link has come up or gone down, or has ended its training without
 * coming up, since this last returned true; and if it has, how it is now. It
 * may have done more than one: a link that was up and is, and has changed,
 * went down and came up again.
 */
bool scale_up_port_take_change(const struct device *dev, struct scale_up_port_link *link);

/*
 * Has `changed` called, once, from an interrupt, when the link has come up or
 * gone down: at once if there is such a change to take. To be told of the next
 * one, take this one and ask again.
 */
void scale_up_port_tell(const struct device *dev, void (*changed)(void));

/* Lets other cards reach the `length` bytes at `base` of the card's
 * memory, and nothing else of it. */
void scale_up_port_open_window(const struct device *dev, uint32_t base, uint32_t length);

/* Lets other cards reach none of the card's memory. */
void scale_up_port_close_window(const struct device *dev);

#endif /* SOCPUPPET_DRIVERS_SCALE_UP_PORT_H_ */
