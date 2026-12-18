/*
 * Zephyr's driver for the tensor engine of socpuppet's accelerator card.
 * The registers are in <socpuppet/regs/tensor_engine.h>, which is
 * generated from the engine's register map, and
 * docs/models/tensor-engine.md in socpuppet says what they do.
 */

#define DT_DRV_COMPAT socpuppet_tensor_engine

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/sys/sys_io.h>

#include <socpuppet/drivers/tensor_engine.h>
#include <socpuppet/regs/tensor_engine.h>

#include "../command_device.h"

struct tensor_engine_config {
	mm_reg_t base;
};

int tensor_engine_run(const struct device *dev, const void *list, uint32_t steps,
		      uint32_t *failed_at)
{
	const struct tensor_engine_config *config = dev->config;

	sys_write32((uint32_t)(uintptr_t)list, config->base + TENSOR_ENGINE_LIST_ADDRESS);
	sys_write32(steps, config->base + TENSOR_ENGINE_LIST_LENGTH);
	int done = command_device_do(config->base, TENSOR_ENGINE_COMMAND_RUN);

	if (done != 0) {
		*failed_at = sys_read32(config->base + TENSOR_ENGINE_FAILED_AT);
	}
	return done;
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
