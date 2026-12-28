/*
 * Zephyr's driver for the frontend of socpuppet's accelerator card. The
 * registers are in <socpuppet/regs/accelerator_frontend.h>, which is
 * generated from the frontend's register map, and
 * docs/models/accelerator-frontend.md in socpuppet says what they do.
 * What firmware does with the driver is in
 * <socpuppet/drivers/accelerator_frontend.h>.
 *
 * The frontend's interrupt is a level, as the SSD's NVMe frontend's is: its
 * line is high for as long as a status bit the firmware asked about is
 * set. So the handler tells the frontend not to interrupt for now and
 * wakes the firmware's thread, and the thread asks to be interrupted again
 * when it has nothing left to see to.
 */

#define DT_DRV_COMPAT socpuppet_accelerator_frontend

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/irq.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/sys_io.h>

#include <socpuppet/drivers/accelerator_frontend.h>

/* What the firmware waits for. */
#define ANYTHING                                                                                   \
	(ACCELERATOR_FRONTEND_STATUS_ENABLED | ACCELERATOR_FRONTEND_STATUS_DISABLED |              \
	 ACCELERATOR_FRONTEND_STATUS_DOORBELL)

struct accelerator_frontend_config {
	mm_reg_t base;
	void (*connect_interrupt)(void);
};

struct accelerator_frontend_data {
	/* Given by the interrupt handler when something has happened. */
	struct k_sem something_happened;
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

uint32_t accelerator_frontend_wait(const struct device *dev)
{
	struct accelerator_frontend_data *data = dev->data;

	for (;;) {
		uint32_t happened = get(dev, ACCELERATOR_FRONTEND_STATUS) & ANYTHING;

		if (happened != 0) {
			return happened;
		}
		/*
		 * Nothing yet. If something happens between the look above
		 * and this write, the line is high as soon as it is written,
		 * and the handler runs before the thread can sleep.
		 */
		set(dev, ACCELERATOR_FRONTEND_INTERRUPT_ENABLE, ANYTHING);
		k_sem_take(&data->something_happened, K_FOREVER);
	}
}

static void accelerator_frontend_isr(const struct device *dev)
{
	struct accelerator_frontend_data *data = dev->data;

	set(dev, ACCELERATOR_FRONTEND_INTERRUPT_ENABLE, 0);
	k_sem_give(&data->something_happened);
}

void accelerator_frontend_acknowledge(const struct device *dev, uint32_t channel, uint32_t happened)
{
	set_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_STATUS, happened);
}

bool accelerator_frontend_disabled(const struct device *dev, uint32_t channel)
{
	return (get_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_STATUS) &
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

void accelerator_frontend_say_ready(const struct device *dev, uint32_t channel)
{
	set_of(dev, channel, ACCELERATOR_FRONTEND_CHANNEL_CONTROL,
	       ACCELERATOR_FRONTEND_CHANNEL_CONTROL_READY);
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

	k_sem_init(&data->something_happened, 0, 1);
	/*
	 * The frontend interrupts for nothing until it is told to, which is
	 * when the firmware first waits: see accelerator_frontend_wait().
	 */
	config->connect_interrupt();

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
