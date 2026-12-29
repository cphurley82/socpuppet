/*
 * Zephyr's driver for the log of the errors that the memory of socpuppet's
 * accelerator card has had. The registers are in
 * <socpuppet/regs/memory_error_log.h>, which is generated from the log's
 * register map, and docs/models/memory-error-log.md in socpuppet says what
 * they do.
 *
 * ⚠️ The board has the log's node, and the card may not have the log: only one
 * that reports its errors does. So the driver's start is about the CPU's side
 * of the interrupt alone, and does not touch the log.
 */

#define DT_DRV_COMPAT socpuppet_memory_error_log

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/irq.h>
#include <zephyr/sys/sys_io.h>

#include <socpuppet/drivers/memory_error_log.h>
#include <socpuppet/regs/memory_error_log.h>

struct memory_error_log_config {
	mm_reg_t base;
	void (*connect_interrupt)(void);
};

struct memory_error_log_data {
	/* What to call when there is something in the log. */
	void (*found)(void);
	/* What the log's two counts were when they were last read. */
	struct memory_errors_lost counted;
};

static uint32_t get(const struct device *dev, uint32_t offset)
{
	const struct memory_error_log_config *config = dev->config;

	return sys_read32(config->base + offset);
}

static void set(const struct device *dev, uint32_t offset, uint32_t value)
{
	const struct memory_error_log_config *config = dev->config;

	sys_write32(value, config->base + offset);
}

bool memory_error_log_take(const struct device *dev, struct memory_error *error)
{
	if ((get(dev, MEMORY_ERROR_LOG_STATUS) & MEMORY_ERROR_LOG_STATUS_PENDING) == 0) {
		return false;
	}
	error->corrected = get(dev, MEMORY_ERROR_LOG_KIND) == MEMORY_ERROR_LOG_KIND_CORRECTED;
	error->address = get(dev, MEMORY_ERROR_LOG_ADDRESS);
	set(dev, MEMORY_ERROR_LOG_TAKE, MEMORY_ERROR_LOG_TAKE_OLDEST);
	return true;
}

void memory_error_log_take_lost(const struct device *dev, struct memory_errors_lost *lost)
{
	struct memory_error_log_data *data = dev->data;

	*lost = (struct memory_errors_lost){0};
	if ((get(dev, MEMORY_ERROR_LOG_STATUS) & MEMORY_ERROR_LOG_STATUS_LOST) == 0) {
		return;
	}
	/* Acknowledged before the counts are read, so that one lost after
	 * them is told of again. */
	set(dev, MEMORY_ERROR_LOG_STATUS, MEMORY_ERROR_LOG_STATUS_LOST);

	struct memory_errors_lost now = {
		.corrected = get(dev, MEMORY_ERROR_LOG_LOST_CORRECTED),
		.uncorrected = get(dev, MEMORY_ERROR_LOG_LOST_UNCORRECTED),
	};

	lost->corrected = now.corrected - data->counted.corrected;
	lost->uncorrected = now.uncorrected - data->counted.uncorrected;
	data->counted = now;
}

void memory_error_log_tell(const struct device *dev, void (*found)(void))
{
	struct memory_error_log_data *data = dev->data;

	data->found = found;
	set(dev, MEMORY_ERROR_LOG_INTERRUPT_ENABLE,
	    MEMORY_ERROR_LOG_INTERRUPT_ENABLE_PENDING | MEMORY_ERROR_LOG_INTERRUPT_ENABLE_LOST);
}

/* The line is high until the log has been emptied, which is for the firmware's
 * thread. So the log is told not to interrupt until it is asked to again. */
static void memory_error_log_isr(const struct device *dev)
{
	struct memory_error_log_data *data = dev->data;

	set(dev, MEMORY_ERROR_LOG_INTERRUPT_ENABLE, 0);
	data->found();
}

static int memory_error_log_init(const struct device *dev)
{
	const struct memory_error_log_config *config = dev->config;

	config->connect_interrupt();
	return 0;
}

#define MEMORY_ERROR_LOG_DEFINE(n)                                                                 \
	static void memory_error_log_connect_interrupt##n(void)                                    \
	{                                                                                          \
		IRQ_CONNECT(DT_INST_IRQN(n), DT_INST_IRQ(n, priority), memory_error_log_isr,       \
			    DEVICE_DT_INST_GET(n), 0);                                             \
		irq_enable(DT_INST_IRQN(n));                                                       \
	}                                                                                          \
	static const struct memory_error_log_config memory_error_log_config##n = {                 \
		.base = DT_INST_REG_ADDR(n),                                                       \
		.connect_interrupt = memory_error_log_connect_interrupt##n,                        \
	};                                                                                         \
	static struct memory_error_log_data memory_error_log_data##n;                              \
	DEVICE_DT_INST_DEFINE(n, memory_error_log_init, NULL, &memory_error_log_data##n,           \
			      &memory_error_log_config##n, POST_KERNEL,                            \
			      CONFIG_KERNEL_INIT_PRIORITY_DEVICE, NULL);

DT_INST_FOREACH_STATUS_OKAY(MEMORY_ERROR_LOG_DEFINE)
