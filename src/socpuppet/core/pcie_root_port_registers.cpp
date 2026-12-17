#include "socpuppet/core/pcie_root_port_registers.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>

namespace socpuppet {

namespace {

// Offsets in a bridge's configuration space, and what is there.
constexpr std::size_t kVendorId = 0x00;
constexpr std::size_t kDeviceId = 0x02;
constexpr std::size_t kRevisionAndClass = 0x08;
// A bridge from one PCI bus to another: class 06, subclass 04, and no
// programming interface.
constexpr std::uint32_t kPciToPciBridge = 0x06'04'00;
constexpr std::size_t kHeaderType = 0x0E;
constexpr std::uint8_t kType1 = 0x01;
// The three bus numbers, a byte each: the bus the port is on (primary),
// the one beneath it (secondary), and the last one anywhere beneath it
// (subordinate).
constexpr std::size_t kBusNumbers = 0x18;
constexpr std::uint32_t kEveryBusNumber = 0xFF'FF'FF;
// The memory window: the first and the last MiB of it, as bits 31 to 20 of
// an address in the top twelve bits of each register. The other kinds of
// window, for I/O and for prefetchable memory, read as zeros whatever the
// host writes, which tells the host this port has neither.
constexpr std::size_t kMemoryBase = 0x20;
constexpr std::size_t kMemoryLimit = 0x22;
constexpr std::uint16_t kWholeMiBs = 0xFFF0;

// The PCI Express capability: its identifier, and how long it is after
// its header, as version 2 of it lays it out.
constexpr std::uint8_t kPciExpressIdentifier = 0x10;
constexpr std::size_t kPciExpressRegisters = 0x3A;
// Its first register says which version it is, in bits 3 to 0, and what
// kind of port, in bits 7 to 4.
constexpr std::uint16_t kVersion2 = 0x2;
constexpr std::uint16_t kRootPort = 0x4U << 4U;

}  // namespace

PcieRootPortRegisters::PcieRootPortRegisters(const Identity& identity) {
  configuration_.Store(kVendorId, identity.vendor_id);
  configuration_.Store(kDeviceId, identity.device_id);
  // The class code is the three bytes above the revision.
  configuration_.Store(kRevisionAndClass, kPciToPciBridge << 8U);
  configuration_.Store(kHeaderType, kType1);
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

}  // namespace socpuppet
