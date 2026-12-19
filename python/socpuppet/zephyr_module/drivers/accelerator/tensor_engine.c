/*
 * Zephyr's driver for the tensor engine of socpuppet's accelerator card.
 * The registers are in <socpuppet/regs/tensor_engine.h>, which is
 * generated from the engine's register map, and
 * docs/models/tensor-engine.md in socpuppet says what they do.
 */

#define DT_DRV_COMPAT socpuppet_tensor_engine

#include <errno.h>

#include <zephyr/arch/cpu.h>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/sys/sys_io.h>

#include <socpuppet/drivers/tensor_engine.h>
#include <socpuppet/regs/tensor_engine.h>

struct tensor_engine_config {
	mm_reg_t base;
};

void tensor_engine_start(const struct device *dev, const void *list, uint32_t steps)
{
	const struct tensor_engine_config *config = dev->config;

	sys_write32((uint32_t)(uintptr_t)list, config->base + TENSOR_ENGINE_LIST_ADDRESS);
	sys_write32(steps, config->base + TENSOR_ENGINE_LIST_LENGTH);
	sys_write32(TENSOR_ENGINE_COMMAND_RUN, config->base + TENSOR_ENGINE_COMMAND);
}

int tensor_engine_finished(const struct device *dev, uint32_t *failed_at)
{
	const struct tensor_engine_config *config = dev->config;
	uint32_t status = sys_read32(config->base + TENSOR_ENGINE_STATUS);

	if ((status & TENSOR_ENGINE_STATUS_BUSY) != 0) {
		return -EBUSY;
	}
	if ((status & TENSOR_ENGINE_STATUS_ERROR) != 0) {
		*failed_at = sys_read32(config->base + TENSOR_ENGINE_FAILED_AT);
		return -EIO;
	}
	return 0;
}

void tensor_engine_abort(const struct device *dev)
{
	const struct tensor_engine_config *config = dev->config;

	sys_write32(TENSOR_ENGINE_COMMAND_ABORT, config->base + TENSOR_ENGINE_COMMAND);
}

uint32_t tensor_engine_fault(const struct device *dev)
{
	const struct tensor_engine_config *config = dev->config;

	return sys_read32(config->base + TENSOR_ENGINE_FAULT);
}

#define TENSOR_ENGINE_DEFINE(n)                                                                    \
	static const struct tensor_engine_config tensor_engine_config##n = {                       \
		.base = DT_INST_REG_ADDR(n),                                                       \
	};                                                                                         \
	DEVICE_DT_INST_DEFINE(n, NULL, NULL, NULL, &tensor_engine_config##n, POST_KERNEL,          \
			      CONFIG_KERNEL_INIT_PRIORITY_DEVICE, NULL);

DT_INST_FOREACH_STATUS_OKAY(TENSOR_ENGINE_DEFINE)
