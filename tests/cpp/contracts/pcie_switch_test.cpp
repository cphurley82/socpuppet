#include <cstdint>
#include <stdexcept>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

#include "socpuppet/models/builtin_components.h"
#include "socpuppet/platform/platform.h"
#include "tests/cpp/contracts/pcie_switch_contract.h"
#include "tests/cpp/support/pcie_host.h"

namespace {

constexpr PciAddress kRootPort{.bus = 0, .device = 0, .function = 0};
constexpr std::uint32_t kBoth =
    PcieHost::kMemoryDecoding | PcieHost::kBusMastering;

// Has a bridge pass on the buses from `secondary` to `last` and what falls
// in `window`, and be a bus master.
void BringUpBridge(PcieHost& host, PciAddress bridge, std::uint8_t secondary,
                   std::uint8_t last, PcieWindow window) {
  host.NumberBuses(bridge, bridge.bus, secondary, last);
  host.OpenMemoryWindow(bridge, window.base, window.limit);
  host.Command(bridge, kBoth);
}

// The switch right beneath the root port, on bus 1.
struct BeneathTheRootPortRig {
  static constexpr std::uint8_t kBus = 1;
  static void AddTheSwitch(socpuppet::Platform& platform) {
    platform.Add("switch", "pcie_switch", {{"devices", 3}});
    platform.Bind("host.rc.to_device", "switch.from_host");
    platform.Bind("switch.to_host", "host.rc.from_device");
  }
  static void BringUpWhatIsAbove(PcieHost& host, std::uint8_t last_bus,
                                 PcieWindow window) {
    BringUpBridge(host, kRootPort, kBus, last_bus, window);
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(BeneathTheRootPort, PcieSwitchContract,
                               ::testing::Types<BeneathTheRootPortRig>);

// Whose the ports are, socpuppet's ("SP"), and which kind: a switch's
// upstream port ("SU") or a downstream one ("SD").
using WhenTheHostReadsTheIdsOfAPcieSwitchsPorts =
    PcieSwitchContract<BeneathTheRootPortRig>;
TEST_F(WhenTheHostReadsTheIdsOfAPcieSwitchsPorts, ItGetsSocpuppetsSwitchs) {
  PcieHost::Identity upstream;
  PcieHost::Identity downstream;

  Run([&](PcieHost& host) {
    upstream = host.IdsOf(kUpstreamPort);
    downstream = host.IdsOf(kSecondPort);
  });

  EXPECT_EQ(upstream.vendor, 0x5350U);
  EXPECT_EQ(upstream.device, 0x5355U);
  EXPECT_EQ(downstream.vendor, 0x5350U);
  EXPECT_EQ(downstream.device, 0x5344U);
}

// 🎓 Switches go beneath switches, which is how a server fans out to more
// devices than one has ports for. The switch is beneath the second
// downstream port of another, whose first has nothing beneath:
//
//   bus 0: root port ══ bus 1: outer upstream port
//          bus 2: ├─ outer downstream port 0 ══ bus 3: nothing
//                 └─ outer downstream port 1 ══ bus 4: the switch
struct BeneathAnotherSwitchRig {
  static constexpr std::uint8_t kBus = 4;
  static void AddTheSwitch(socpuppet::Platform& platform) {
    platform.Add("outer", "pcie_switch", {{"devices", 2}});
    platform.Add("switch", "pcie_switch", {{"devices", 3}});
    platform.Bind("host.rc.to_device", "outer.from_host");
    platform.Bind("outer.to_host", "host.rc.from_device");
    platform.Bind("outer.to_device1", "switch.from_host");
    platform.Bind("switch.to_host", "outer.from_device1");
  }
  static void BringUpWhatIsAbove(PcieHost& host, std::uint8_t last_bus,
                                 PcieWindow window) {
    constexpr PciAddress kOuterUpstreamPort{.bus = 1, .device = 0};
    constexpr PciAddress kOuterPort0{.bus = 2, .device = 0};
    constexpr PciAddress kOuterPort1{.bus = 2, .device = 1};
    BringUpBridge(host, kRootPort, 1, last_bus, window);
    BringUpBridge(host, kOuterUpstreamPort, 2, last_bus, window);
    host.NumberBuses(kOuterPort0, 2, 3, 3);
    BringUpBridge(host, kOuterPort1, kBus, last_bus, window);
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(BeneathAnotherSwitch, PcieSwitchContract,
                               ::testing::Types<BeneathAnotherSwitchRig>);

// 🎓 The downstream ports are the devices of the bus inside the switch, and a
// bus has room for 32.
TEST(WhenASwitchIsGivenMoreDownstreamPortsThanItsBusHasRoomFor, ItIsRefused) {
  socpuppet::Platform platform{socpuppet::BuiltinComponents()};

  EXPECT_THAT([&] { platform.Add("switch", "pcie_switch", {{"devices", 33}}); },
              ::testing::ThrowsMessage<std::invalid_argument>(
                  ::testing::HasSubstr("devices")));
}

TEST(WhenASwitchIsGivenNoDownstreamPorts, ItIsRefused) {
  socpuppet::Platform platform{socpuppet::BuiltinComponents()};

  EXPECT_THAT([&] { platform.Add("switch", "pcie_switch", {{"devices", 0}}); },
              ::testing::ThrowsMessage<std::invalid_argument>(
                  ::testing::HasSubstr("devices")));
}

}  // namespace
