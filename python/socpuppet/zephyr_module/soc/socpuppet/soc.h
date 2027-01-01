/*
 * What a driver gets when it includes <soc.h>: the definitions that are
 * particular to one SoC. Everything a driver needs to know about a
 * socpuppet SoC is in the devicetree, and this file only says where to
 * look for what a driver of Zephyr's asks it by name.
 *
 * The file is here because some of Zephyr's drivers include it whether
 * they use it or not, its NVMe driver among them.
 */

#ifndef SOCPUPPET_SOC_H_
#define SOCPUPPET_SOC_H_

/*
 * The clock SiFive's peripheral drivers count in, which a SiFive SoC
 * defines here. A socpuppet board gives its SPI controller, and its I2C
 * controller, a fixed clock in the devicetree. They run at one rate, and this
 * is it, read from the node of whichever the board has: a board with neither
 * has no such rate here.
 */
#define SIFIVE_PERIPHERAL_CLOCK_FREQUENCY                                                          \
	DT_PROP(DT_CLOCKS_CTLR(COND_CODE_1(DT_HAS_COMPAT_STATUS_OKAY(sifive_spi0),                 \
					   (DT_COMPAT_GET_ANY_STATUS_OKAY(sifive_spi0)),           \
					   (DT_COMPAT_GET_ANY_STATUS_OKAY(sifive_i2c0)))),         \
		clock_frequency)

#endif /* SOCPUPPET_SOC_H_ */
