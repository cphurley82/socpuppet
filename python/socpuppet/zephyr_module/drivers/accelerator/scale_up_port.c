/*
 * The driver for the scale-up port of socpuppet's accelerator card. Its
 * functions are in <socpuppet/drivers/scale_up_port.h>, and its registers
 * in regs/scale_up_port.rdl.
 */

#define DT_DRV_COMPAT socpuppet_scale_up_port

#include <errno.h>

#include <zephyr/device.h>
#include <zephyr/arch/cpu.h>
#include <zephyr/devicetree.h>
#include <zephyr/sys/sys_io.h>

#include <socpuppet/drivers/scale_up_port.h>
#include <socpuppet/regs/scale_up_port.h>

/*
 * The port also interrupts when the link comes up or goes down. The
 * firmware has no use for it yet: it reads the link's state when the host
 * asks, and a step that needs the link is refused while it is down.
 */
struct scale_up_port_config {
	mm_reg_t base;
};

void scale_up_port_train(const struct device *dev, uint32_t serial_number)
{
	const struct scale_up_port_config *config = dev->config;

	sys_write32(serial_number, config->base + SCALE_UP_PORT_SERIAL_NUMBER);
	sys_write32(SCALE_UP_PORT_CONTROL_TRAIN, config->base + SCALE_UP_PORT_CONTROL);
}

int scale_up_port_assign_id(const struct device *dev, uint32_t accelerator_id)
{
	const struct scale_up_port_config *config = dev->config;

	if (accelerator_id > SCALE_UP_PORT_ACCELERATOR_ID_ID_MASK) {
		return -EINVAL;
	}
	sys_write32(accelerator_id | SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED,
		    config->base + SCALE_UP_PORT_ACCELERATOR_ID);
	return 0;
}

void scale_up_port_state(const struct device *dev, struct scale_up_port_state *state)
{
	const struct scale_up_port_config *config = dev->config;
	uint32_t given = sys_read32(config->base + SCALE_UP_PORT_ACCELERATOR_ID);

	state->assigned = (given & SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED) != 0;
	state->accelerator_id = given & SCALE_UP_PORT_ACCELERATOR_ID_ID_MASK;
	state->up =
		(sys_read32(config->base + SCALE_UP_PORT_STATUS) & SCALE_UP_PORT_STATUS_UP) != 0;
	state->far_end = sys_read32(config->base + SCALE_UP_PORT_FAR_END);
}

void scale_up_port_watch(const struct device *dev)
{
	const struct scale_up_port_config *config = dev->config;

	sys_write32(SCALE_UP_PORT_STATUS_CHANGED, config->base + SCALE_UP_PORT_STATUS);
}

bool scale_up_port_went_down(const struct device *dev)
{
	const struct scale_up_port_config *config = dev->config;
	uint32_t status = sys_read32(config->base + SCALE_UP_PORT_STATUS);

	return (status & SCALE_UP_PORT_STATUS_CHANGED) != 0 &&
	       (status & SCALE_UP_PORT_STATUS_UP) == 0;
}

void scale_up_port_open_window(const struct device *dev, uint32_t base, uint32_t length)
{
	const struct scale_up_port_config *config = dev->config;

	sys_write32(base, config->base + SCALE_UP_PORT_WINDOW_BASE);
	sys_write32(length, config->base + SCALE_UP_PORT_WINDOW_LENGTH);
	sys_write32(SCALE_UP_PORT_WINDOW_CONTROL_ENABLED,
		    config->base + SCALE_UP_PORT_WINDOW_CONTROL);
}

void scale_up_port_close_window(const struct device *dev)
{
	const struct scale_up_port_config *config = dev->config;

	sys_write32(0, config->base + SCALE_UP_PORT_WINDOW_CONTROL);
}

#define SCALE_UP_PORT_DEFINE(n)                                                                    \
	static const struct scale_up_port_config scale_up_port_config##n = {                       \
		.base = DT_INST_REG_ADDR(n),                                                       \
	};                                                                                         \
	DEVICE_DT_INST_DEFINE(n, NULL, NULL, NULL, &scale_up_port_config##n, POST_KERNEL,          \
			      CONFIG_KERNEL_INIT_PRIORITY_DEVICE, NULL);

DT_INST_FOREACH_STATUS_OKAY(SCALE_UP_PORT_DEFINE)
