/*
 * Zephyr's driver for the frontend of socpuppet's accelerator card. The
 * registers are in <socpuppet/regs/accelerator_frontend.h>, which is
 * generated from the frontend's register map, and
 * docs/models/accelerator-frontend.md in socpuppet says what they do.
 * What firmware does with the driver is in
 * <socpuppet/drivers/accelerator_frontend.h>.
 *
 * The frontend's interrupt is a level, as the SSD's NVMe frontend's is: its
 * one line is high for as long as a status bit the firmware asked about is
 * set, of any channel. So the handler tells the frontend not to interrupt
 * for those channels for now, and notes them for the firmware's thread,
 * which asks to be interrupted for them again when it has seen to them.
 */

#define DT_DRV_COMPAT socpuppet_accelerator_frontend

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/irq.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/sys_io.h>
#include <zephyr/sys/util.h>

#include <socpuppet/drivers/accelerator_frontend.h>

/* What the firmware waits for, of each channel. */
#define ANYTHING                                                                                   \
	(ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED |                                             \
	 ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED |                                            \
	 ACCELERATOR_FRONTEND_CHANNEL_STATUS_DOORBELL)

/* A bit for each channel a card may have, as INTERRUPTING has them. */
#define EVERY_CHANNEL ACCELERATOR_FRONTEND_INTERRUPTING_VALUE_MASK

struct accelerator_frontend_config {
	mm_reg_t base;
	void (*connect_interrupt)(void);
};

struct accelerator_frontend_data {
	/* The channels the interrupt handler has heard, a bit for each, and
	 * that do not interrupt until the firmware next waits. */
	struct k_event heard;
};

static uint32_t get(const struct device *dev, uint32_t offset)
{
	const struct accelerator_frontend_config *config = dev->config;

	return sys_read32(config->base + offset);
}

static void set(const struct device *dev, uint32_t offset, uint32_t value)
{
	const struct accelerator_frontend_config *config = dev->config;

	sys_write32(value, config->base + offset);
}

/* A register of one channel's. Each channel has its own at the same
 * offsets, and the control channel's are the first, among the card's. */
static uint32_t get_of(const struct device *dev, uint32_t channel, uint32_t offset)
{
	return get(dev, channel * ACCELERATOR_FRONTEND_CHANNEL_STRIDE + offset);
}

static void set_of(const struct device *dev, uint32_t channel, uint32_t offset, uint32_t value)
{
	set(dev, channel * ACCELERATOR_FRONTEND_CHANNEL_STRIDE + offset, value);
}

void accelerator_frontend_say_running(const struct device *dev)
{
	set(dev, ACCELERATOR_FRONTEND_BOOT_STAGE, ACCELERATOR_FRONTEND_BOOT_STAGE_FIRMWARE);
}

uint32_t accelerator_frontend_channels(const struct device *dev)
{
	return get(dev, ACCELERATOR_FRONTEND_CHANNELS);
}

/* Has each of `channels`, a bit for each, interrupt for `what` of its status
 * and nothing else. */
static void interrupt_for(const struct device *dev, uint32_t channels, uint32_t what)
{
	for (; channels != 0; channels &= channels - 1) {
		set_of(dev, find_lsb_set(channels) - 1,
		       ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE, what);
	}
}

uint32_t accelerator_frontend_wait(const struct device *dev, k_timeout_t timeout)
{
	struct accelerator_frontend_data *data = dev->data;

	/*
	 * The firmware has seen to the channels it was told of last. If one
	 * has something to say even so, or by now, the line is high as soon
	 * as this is written, and the handler notes the channel again.
	 */
	interrupt_for(dev, k_event_clear(&data->heard, EVERY_CHANNEL), ANYTHING);
	return k_event_wait(&data->heard, EVERY_CHANNEL, false, timeout);
}

static void accelerator_frontend_isr(const struct device *dev)
{
	struct accelerator_frontend_data *data = dev->data;
	uint32_t interrupting = get(dev, ACCELERATOR_FRONTEND_INTERRUPTING);

	interrupt_for(dev, interrupting, 0);
	k_event_post(&data->heard, interrupting);
}

uint32_t accelerator_frontend_happened(const struct device *dev, uint32_t channel)
{
	return get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_STATUS) & ANYTHING;
}

void accelerator_frontend_acknowledge(const struct device *dev, uint32_t channel, uint32_t happened)
{
	set_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_STATUS, happened);
}

bool accelerator_frontend_disabled(const struct device *dev, uint32_t channel)
{
	return (accelerator_frontend_happened(dev, channel) &
		ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED) != 0;
}

void accelerator_frontend_get_rings(const struct device *dev, uint32_t channel,
				    struct accelerator_ring *requests,
				    struct accelerator_ring *responses)
{
	requests->base =
		(uint64_t)get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_BASE_HIGH)
			<< 32 |
		get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_BASE_LOW);
	requests->slots = get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_SLOTS);
	responses->base =
		(uint64_t)get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_HIGH)
			<< 32 |
		get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_LOW);
	responses->slots = get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_SLOTS);
}

uint32_t accelerator_frontend_serial_number(const struct device *dev)
{
	return get(dev, ACCELERATOR_FRONTEND_SERIAL_NUMBER);
}

uint32_t accelerator_frontend_memory_size(const struct device *dev)
{
	return get(dev, ACCELERATOR_FRONTEND_MEMORY_SIZE);
}

bool accelerator_frontend_aborts(const struct device *dev, uint32_t channel, uint32_t id)
{
	uint32_t last = get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_ABORT);

	/* IDs go round from 0xFFFFFFFF to 1, so before is within half of all
	 * IDs before it. A last of 0 is none. */
	return last != 0 && last - id < 0x80000000U;
}

bool accelerator_frontend_say_ready(const struct device *dev, uint32_t channel)
{
	set_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_CONTROL,
	       ACCELERATOR_FRONTEND_CHANNEL_CONTROL_READY);
	/* The frontend takes it only of a channel that is enabled. */
	return (get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_CONTROL) &
		ACCELERATOR_FRONTEND_CHANNEL_CONTROL_READY) != 0;
}

uint32_t accelerator_frontend_request_head(const struct device *dev, uint32_t channel)
{
	return get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD);
}

uint32_t accelerator_frontend_request_tail(const struct device *dev, uint32_t channel)
{
	return get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_TAIL);
}

void accelerator_frontend_set_request_head(const struct device *dev, uint32_t channel,
					   uint32_t head)
{
	set_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD, head);
}

uint32_t accelerator_frontend_response_head(const struct device *dev, uint32_t channel)
{
	return get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_HEAD);
}

uint32_t accelerator_frontend_response_tail(const struct device *dev, uint32_t channel)
{
	return get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL);
}

void accelerator_frontend_set_response_tail(const struct device *dev, uint32_t channel,
					    uint32_t tail)
{
	set_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL, tail);
}

static int accelerator_frontend_init(const struct device *dev)
{
	const struct accelerator_frontend_config *config = dev->config;
	struct accelerator_frontend_data *data = dev->data;

	k_event_init(&data->heard);
	config->connect_interrupt();
	/* The frontend interrupts for nothing until it is told to. What the
	 * host has done by the time the firmware waits is noted for it. */
	interrupt_for(dev, BIT_MASK(1 + accelerator_frontend_channels(dev)), ANYTHING);

	return 0;
}

#define ACCELERATOR_FRONTEND_DEFINE(n)                                                             \
	static void accelerator_frontend_connect_interrupt##n(void)                                \
	{                                                                                          \
		IRQ_CONNECT(DT_INST_IRQN(n), DT_INST_IRQ(n, priority), accelerator_frontend_isr,   \
			    DEVICE_DT_INST_GET(n), 0);                                             \
		irq_enable(DT_INST_IRQN(n));                                                       \
	}                                                                                          \
	static const struct accelerator_frontend_config accelerator_frontend_config##n = {         \
		.base = DT_INST_REG_ADDR(n),                                                       \
		.connect_interrupt = accelerator_frontend_connect_interrupt##n,                    \
	};                                                                                         \
	static struct accelerator_frontend_data accelerator_frontend_data##n;                      \
	DEVICE_DT_INST_DEFINE(n, accelerator_frontend_init, NULL, &accelerator_frontend_data##n,   \
			      &accelerator_frontend_config##n, POST_KERNEL,                        \
			      CONFIG_KERNEL_INIT_PRIORITY_DEVICE, NULL);

DT_INST_FOREACH_STATUS_OKAY(ACCELERATOR_FRONTEND_DEFINE)
