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
#include <zephyr/irq.h>
#include <zephyr/sys/sys_io.h>

#include <socpuppet/drivers/scale_up_port.h>
#include <socpuppet/regs/scale_up_port.h>

struct scale_up_port_config {
	mm_reg_t base;
	void (*connect_interrupt)(void);
};

struct scale_up_port_data {
	/* What to call when the link has changed. */
	void (*changed)(void);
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

bool scale_up_port_take_change(const struct device *dev, struct scale_up_port_link *link)
{
	const struct scale_up_port_config *config = dev->config;
	uint32_t status = sys_read32(config->base + SCALE_UP_PORT_STATUS);

	if ((status & SCALE_UP_PORT_STATUS_CHANGED) == 0) {
		return false;
	}
	/* The change is cleared before the link is looked at, and again if there
	 * is another by then. So no change is cleared unseen, and what is said
	 * of the link was all so at once. */
	do {
		sys_write32(SCALE_UP_PORT_STATUS_CHANGED, config->base + SCALE_UP_PORT_STATUS);
		link->far_end = sys_read32(config->base + SCALE_UP_PORT_FAR_END);
		status = sys_read32(config->base + SCALE_UP_PORT_STATUS);
	} while ((status & SCALE_UP_PORT_STATUS_CHANGED) != 0);
	link->up = (status & SCALE_UP_PORT_STATUS_UP) != 0;
	return true;
}

void scale_up_port_tell(const struct device *dev, void (*changed)(void))
{
	const struct scale_up_port_config *config = dev->config;
	struct scale_up_port_data *data = dev->data;

	data->changed = changed;
	sys_write32(SCALE_UP_PORT_INTERRUPT_ENABLE_CHANGED,
		    config->base + SCALE_UP_PORT_INTERRUPT_ENABLE);
}

/* The line is high until the change is taken, which is for the firmware's
 * thread. So the port is told not to interrupt until it is asked
 * to again. */
static void scale_up_port_isr(const struct device *dev)
{
	const struct scale_up_port_config *config = dev->config;
	struct scale_up_port_data *data = dev->data;

	sys_write32(0, config->base + SCALE_UP_PORT_INTERRUPT_ENABLE);
	data->changed();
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

static int scale_up_port_init(const struct device *dev)
{
	const struct scale_up_port_config *config = dev->config;

	config->connect_interrupt();
	return 0;
}

#define SCALE_UP_PORT_DEFINE(n)                                                                    \
	static void scale_up_port_connect_interrupt##n(void)                                       \
	{                                                                                          \
		IRQ_CONNECT(DT_INST_IRQN(n), DT_INST_IRQ(n, priority), scale_up_port_isr,          \
			    DEVICE_DT_INST_GET(n), 0);                                             \
		irq_enable(DT_INST_IRQN(n));                                                       \
	}                                                                                          \
	static const struct scale_up_port_config scale_up_port_config##n = {                       \
		.base = DT_INST_REG_ADDR(n),                                                       \
		.connect_interrupt = scale_up_port_connect_interrupt##n,                           \
	};                                                                                         \
	static struct scale_up_port_data scale_up_port_data##n;                                    \
	DEVICE_DT_INST_DEFINE(n, scale_up_port_init, NULL, &scale_up_port_data##n,                 \
			      &scale_up_port_config##n, POST_KERNEL,                               \
			      CONFIG_KERNEL_INIT_PRIORITY_DEVICE, NULL);

DT_INST_FOREACH_STATUS_OKAY(SCALE_UP_PORT_DEFINE)
