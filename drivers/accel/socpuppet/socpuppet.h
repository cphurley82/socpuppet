/* SPDX-License-Identifier: GPL-2.0-only OR MIT */
/*
 * What the module's files share: the drivers of the accelerator card
 * (card.c) and of the scale-up switch (switch.c), and what both do for the
 * programs that wait for a scale-up link to change (links.c).
 */

#ifndef SOCPUPPET_H_
#define SOCPUPPET_H_

#include <linux/pci.h>

/* The vendor ID of all the puppet's functions, as socpuppet.boards. */
#define SP_VENDOR_ID		0x5350

/*
 * Have the function's MSI-X vector @vector, which says a scale-up link has
 * changed, wake the programs that wait for it, until the driver lets go of
 * the function. The function's vectors are allocated.
 */
int devm_sp_links_register(struct pci_dev *pdev, unsigned int vector);

extern struct pci_driver sp_switch_driver;

#endif /* SOCPUPPET_H_ */
