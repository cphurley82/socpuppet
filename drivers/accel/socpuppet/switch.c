// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * The management function of socpuppet's scale-up switch.
 *
 * The switch joins the cards of a blade. Its registers, which are the
 * routes and each port's link, are a fabric manager's, a program that maps
 * them through sysfs. What a program cannot do is take an interrupt, so
 * this driver takes the function's one vector, which says a port's link has
 * changed, and has it wake the program: links.c says how.
 */

#include <linux/module.h>
#include <linux/pci.h>

#include "socpuppet.h"

/* The switch's device ID, as socpuppet.boards.scale_up. */
#define SP_SWITCH_DEVICE_ID	0x5ca1

static int sp_switch_probe(struct pci_dev *pdev, const struct pci_device_id *id)
{
	int ret;

	ret = pcim_enable_device(pdev);
	if (ret)
		return ret;
	/* An MSI-X message is a write of the function's to memory. */
	pci_set_master(pdev);
	ret = pci_alloc_irq_vectors(pdev, 1, 1, PCI_IRQ_MSIX);
	if (ret < 0)
		return ret;
	return devm_sp_links_register(pdev, 0);
}

static const struct pci_device_id sp_switch_ids[] = {
	{ PCI_DEVICE(SP_VENDOR_ID, SP_SWITCH_DEVICE_ID) },
	{ }
};
MODULE_DEVICE_TABLE(pci, sp_switch_ids);

struct pci_driver sp_switch_driver = {
	.name = "socpuppet_switch",
	.id_table = sp_switch_ids,
	.probe = sp_switch_probe,
};
