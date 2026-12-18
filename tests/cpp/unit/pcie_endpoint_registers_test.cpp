#include "socpuppet/core/pcie_endpoint_registers.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

#include "tests/cpp/support/configuration_space_reader.h"

namespace socpuppet {

namespace {

using ::testing::ElementsAre;
using Owner = PcieEndpointRegisters::Owner;

// Offsets in configuration space.
constexpr std::uint64_t kIds = 0x00;
constexpr std::uint64_t kCommand = 0x04;
constexpr std::uint64_t kBar0 = 0x10;
constexpr std::uint64_t kEndOfConfigurationSpace = 0x1000;

// An endpoint for a function with 0x2000 bytes of registers and two
// interrupt vectors, placed at `base` with memory decoding on.
PcieEndpointRegisters PlacedAt(std::uint32_t base) {
  PcieEndpointRegisters registers{
      {.vendor_id = 0x5350, .device_id = 0xC0DE, .class_code = 0x010802},
      /*function_size=*/0x2000,
      /*vectors=*/2};
  const std::array<std::uint8_t, 4> place{
      static_cast<std::uint8_t>(base),
      static_cast<std::uint8_t>(base >> 8U),
      static_cast<std::uint8_t>(base >> 16U),
      static_cast<std::uint8_t>(base >> 24U),
  };
  registers.WriteConfiguration(kBar0, place);
  // Memory decoding is bit 1 of the command register.
  registers.WriteConfiguration(kCommand, std::array<std::uint8_t, 2>{0x02, 0});
  return registers;
}

// Capability identifiers.
constexpr std::uint8_t kPowerManagement = 0x01;
constexpr std::uint8_t kMsix = 0x11;
constexpr std::uint8_t kPciExpress = 0x10;

// Where the host finds the capability with this identifier, or 0.
std::uint64_t Find(const PcieEndpointRegisters& registers,
                   std::uint8_t identifier) {
  std::array<std::uint8_t, 1> next{};
  registers.ReadConfiguration(0x34, next);
  while (next[0] != 0) {
    std::array<std::uint8_t, 2> header{};
    registers.ReadConfiguration(next[0], header);
    if (header[0] == identifier) return next[0];
    next[0] = header[1];
  }
  return 0;
}

// Offsets in the PCI Express capability, from its start.
constexpr std::uint64_t kExpressCapabilities = 0x02;
constexpr std::uint64_t kDeviceControl = 0x08;
constexpr std::uint64_t kLinkCapabilities = 0x0C;
constexpr std::uint64_t kLinkStatus = 0x12;

}  // namespace

TEST(WhenAnEndpointIsMade, ItsCapabilitiesAreMsixAndPciExpress) {
  const PcieEndpointRegisters registers = PlacedAt(0x4001'0000);

  EXPECT_THAT(CapabilitiesOf(registers), ElementsAre(kMsix, kPciExpress));
}

TEST(WhenTheHostReadsThePciExpressCapability, ItIsAnEndpointOfVersion2) {
  const PcieEndpointRegisters registers = PlacedAt(0x4001'0000);
  const std::uint64_t express = Find(registers, kPciExpress);

  const auto capabilities = ReadConfiguration<std::uint16_t>(
      registers, express + kExpressCapabilities);

  // Version in bits 3 to 0, and the kind of function in bits 7 to 4: 0 is
  // an endpoint.
  EXPECT_EQ(capabilities & 0xFFU, 0x02U);
}

TEST(WhenTheHostReadsThePciExpressCapability, TheLinkIsUpAtOneSpeedAndWidth) {
  const PcieEndpointRegisters registers = PlacedAt(0x4001'0000);
  const std::uint64_t express = Find(registers, kPciExpress);

  // Speed in bits 3 to 0 (1 is 2.5 GT/s), width in bits 9 to 4 (x1).
  EXPECT_EQ((ReadConfiguration<std::uint32_t>(registers,
                                              express + kLinkCapabilities) &
             0x3FFU),
            0x011U);
  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, express + kLinkStatus),
            0x0011U);
}

TEST(WhenTheHostWritesThePciExpressLinkRegisters, TheyKeepTheirValues) {
  PcieEndpointRegisters registers = PlacedAt(0x4001'0000);
  const std::uint64_t express = Find(registers, kPciExpress);

  WriteConfiguration<std::uint32_t>(registers, express + kLinkCapabilities,
                                    0xFFFF'FFFF);
  WriteConfiguration<std::uint16_t>(registers, express + kLinkStatus, 0xFFFF);

  EXPECT_EQ((ReadConfiguration<std::uint32_t>(registers,
                                              express + kLinkCapabilities) &
             0x3FFU),
            0x011U);
  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, express + kLinkStatus),
            0x0011U);
}

TEST(WhenTheHostWritesDeviceControl, ItReadsBackWhatItWrote) {
  PcieEndpointRegisters registers = PlacedAt(0x4001'0000);
  const std::uint64_t express = Find(registers, kPciExpress);

  // Linux sets the maximum payload and the largest read request.
  WriteConfiguration<std::uint16_t>(registers, express + kDeviceControl,
                                    0x2010);

  EXPECT_EQ(
      ReadConfiguration<std::uint16_t>(registers, express + kDeviceControl),
      0x2010U);
}

TEST(WhenTheHostWritesToMsixBesidePciExpress, MsixStillWorks) {
  PcieEndpointRegisters registers = PlacedAt(0x4001'0000);
  const std::uint64_t msix = Find(registers, kMsix);

  WriteConfiguration<std::uint16_t>(registers, msix + 2, 0xFFFF);

  // Enabled and every vector masked (bits 15 and 14), still two vectors.
  EXPECT_EQ(ReadConfiguration<std::uint16_t>(registers, msix + 2), 0xC001U);
}

TEST(WhenACapabilityIsAdded, TheHostFindsItAfterThoseThere) {
  PcieEndpointRegisters registers = PlacedAt(0x4001'0000);

  registers.AddCapability(kPowerManagement,
                          std::array<std::uint8_t, 2>{0x03, 0x00});

  EXPECT_THAT(CapabilitiesOf(registers),
              ElementsAre(kMsix, kPciExpress, kPowerManagement));
}

TEST(WhenACapabilityIsAdded, TheHostReadsItsRegistersAfterItsHeader) {
  PcieEndpointRegisters registers = PlacedAt(0x4001'0000);

  const std::uint64_t offset = registers.AddCapability(
      kPowerManagement, std::array<std::uint8_t, 2>{0x03, 0x5A});

  std::array<std::uint8_t, 2> after_the_header{};
  registers.ReadConfiguration(offset + 2, after_the_header);
  EXPECT_THAT(after_the_header, ElementsAre(0x03, 0x5A));
}

TEST(WhenTheHostWritesToAnAddedCapability, ItKeepsItsValues) {
  PcieEndpointRegisters registers = PlacedAt(0x4001'0000);
  const std::uint64_t offset = registers.AddCapability(
      kPowerManagement, std::array<std::uint8_t, 2>{0x03, 0x5A});

  registers.WriteConfiguration(
      offset, std::array<std::uint8_t, 4>{0xFF, 0xFF, 0xFF, 0xFF});

  EXPECT_THAT(CapabilitiesOf(registers),
              ElementsAre(kMsix, kPciExpress, kPowerManagement));
  std::array<std::uint8_t, 2> after_the_header{};
  registers.ReadConfiguration(offset + 2, after_the_header);
  EXPECT_THAT(after_the_header, ElementsAre(0x03, 0x5A));
}

TEST(WhenTheHostWritesToTheIds, TheyKeepTheirValues) {
  PcieEndpointRegisters registers = PlacedAt(0x4001'0000);

  registers.WriteConfiguration(
      kIds, std::array<std::uint8_t, 4>{0xFF, 0xFF, 0xFF, 0xFF});

  std::array<std::uint8_t, 4> ids{};
  registers.ReadConfiguration(kIds, ids);
  EXPECT_EQ(ids, (std::array<std::uint8_t, 4>{0x50, 0x53, 0xDE, 0xC0}));
}

TEST(WhenAReadStartsPastTheEndOfConfigurationSpace, ItReadsAsZeros) {
  const PcieEndpointRegisters registers = PlacedAt(0x4001'0000);
  std::array<std::uint8_t, 4> beyond{0xAA, 0xAA, 0xAA, 0xAA};

  registers.ReadConfiguration(kEndOfConfigurationSpace, beyond);

  EXPECT_EQ(beyond, (std::array<std::uint8_t, 4>{0, 0, 0, 0}));
}

TEST(WhenAnAccessStartsInTheFunctionsRegistersAndRunsIntoTheTable,
     ItIsNobodys) {
  // The function's registers end at 0x2000, where the MSI-X table begins.
  const PcieEndpointRegisters registers = PlacedAt(0x4001'0000);

  EXPECT_EQ(registers.Decode(0x4001'0000 + 0x1FFE, 4).owner, Owner::kNobody);
}

TEST(WhenAnAccessIsBelowWhereBar0Points, ItIsNobodys) {
  const PcieEndpointRegisters registers = PlacedAt(0x4001'0000);

  EXPECT_EQ(registers.Decode(0x4000'FFFC, 4).owner, Owner::kNobody);
}

}  // namespace socpuppet
