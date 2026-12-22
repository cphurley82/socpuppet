#ifndef SOCPUPPET_CORE_PCIE_BRIDGE_REGISTERS_H_
#define SOCPUPPET_CORE_PCIE_BRIDGE_REGISTERS_H_

#include <cstddef>
#include <cstdint>
#include <span>

#include "socpuppet/core/pcie_configuration_space.h"

namespace socpuppet {

// The registers of a PCIe bridge, with no simulator attached: a root port,
// or either kind of port of a switch.
//
// 🎓 A bridge joins two buses. It is a function on the one nearer the host,
// with a type 1 header, and has the other beneath it. The host tells it two
// things, as it finds and places what is beneath:
//
//   - Which buses are beneath it, as three numbers: the bus it is on
//     (primary), the bus right beneath it (secondary), and the last bus
//     anywhere beneath it (subordinate).
//   - Which memory addresses are beneath it: its memory window, from a
//     base to a limit, in whole MiBs.
//
// It has no window for I/O or for prefetchable memory, and says so as a
// bridge does, by reading back zeros where the host writes their bases.
//
//   primary bus:  the bridge ──▶ secondary bus: what is beneath
//                 base, limit: its registers are in here
//
// The layout is written from public descriptions of it (Zephyr's
// include/zephyr/drivers/pcie/pcie.h, and Linux's
// include/uapi/linux/pci_regs.h), since the PCI specifications themselves
// are not free to read. It makes no claim to conform to them.
class PcieBridgeRegisters {
 public:
  // Who made the bridge, and which of their devices it is.
  struct Identity {
    std::uint16_t vendor_id = 0;
    std::uint16_t device_id = 0;
  };

  // `type` is what kind of bridge its PCI Express capability says it is.
  PcieBridgeRegisters(const Identity& identity,
                      PcieConfigurationSpace::PciExpressType type);

  // Reads from configuration space. Whatever is past its end reads as
  // zeros.
  void ReadConfiguration(std::uint64_t offset,
                         std::span<std::uint8_t> out) const;

  // Writes to configuration space. Only the bits the host is allowed to
  // change take the new value, and a write past the end changes nothing.
  void WriteConfiguration(std::uint64_t offset,
                          std::span<const std::uint8_t> in);

  // The bus right beneath the bridge, as the host numbered it: 0 until it has.
  std::uint8_t SecondaryBus() const;

  // Whether the bridge passes down a configuration access to bus `bus`:
  // whether it is one of those the host has said are beneath the bridge.
  // Until the host has, none is.
  bool ForwardsConfiguration(std::uint8_t bus) const;

  // Whether the bridge passes down a memory access of `length` bytes at
  // `address`: whether the host has switched memory on, and the whole
  // access is inside the bridge's window.
  bool ForwardsMemory(std::uint64_t address, std::size_t length) const;

  // Whether the bridge passes up what comes from beneath (DMA, and
  // interrupt messages): whether the host has let it be a bus master.
  bool IsBusMaster() const;

 private:
  PcieConfigurationSpace configuration_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PCIE_BRIDGE_REGISTERS_H_
