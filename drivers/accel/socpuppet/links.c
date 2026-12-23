// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * The interrupt that says a scale-up link has changed, for programs.
 *
 * The scale-up switch, and the forwarder of a card joined to its
 * neighbours, interrupt when a port's link changes. What to do about it is
 * a fabric manager's to know, and that is a program: it maps the registers
 * through sysfs, turns the interrupt on there, and reads there which link it
 * was. All it needs of the kernel is to be woken, which is what UIO, the
 * kernel's framework for a device whose driver is a program, is for.
 *
 * So each such function has a UIO device, /dev/uioN, which sysfs lists in
 * the function's own directory, uio/uioN. It is readable once the function
 * has interrupted, and any number of programs may wait on it.
 */

#include <linux/device.h>
#include <linux/interrupt.h>
#include <linux/pci.h>
#include <linux/uio_driver.h>

#include "socpuppet.h"

/*
 * No register is touched: a message is sent once for however many links
 * changed, and which they were stays in the registers for the program.
 */
static irqreturn_t sp_links_interrupt(int irq, struct uio_info *links)
{
	return IRQ_HANDLED;
}

int devm_sp_links_register(struct pci_dev *pdev, unsigned int vector)
{
	struct uio_info *links;

	links = devm_kzalloc(&pdev->dev, sizeof(*links), GFP_KERNEL);
	if (!links)
		return -ENOMEM;
	links->name = "socpuppet-links";
	links->version = "1";
	links->irq = pci_irq_vector(pdev, vector);
	links->handler = sp_links_interrupt;
	return devm_uio_register_device(&pdev->dev, links);
}
