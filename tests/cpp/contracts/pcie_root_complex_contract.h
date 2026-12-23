#ifndef TESTS_CPP_CONTRACTS_PCIE_ROOT_COMPLEX_CONTRACT_H_
#define TESTS_CPP_CONTRACTS_PCIE_ROOT_COMPLEX_CONTRACT_H_

#include <array>
#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "socpuppet/models/builtin_components.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/registry.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/pcie_host.h"
#include "tests/cpp/support/recording_target.h"
#include "tests/cpp/support/test_components.h"

// What a host and a device rely on of a PCIe root complex, however its
// devices are arranged: on its own bus (the flat bus), or each beneath a
// root port of its own.
//
//   host.driver ─▶ host.bus ─┬─▶ host.messages
//                     ▲      └─▶ host.rc (configuration and memory windows)
//                     └───────── host.rc (what the device sends up)
//   host.rc ══ device.endpoint ─▶ device.registers
//                     ▲
//                     └────────── device.function
//
// One PCIe endpoint is on the root complex's first link, with a RAM where
// its function's registers would be, and a test's hands on the function's
// DMA port. `host.messages` writes down everything that comes up.
//
// To hold a way of arranging the devices to this contract, write a rig
// for it and
//   INSTANTIATE_TYPED_TEST_SUITE_P(Mine, PcieRootComplexContract,
//                                  ::testing::Types<MyRig>);
// A rig says:
//   static socpuppet::Config RootComplex(std::uint64_t mmio_base);   the
//       root complex's parameters, with room for one device
//   static constexpr PciAddress kDevice;   where the host finds the device
//       once it has been brought up
//   static constexpr PciAddress kNobody;   a place on a bus the host can
//       reach where nobody is
//   static void BringUp(PcieHost&, std::uint64_t window);   what a host
//       does before it can find the device at kDevice and reach memory at
//       `window`, the start of the memory window. On the flat bus, nothing.
template <typename Rig>
class PcieRootComplexContract : public ::testing::Test {
 public:
  static constexpr std::uint64_t kMessagesBase = 0x2000'0000;
  static constexpr std::uint64_t kMessagesSize = 0x1000;
  // Room in the configuration window for two buses, the root complex's own
  // and one beneath it.
  static constexpr std::uint64_t kEcamBase = 0x3000'0000;
  static constexpr std::uint64_t kEcamSize = 0x20'0000;
  // And in the memory window for a whole MiB, the least a root port's
  // window can be.
  static constexpr std::uint64_t kWindowBase = 0x4000'0000;
  static constexpr std::uint64_t kWindowSize = 0x10'0000;
  // The endpoint, and what it says it is.
  static constexpr std::uint16_t kVendorId = 0x5350;
  static constexpr std::uint16_t kDeviceId = 0xC0DE;
  static constexpr std::uint32_t kClassCode = 0x01'08'02;
  static constexpr std::uint64_t kFunctionSize = 0x2000;

 protected:
  PcieRootComplexContract() {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    AddBusDriver(registry, "host_driver", [this](BusDriver& bus) {
      PcieHost host{bus, kEcamBase};
      host_(host);
    });
    AddBusDriver(registry, "function_driver",
                 [this](BusDriver& function) { function_(function); });
    AddRecordingTarget(registry, "recorder", messages_);
    platform_ = std::make_unique<socpuppet::Platform>(std::move(registry));
    socpuppet::Config root_complex = Rig::RootComplex(kWindowBase);
    platform_->Add("host.driver", "host_driver");
    platform_->Add("host.bus", "router",
                   {
                       {"inputs", 2},
                       {"outputs", 3},
                       {"out0.base", kEcamBase},
                       {"out0.size", kEcamSize},
                       {"out1.base", kWindowBase},
                       {"out1.size", kWindowSize},
                       {"out2.base", kMessagesBase},
                       {"out2.size", kMessagesSize},
                   });
    platform_->Add("host.messages", "recorder");
    platform_->Add("host.rc", "pcie_root_complex", root_complex);
    platform_->Add("device.endpoint", "pcie_endpoint",
                   {
                       {"vendor_id", kVendorId},
                       {"device_id", kDeviceId},
                       {"class_code", kClassCode},
                       {"function_size", kFunctionSize},
                       {"vectors", 1},
                   });
    platform_->Add("device.registers", "memory", {{"size", kFunctionSize}});
    platform_->Add("device.function", "function_driver");
    platform_->Bind("host.driver.socket", "host.bus.target");
    platform_->Bind("host.bus.out0", "host.rc.ecam");
    platform_->Bind("host.bus.out1", "host.rc.mmio");
    platform_->Bind("host.bus.out2", "host.messages.socket");
    platform_->Bind("host.rc.dma", "host.bus.in1");
    platform_->Bind("host.rc.to_device", "device.endpoint.from_host");
    platform_->Bind("device.endpoint.to_host", "host.rc.from_device");
    platform_->Bind("device.endpoint.bar0", "device.registers.socket");
    platform_->Bind("device.function.socket", "device.endpoint.dma");
    platform_->Elaborate();
  }

  // Has the host bring the root complex up as the rig says, then do
  // `host`, while the function does `function`, to completion.
  void Run(
      std::function<void(PcieHost&)> host,
      std::function<void(BusDriver&)> function = [](BusDriver&) {}) {
    host_ = [host = std::move(host)](PcieHost& pci) {
      Rig::BringUp(pci, kWindowBase);
      host(pci);
    };
    function_ = std::move(function);
    platform_->Run();
  }

  // What the RAM standing in for the function's registers holds at
  // `offset`.
  std::uint32_t FunctionRegister(std::uint64_t offset) {
    std::uint32_t value = 0;
    platform_->DebugRead("device.endpoint.bar0", offset,
                         std::as_writable_bytes(std::span{&value, 1}));
    return value;
  }

  // Everything that came up to the host's bus.
  const std::vector<RecordedAccess>& Messages() const { return messages_; }

 private:
  std::function<void(PcieHost&)> host_ = [](PcieHost&) {};
  std::function<void(BusDriver&)> function_ = [](BusDriver&) {};
  // Declared before the platform, which holds a reference to it.
  std::vector<RecordedAccess> messages_;
  std::unique_ptr<socpuppet::Platform> platform_;
};

TYPED_TEST_SUITE_P(PcieRootComplexContract);

// When the function's DMA starts, in the test where it does: after the
// host's configuration accesses at time 0, which take none.
inline sc_core::sc_time DmaStartsAt() { return {10, sc_core::SC_NS}; }

TYPED_TEST_P(PcieRootComplexContract, TheHostFindsTheDeviceWhereTheRigSays) {
  PcieHost::Identity ids;

  this->Run([&](PcieHost& host) { ids = host.IdsOf(TypeParam::kDevice); });

  EXPECT_EQ(ids.vendor, this->kVendorId);
  EXPECT_EQ(ids.device, this->kDeviceId);
}

TYPED_TEST_P(PcieRootComplexContract, APlaceNobodyIsAtReadsAsAllOnes) {
  PciAccess read{};

  this->Run([&](PcieHost& host) {
    read = host.ReadConfig(TypeParam::kNobody, 0x00);
  });

  EXPECT_EQ(read.value, 0xFFFF'FFFFU);
}

TYPED_TEST_P(PcieRootComplexContract,
             AWriteInsideThePlacedBarReachesTheFunction) {
  this->Run([&](PcieHost& host) {
    host.PlaceBar0(TypeParam::kDevice, this->kWindowBase);
    host.Command(TypeParam::kDevice, PcieHost::kMemoryDecoding);
    host.Write(this->kWindowBase + 0x20, 0xC0FFEE);
  });

  EXPECT_EQ(this->FunctionRegister(0x20), 0xC0FFEEU);
}

TYPED_TEST_P(PcieRootComplexContract,
             AnAccessInTheWindowAndOutsideTheBarGetsAnAddressError) {
  PciAccess read{};

  this->Run([&](PcieHost& host) {
    const std::uint64_t bar_size = host.SizeOfBar0(TypeParam::kDevice);
    host.PlaceBar0(TypeParam::kDevice, this->kWindowBase);
    host.Command(TypeParam::kDevice, PcieHost::kMemoryDecoding);
    read = host.Read(this->kWindowBase + bar_size);
  });

  EXPECT_EQ(read.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
}

// 🎓 A function's requester ID is its bus, device and function numbers,
// packed as bus << 8 | device << 3 | function: so it is where the host
// found it.
TYPED_TEST_P(PcieRootComplexContract,
             WhatTheDeviceSendsUpIsMarkedWithWhereTheHostFoundIt) {
  constexpr PciAddress kDevice = TypeParam::kDevice;
  constexpr auto kRequesterId = static_cast<std::uint16_t>(
      std::uint32_t{kDevice.bus} << 8U | std::uint32_t{kDevice.device} << 3U |
      kDevice.function);

  this->Run(
      [&](PcieHost& host) {
        host.Command(TypeParam::kDevice, PcieHost::kBusMastering);
      },
      [&](BusDriver& function) {
        function.WaitFor(DmaStartsAt());
        function.Write32(this->kMessagesBase, 0x1234);
      });

  EXPECT_THAT(this->Messages(), ::testing::ElementsAre(::testing::Field(
                                    &RecordedAccess::requester_id,
                                    ::testing::Optional(kRequesterId))));
}

REGISTER_TYPED_TEST_SUITE_P(
    PcieRootComplexContract, TheHostFindsTheDeviceWhereTheRigSays,
    APlaceNobodyIsAtReadsAsAllOnes, AWriteInsideThePlacedBarReachesTheFunction,
    AnAccessInTheWindowAndOutsideTheBarGetsAnAddressError,
    WhatTheDeviceSendsUpIsMarkedWithWhereTheHostFoundIt);

#endif  // TESTS_CPP_CONTRACTS_PCIE_ROOT_COMPLEX_CONTRACT_H_
