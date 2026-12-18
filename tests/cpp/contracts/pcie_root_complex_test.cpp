#include <cstdint>

#include <gtest/gtest.h>

#include "socpuppet/platform/platform.h"
#include "tests/cpp/contracts/pcie_root_complex_contract.h"
#include "tests/cpp/support/pcie_host.h"

namespace {

// The flat bus: the device is device 0 of the root complex's own bus, and
// the host has nothing to do before it finds it there.
struct FlatBusRig {
  static socpuppet::Config RootComplex(std::uint64_t mmio_base) {
    return {{"mmio_base", mmio_base}, {"devices", 1}};
  }
  static constexpr PciAddress kDevice{.bus = 0, .device = 0, .function = 0};
  // Device 1 of bus 0: there is a link for one device only.
  static constexpr PciAddress kNobody{.bus = 0, .device = 1, .function = 0};
  static void BringUp(PcieHost&, std::uint64_t) {}
};

INSTANTIATE_TYPED_TEST_SUITE_P(FlatBus, PcieRootComplexContract,
                               ::testing::Types<FlatBusRig>);

// Root ports: device 0 of bus 0 is the root port, and the device is on the
// bus beneath it, once the host has numbered that bus, opened the port's
// window and let it be a bus master.
struct RootPortsRig {
  static socpuppet::Config RootComplex(std::uint64_t mmio_base) {
    return {{"mmio_base", mmio_base}, {"devices", 1}, {"root_ports", 1}};
  }
  static constexpr PciAddress kRootPort{.bus = 0, .device = 0, .function = 0};
  static constexpr PciAddress kDevice{.bus = 1, .device = 0, .function = 0};
  // Device 1 of the bus beneath the port: a link has one device at its end.
  static constexpr PciAddress kNobody{.bus = 1, .device = 1, .function = 0};
  static void BringUp(PcieHost& host, std::uint64_t window) {
    constexpr std::uint64_t kMiB = 0x10'0000;
    host.NumberBuses(kRootPort, 0, kDevice.bus, kDevice.bus);
    host.OpenMemoryWindow(kRootPort, static_cast<std::uint32_t>(window),
                          static_cast<std::uint32_t>(window + kMiB - 1));
    host.Command(kRootPort,
                 PcieHost::kMemoryDecoding | PcieHost::kBusMastering);
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(RootPorts, PcieRootComplexContract,
                               ::testing::Types<RootPortsRig>);

}  // namespace
