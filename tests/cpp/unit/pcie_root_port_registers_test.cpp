#include "socpuppet/core/pcie_root_port_registers.h"

#include <cstdint>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

#include "tests/cpp/support/configuration_space_reader.h"

namespace socpuppet {

namespace {

using ::testing::ElementsAre;

// Offsets in a bridge's configuration space.
constexpr std::uint64_t kVendorId = 0x00;
constexpr std::uint64_t kDeviceId = 0x02;
constexpr std::uint64_t kRevisionAndClass = 0x08;
constexpr std::uint64_t kHeaderType = 0x0E;
constexpr std::uint64_t kFirstCapability = 0x34;

// Capability identifiers.
constexpr std::uint8_t kPciExpress = 0x10;

// A root port, for the tests where who made it does not matter.
PcieRootPortRegisters ARootPort() {
  return PcieRootPortRegisters{{.vendor_id = 0x5350, .device_id = 0x5250}};
}

}  // namespace

TEST(WhenARootPortIsMade, ItSaysWhoMadeItAndWhichDeviceItIs) {
  const PcieRootPortRegisters registers{
      {.vendor_id = 0x5350, .device_id = 0x5250}};

  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, kVendorId), 0x5350U);
  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, kDeviceId), 0x5250U);
}

// 🎓 A host tells a bridge from an endpoint by its header type, and what
// kind of bridge by its class: 06 04 00 is a bridge from one PCI bus to
// another.
TEST(WhenARootPortIsMade, ItSaysItIsABridgeFromOnePciBusToAnother) {
  const PcieRootPortRegisters registers = ARootPort();

  EXPECT_EQ(
      ReadConfiguration<std::uint32_t>(registers, kRevisionAndClass) >> 8U,
      0x06'04'00U);
  EXPECT_EQ(ReadConfiguration<std::uint8_t>(registers, kHeaderType), 0x01U);
}

// 🎓 What makes a bridge a PCI Express root port and not an old PCI
// bridge is its PCI Express capability, which says what kind of port it
// is in bits 7 to 4 of its first register: 4 is a root port.
TEST(WhenARootPortIsMade, ItsOneCapabilityIsPciExpressSayingRootPort) {
  constexpr std::uint16_t kRootPort = 0x4;
  const PcieRootPortRegisters registers = ARootPort();

  EXPECT_THAT(CapabilitiesOf(registers), ElementsAre(kPciExpress));
  const auto pci_express =
      ReadConfiguration<std::uint8_t>(registers, kFirstCapability);
  EXPECT_EQ(
      (ReadConfiguration<std::uint16_t>(registers, pci_express + 2U) >> 4U) &
          0xFU,
      kRootPort);
}

}  // namespace socpuppet
