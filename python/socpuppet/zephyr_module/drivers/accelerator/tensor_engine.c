/*
 * Zephyr's driver for the tensor engine of socpuppet's accelerator card.
 * The registers are in <socpuppet/regs/tensor_engine.h>, which is
 * generated from the engine's register map, and
 * docs/models/tensor-engine.md in socpuppet says what they do.
 */

#define DT_DRV_COMPAT socpuppet_tensor_engine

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

void tensor_engine_abort(const struct device *dev)
{
	const struct tensor_engine_config *config = dev->config;

	sys_write32(TENSOR_ENGINE_COMMAND_ABORT, config->base + TENSOR_ENGINE_COMMAND);
}

void tensor_engine_ask(const struct device *dev, struct tensor_engine_word *word)
{
	const struct tensor_engine_config *config = dev->config;

	*word = (struct tensor_engine_word){
		.status = sys_read32(config->base + TENSOR_ENGINE_STATUS),
	};
	if ((word->status & TENSOR_ENGINE_STATUS_ERROR) != 0) {
		word->failed_at = sys_read32(config->base + TENSOR_ENGINE_FAILED_AT);
		word->fault = sys_read32(config->base + TENSOR_ENGINE_FAULT);
	}
}

uint32_t tensor_engine_progress(const struct device *dev)
{
	const struct tensor_engine_config *config = dev->config;

	return sys_read32(config->base + TENSOR_ENGINE_PROGRESS);
}

uint32_t tensor_engine_read_registers(const struct device *dev,
				      uint32_t registers[TENSOR_ENGINE_REGISTERS])
{
	const struct tensor_engine_config *config = dev->config;

	for (uint32_t i = 0; i < TENSOR_ENGINE_REGISTERS; i++) {
		registers[i] = sys_read32(config->base + i * sizeof(uint32_t));
	}
	return config->base;
}

void tensor_engine_hold_in_reset(const struct device *dev)
{
	const struct tensor_engine_config *config = dev->config;

	sys_write32(TENSOR_ENGINE_RESET_HELD, config->base + TENSOR_ENGINE_RESET);
}

void tensor_engine_reset(const struct device *dev)
{
	const struct tensor_engine_config *config = dev->config;

	tensor_engine_hold_in_reset(dev);
	sys_write32(0, config->base + TENSOR_ENGINE_RESET);
	tensor_engine_start(dev, NULL, 0);
}

bool tensor_engine_is_well(const struct device *dev)
{
	const struct tensor_engine_config *config = dev->config;

	/* Done would be as wrong an answer as none. */
	return sys_read32(config->base + TENSOR_ENGINE_STATUS) == TENSOR_ENGINE_STATUS_ERROR;
}

#define TENSOR_ENGINE_DEFINE(n)                                                                    \
	static const struct tensor_engine_config tensor_engine_config##n = {                       \
		.base = DT_INST_REG_ADDR(n),                                                       \
	};                                                                                         \
	DEVICE_DT_INST_DEFINE(n, NULL, NULL, NULL, &tensor_engine_config##n, POST_KERNEL,          \
			      CONFIG_KERNEL_INIT_PRIORITY_DEVICE, NULL);

DT_INST_FOREACH_STATUS_OKAY(TENSOR_ENGINE_DEFINE)
