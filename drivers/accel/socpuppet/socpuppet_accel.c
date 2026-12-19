// SPDX-License-Identifier: GPL-2.0-only OR MIT
/*
 * socpuppet's accelerator card, as a compute accelerator device.
 *
 * The card is a PCIe function with one BAR of registers and one MSI-X
 * vector. This driver binds it and registers it with the kernel's compute
 * accelerator subsystem, which gives it a device file, /dev/accel/accelN.
 */

#include <linux/module.h>
#include <linux/pci.h>

#include <drm/drm_accel.h>
#include <drm/drm_drv.h>
#include <drm/drm_gem.h>
#include <drm/drm_ioctl.h>

/* The card's vendor and device IDs, as socpuppet.boards.accelerator_card. */
#define SP_VENDOR_ID		0x5350
#define SP_DEVICE_ID		0xacc0

struct sp_card {
	struct drm_device drm;
};

DEFINE_DRM_ACCEL_FOPS(sp_fops);

static const struct drm_driver sp_driver = {
	.driver_features = DRIVER_GEM | DRIVER_COMPUTE_ACCEL,
	.name = "socpuppet_accel",
	.desc = "socpuppet's accelerator card",
	.fops = &sp_fops,
};

static int sp_probe(struct pci_dev *pdev, const struct pci_device_id *id)
{
	struct sp_card *card;
	int ret;

	card = devm_drm_dev_alloc(&pdev->dev, &sp_driver, struct sp_card, drm);
	if (IS_ERR(card))
		return PTR_ERR(card);
	ret = pcim_enable_device(pdev);
	if (ret)
		return ret;
	pci_set_drvdata(pdev, card);
	return drm_dev_register(&card->drm, 0);
}

static void sp_remove(struct pci_dev *pdev)
{
	struct sp_card *card = pci_get_drvdata(pdev);

	drm_dev_unplug(&card->drm);
}

static const struct pci_device_id sp_ids[] = {
	{ PCI_DEVICE(SP_VENDOR_ID, SP_DEVICE_ID) },
	{ }
};
MODULE_DEVICE_TABLE(pci, sp_ids);

static struct pci_driver sp_pci_driver = {
	.name = KBUILD_MODNAME,
	.id_table = sp_ids,
	.probe = sp_probe,
	.remove = sp_remove,
};
module_pci_driver(sp_pci_driver);

MODULE_DESCRIPTION("socpuppet's accelerator card, as a compute accelerator");
MODULE_LICENSE("Dual MIT/GPL");
