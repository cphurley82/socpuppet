#include "socpuppet/core/pcie_root_port_registers.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>

namespace socpuppet {

namespace {

// What a root port says it is: a bridge from one PCI bus to another
// (class 06, subclass 04, and no programming interface), whose first 64
// bytes are laid out as a bridge's are (type 1).
constexpr std::uint32_t kPciToPciBridge = 0x06'04'00;
constexpr std::uint8_t kType1 = 0x01;

// Offsets in a bridge's configuration space, and what is there.
//
// The command register, and its bits that have the port decode memory
// accesses and pass them down, and pass up what its device sends.
constexpr std::size_t kCommand = 0x04;
constexpr std::uint16_t kMemoryDecoding = 1U << 1U;
constexpr std::uint16_t kBusMastering = 1U << 2U;
// The three bus numbers, a byte each: the bus the port is on (primary),
// the one beneath it (secondary), and the last one anywhere beneath it
// (subordinate).
constexpr std::size_t kBusNumbers = 0x18;
constexpr std::size_t kSecondaryBus = 0x19;
constexpr std::uint32_t kEveryBusNumber = 0xFF'FF'FF;
// The memory window: the first and the last MiB of it, as bits 31 to 20 of
// an address in the top twelve bits of each register. The other kinds of
// window, for I/O and for prefetchable memory, read as zeros whatever the
// host writes, which tells the host this port has neither.
constexpr std::size_t kMemoryBase = 0x20;
constexpr std::size_t kMemoryLimit = 0x22;
constexpr std::uint16_t kWholeMiBs = 0xFFF0;
// How far into its MiB the limit's address is: to the MiB's last byte.
constexpr std::uint64_t kRestOfTheMiB = 0xF'FFFF;

// The PCI Express capability: its identifier, and how long it is after
// its header, as version 2 of it lays it out.
constexpr std::uint8_t kPciExpressIdentifier = 0x10;
constexpr std::size_t kPciExpressRegisters = 0x3A;
// Its first register says which version it is, in bits 3 to 0, and what
// kind of port, in bits 7 to 4.
constexpr std::uint16_t kVersion2 = 0x2;
constexpr std::uint16_t kRootPort = 0x4U << 4U;

}  // namespace

PcieRootPortRegisters::PcieRootPortRegisters(const Identity& identity)
    : configuration_({
          .vendor_id = identity.vendor_id,
          .device_id = identity.device_id,
          .class_code = kPciToPciBridge,
          .header_type = kType1,
      }) {
  configuration_.LetTheHostWrite(
      kCommand, std::uint16_t{kMemoryDecoding | kBusMastering});
  configuration_.LetTheHostWrite(kBusNumbers, kEveryBusNumber);
  configuration_.LetTheHostWrite(kMemoryBase, kWholeMiBs);
  configuration_.LetTheHostWrite(kMemoryLimit, kWholeMiBs);
  std::array<std::uint8_t, kPciExpressRegisters> pci_express{};
  pci_express[0] = kVersion2 | kRootPort;
  configuration_.AddCapability(kPciExpressIdentifier, pci_express);
}

void PcieRootPortRegisters::ReadConfiguration(
    std::uint64_t offset, std::span<std::uint8_t> out) const {
  configuration_.Read(offset, out);
}

void PcieRootPortRegisters::WriteConfiguration(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  configuration_.Write(offset, in);
}

std::uint8_t PcieRootPortRegisters::SecondaryBus() const {
  return configuration_.Load<std::uint8_t>(kSecondaryBus);
}

bool PcieRootPortRegisters::ForwardsMemory(std::uint64_t address,
                                           std::size_t length) const {
  if ((configuration_.Load<std::uint16_t>(kCommand) & kMemoryDecoding) == 0) {
    return false;
  }
  const std::uint64_t base =
      std::uint64_t{configuration_.Load<std::uint16_t>(kMemoryBase)} << 16U;
  const std::uint64_t limit =
      std::uint64_t{configuration_.Load<std::uint16_t>(kMemoryLimit)} << 16U |
      kRestOfTheMiB;
  return address >= base && address <= limit && length <= limit - address + 1;
}

bool PcieRootPortRegisters::IsBusMaster() const {
  return (configuration_.Load<std::uint16_t>(kCommand) & kBusMastering) != 0;
}

}  // namespace socpuppet
