#ifndef SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_
#define SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_

#include <cstddef>
#include <cstdint>
#include <span>

#include "socpuppet/core/pcie_configuration_space.h"

namespace socpuppet {

// The registers of a PCIe root port, with no simulator attached.
//
// 🎓 A root port is where one PCIe link leaves the root complex. To the
// host it is a bridge from one bus to another, a function on bus 0 of the
// root complex with a type 1 header, and the device on its link is on a
// bus of its own beneath it. The host tells the port two things, as it
// finds and places what is beneath:
//
//   - Which buses are beneath it, as three numbers: the bus it is on
//     (primary), the bus on its link (secondary), and the last bus
//     anywhere beneath it (subordinate).
//   - Which memory addresses are beneath it: its memory window, from a
//     base to a limit, in whole MiBs.
//
// It has no window for I/O or for prefetchable memory, and says so as a
// bridge does, by reading back zeros where the host writes their bases.
//
//   bus 0:  root port ── its link ──▶ bus 1: the device, device 0
//           base, limit: the device's registers are in here
//
// The layout is written from public descriptions of it (Zephyr's
// include/zephyr/drivers/pcie/pcie.h, and Linux's
// include/uapi/linux/pci_regs.h), since the PCI specifications themselves
// are not free to read. It makes no claim to conform to them.
class PcieRootPortRegisters {
 public:
  // Who made the port, and which of their devices it is.
  struct Identity {
    std::uint16_t vendor_id = 0;
    std::uint16_t device_id = 0;
  };

  explicit PcieRootPortRegisters(const Identity& identity);

  // Reads from configuration space. Whatever is past its end reads as
  // zeros.
  void ReadConfiguration(std::uint64_t offset,
                         std::span<std::uint8_t> out) const;

  // Writes to configuration space. Only the bits the host is allowed to
  // change take the new value, and a write past the end changes nothing.
  void WriteConfiguration(std::uint64_t offset,
                          std::span<const std::uint8_t> in);

  // The bus on the port's link, as the host numbered it: 0 until it has.
  std::uint8_t SecondaryBus() const;

  // Whether the port passes a memory access of `length` bytes at `address`
  // down its link: whether the host has switched memory on, and the whole
  // access is inside the port's window.
  bool ForwardsMemory(std::uint64_t address, std::size_t length) const;

  // Whether the port passes up what its device sends (DMA, and interrupt
  // messages): whether the host has let it be a bus master.
  bool IsBusMaster() const;

 private:
  PcieConfigurationSpace configuration_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_
