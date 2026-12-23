#include "socpuppet/core/pcie_root_port_registers.h"

#include <array>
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
constexpr std::uint64_t kCommand = 0x04;
constexpr std::uint64_t kRevisionAndClass = 0x08;
constexpr std::uint64_t kHeaderType = 0x0E;
constexpr std::uint64_t kBusNumbers = 0x18;
constexpr std::uint64_t kIoBaseAndLimit = 0x1C;
constexpr std::uint64_t kMemoryBase = 0x20;
constexpr std::uint64_t kMemoryLimit = 0x22;
constexpr std::uint64_t kPrefetchableBaseAndLimit = 0x24;
constexpr std::uint64_t kFirstCapability = 0x34;

// Capability identifiers.
constexpr std::uint8_t kPciExpress = 0x10;

// A root port, for the tests where who made it does not matter.
PcieRootPortRegisters ARootPort() {
  return PcieRootPortRegisters{{.vendor_id = 0x5350, .device_id = 0x5250}};
}

// A root port whose window the host has set from `base` to `limit`, as
// the registers hold them, with memory switched on.
PcieRootPortRegisters WithAWindow(std::uint16_t base, std::uint16_t limit) {
  constexpr std::uint16_t kMemory = 1U << 1U;
  PcieRootPortRegisters registers = ARootPort();
  WriteConfiguration<std::uint16_t>(registers, kMemoryBase, base);
  WriteConfiguration<std::uint16_t>(registers, kMemoryLimit, limit);
  WriteConfiguration<std::uint16_t>(registers, kCommand, kMemory);
  return registers;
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
  EXPECT_EQ((std::uint32_t{ReadConfiguration<std::uint16_t>(
                 registers, pci_express + 2U)} >>
             4U) &
                0xFU,
            kRootPort);
}

// 🎓 A bridge has a bus on each side. The host numbers the buses as it
// finds them and tells each bridge three numbers: the bus it is on
// (primary), the bus beneath it (secondary), and the last bus anywhere
// beneath it (subordinate).
TEST(WhenTheHostWritesARootPortsBusNumbers, ItKeepsThem) {
  constexpr std::array<std::uint8_t, 3> kPrimarySecondarySubordinate{0, 2, 3};
  PcieRootPortRegisters registers = ARootPort();

  registers.WriteConfiguration(kBusNumbers, kPrimarySecondarySubordinate);

  std::array<std::uint8_t, 3> numbers{};
  registers.ReadConfiguration(kBusNumbers, numbers);
  EXPECT_EQ(numbers, kPrimarySecondarySubordinate);
}

// 🎓 A bridge passes on the memory accesses inside its window, from its
// base to its limit. Each is a 16-bit register holding bits 31 to 20 of an
// address in its top twelve bits, so a window starts and ends on a whole
// MiB: the base's address is the first byte of its MiB, the limit's the
// last.
TEST(WhenTheHostWritesARootPortsMemoryWindow, ItKeepsItInWholeMiBs) {
  PcieRootPortRegisters registers = ARootPort();

  WriteConfiguration<std::uint16_t>(registers, kMemoryBase, 0x112A);
  WriteConfiguration<std::uint16_t>(registers, kMemoryLimit, 0x113F);

  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, kMemoryBase), 0x1120U);
  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, kMemoryLimit), 0x1130U);
}

// A host asks whether a bridge has the other two kinds of window by
// writing ones to their registers and reading back: zeros say it has
// neither, and the host puts nothing there.
TEST(WhenTheHostWritesOnesToARootPortsIoAndPrefetchableWindows,
     TheyReadBackAsZerosForItHasNeither) {
  PcieRootPortRegisters registers = ARootPort();

  WriteConfiguration<std::uint16_t>(registers, kIoBaseAndLimit, 0xFFFF);
  WriteConfiguration<std::uint32_t>(registers, kPrefetchableBaseAndLimit,
                                    0xFFFF'FFFF);

  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, kIoBaseAndLimit), 0U);
  EXPECT_EQ(
      ReadConfiguration<std::uint32_t>(registers, kPrefetchableBaseAndLimit),
      0U);
}

// The window 0x1120_0000 to 0x112F_FFFF: one MiB.
TEST(WhenAnAccessRunsPastTheEndOfARootPortsWindow, ThePortDoesNotPassItOn) {
  const PcieRootPortRegisters registers = WithAWindow(0x1120, 0x1120);

  EXPECT_TRUE(registers.ForwardsMemory(0x112F'FFFC, 4));
  EXPECT_FALSE(registers.ForwardsMemory(0x112F'FFFE, 4));
}

// 🎓 A host closes a bridge's window it has no use for by putting its base
// above its limit.
TEST(WhenARootPortsBaseIsAboveItsLimit, ThePortPassesNothingOn) {
  const PcieRootPortRegisters registers = WithAWindow(0xFFF0, 0x0000);

  EXPECT_FALSE(registers.ForwardsMemory(0x0000'0000, 4));
  EXPECT_FALSE(registers.ForwardsMemory(0xFFF0'0000, 4));
}

}  // namespace socpuppet
