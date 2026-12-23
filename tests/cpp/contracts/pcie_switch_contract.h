#ifndef TESTS_CPP_CONTRACTS_PCIE_SWITCH_CONTRACT_H_
#define TESTS_CPP_CONTRACTS_PCIE_SWITCH_CONTRACT_H_

#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <string>
#include <tuple>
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

// What a host and the devices beneath rely on of a PCIe switch.
//
//   host.driver ─▶ host.bus ─┬─▶ host.messages
//                     ▲      └─▶ host.rc (configuration and memory windows)
//                     └───────── host.rc (what the devices send up)
//   host.rc ══ whatever the rig has above ══ the switch
//   the switch ══ first.endpoint  ─▶ first.registers    (downstream port 0)
//              ══ second.endpoint ─▶ second.registers   (downstream port 1)
//              ══                                       (port 2: nothing)
//
// The switch has three downstream ports, two with an endpoint beneath,
// each with a RAM where its function's registers would be and a test's
// hands on its function's DMA port. `host.messages` writes down everything
// that comes up.
//
// To hold a switch to this contract, or a way of placing one, write a rig
// for it and
//   INSTANTIATE_TYPED_TEST_SUITE_P(Mine, PcieSwitchContract,
//                                  ::testing::Types<MyRig>);
// A rig says:
//   static constexpr std::uint8_t kBus;   the number the host gives the bus
//       the switch's upstream port is on
//   static void AddTheSwitch(socpuppet::Platform&);   adds the switch, as
//       "switch" with three downstream ports, and whatever is between it
//       and "host.rc", a root complex with one root port, bound together
//   static void BringUpWhatIsAbove(PcieHost&, std::uint8_t last_bus,
//                                 PcieWindow);   has every bridge above the
//       switch pass on the buses down to the switch's last and what falls
//       in the window, and be a bus master
struct PcieWindow {
  std::uint32_t base = 0;
  std::uint32_t limit = 0;
};

template <typename Rig>
class PcieSwitchContract : public ::testing::Test {
 public:
  static constexpr std::uint32_t kMiB = 0x10'0000;
  static constexpr std::uint64_t kMessagesBase = 0x2000'0000;
  static constexpr std::uint64_t kMessagesSize = 0x1000;
  static constexpr std::uint64_t kEcamBase = 0x3000'0000;
  // The memory window, a MiB for each thing a test needs a place for.
  static constexpr std::uint32_t kWindowBase = 0x4000'0000;
  static constexpr std::uint32_t kFirstPortsMiB = kWindowBase;
  static constexpr std::uint32_t kSecondPortsMiB = kWindowBase + kMiB;
  static constexpr std::uint32_t kEmptyPortsMiB = kWindowBase + (2 * kMiB);
  // Inside the upstream port's window, and no downstream port's.
  static constexpr std::uint32_t kNoDownstreamPortsMiB =
      kWindowBase + (3 * kMiB);
  // Inside the root port's window, and not the upstream port's.
  static constexpr std::uint32_t kPastTheUpstreamPort =
      kWindowBase + (4 * kMiB);
  static constexpr std::uint64_t kWindowSize = std::uint64_t{5} * kMiB;

  // Where the host finds everything, once it has numbered the buses: the
  // upstream port on the rig's bus, the downstream ports on the bus inside
  // the switch, and a bus beneath each of those.
  static constexpr std::uint8_t kInside = Rig::kBus + 1;
  static constexpr PciAddress kUpstreamPort{.bus = Rig::kBus, .device = 0};
  static constexpr PciAddress kFirstPort{.bus = kInside, .device = 0};
  static constexpr PciAddress kSecondPort{.bus = kInside, .device = 1};
  static constexpr PciAddress kEmptyPort{.bus = kInside, .device = 2};
  static constexpr PciAddress kPastTheLastPort{.bus = kInside, .device = 3};
  static constexpr PciAddress kFirst{.bus = kInside + 1, .device = 0};
  static constexpr PciAddress kSecond{.bus = kInside + 2, .device = 0};
  static constexpr PciAddress kBeneathEmptyPort{
      .bus = kInside + 3,
      .device = 0,
  };
  static constexpr std::uint8_t kLastBus = kInside + 3;

  // What the two endpoints say they are.
  static constexpr std::uint16_t kVendorId = 0x5350;
  static constexpr std::uint16_t kFirstDeviceId = 0xC0DE;
  static constexpr std::uint16_t kSecondDeviceId = 0xC0DF;
  static constexpr std::uint64_t kFunctionSize = 0x2000;

 protected:
  PcieSwitchContract() {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    AddBusDriver(registry, "host_driver", [this](BusDriver& bus) {
      PcieHost host{bus, kEcamBase};
      host_(host);
    });
    AddBusDriver(registry, "idle_function", [](BusDriver&) {});
    AddBusDriver(registry, "function_driver",
                 [this](BusDriver& function) { second_function_(function); });
    AddRecordingTarget(registry, "recorder", messages_);
    platform_ = std::make_unique<socpuppet::Platform>(std::move(registry));
    platform_->Add("host.driver", "host_driver");
    platform_->Add("host.bus", "router",
                   {
                       {"inputs", 2},
                       {"outputs", 3},
                       {"out0.base", kEcamBase},
                       {"out0.size", (kLastBus + 1) * std::uint64_t{kMiB}},
                       {"out1.base", kWindowBase},
                       {"out1.size", kWindowSize},
                       {"out2.base", kMessagesBase},
                       {"out2.size", kMessagesSize},
                   });
    platform_->Add("host.messages", "recorder");
    platform_->Add(
        "host.rc", "pcie_root_complex",
        {{"mmio_base", kWindowBase}, {"devices", 1}, {"root_ports", 1}});
    platform_->Bind("host.driver.socket", "host.bus.target");
    platform_->Bind("host.bus.out0", "host.rc.ecam");
    platform_->Bind("host.bus.out1", "host.rc.mmio");
    platform_->Bind("host.bus.out2", "host.messages.socket");
    platform_->Bind("host.rc.dma", "host.bus.in1");
    Rig::AddTheSwitch(*platform_);
    AddEndpoint("first", kFirstDeviceId, "idle_function", "switch.to_device",
                "switch.from_device");
    AddEndpoint("second", kSecondDeviceId, "function_driver",
                "switch.to_device1", "switch.from_device1");
    platform_->Elaborate();
  }

  // What a host does before anything beneath the switch can be reached:
  // numbers every bridge's buses, gives each its window, and has each pass
  // memory accesses down and what comes from beneath up. Then it places
  // both endpoints, each at the start of its port's MiB, and switches them
  // on.
  static void BringUp(PcieHost& host) {
    constexpr std::uint32_t kBoth =
        PcieHost::kMemoryDecoding | PcieHost::kBusMastering;
    Rig::BringUpWhatIsAbove(
        host, kLastBus,
        {.base = kWindowBase, .limit = kPastTheUpstreamPort + kMiB - 1});
    host.NumberBuses(kUpstreamPort, Rig::kBus, kInside, kLastBus);
    host.OpenMemoryWindow(kUpstreamPort, kWindowBase,
                          kNoDownstreamPortsMiB + kMiB - 1);
    host.Command(kUpstreamPort, kBoth);
    for (const auto& [port, beneath, window] : {
             std::tuple{kFirstPort, kFirst, kFirstPortsMiB},
             std::tuple{kSecondPort, kSecond, kSecondPortsMiB},
             std::tuple{kEmptyPort, kBeneathEmptyPort, kEmptyPortsMiB},
         }) {
      host.NumberBuses(port, kInside, beneath.bus, beneath.bus);
      host.OpenMemoryWindow(port, window, window + kMiB - 1);
      host.Command(port, kBoth);
    }
    for (const auto& [endpoint, registers] : {
             std::tuple{kFirst, kFirstPortsMiB},
             std::tuple{kSecond, kSecondPortsMiB},
         }) {
      host.PlaceBar0(endpoint, registers);
      host.Command(endpoint, kBoth);
    }
  }

  // Has the host bring everything up, then do `host`, while the second
  // endpoint's function does `second_function`, to completion.
  void Run(
      std::function<void(PcieHost&)> host,
      std::function<void(BusDriver&)> second_function = [](BusDriver&) {}) {
    host_ = [host = std::move(host)](PcieHost& pci) {
      BringUp(pci);
      host(pci);
    };
    second_function_ = std::move(second_function);
    platform_->Run();
  }

  // What the RAM standing in for the registers of `device`, "first" or
  // "second", holds at `offset`.
  std::uint32_t FunctionRegister(const std::string& device,
                                 std::uint64_t offset) {
    return LookAt(device + ".endpoint.bar0", offset);
  }

  // What the host sees at `address` when it looks the debugger's way: in
  // no simulated time, and with nothing noticing.
  std::uint32_t HostLooksAt(std::uint64_t address) {
    return LookAt("host.driver.socket", address);
  }

  // The same from the second device's side, through its DMA port.
  std::uint32_t SecondFunctionLooksAt(std::uint64_t address) {
    return LookAt("second.function.socket", address);
  }

  // Everything that came up to the host's bus.
  const std::vector<RecordedAccess>& Messages() const { return messages_; }

 private:
  void AddEndpoint(const std::string& device, std::uint16_t device_id,
                   const char* function, const char* down, const char* up) {
    platform_->Add(device + ".endpoint", "pcie_endpoint",
                   {
                       {"vendor_id", kVendorId},
                       {"device_id", device_id},
                       {"class_code", 0x01'08'02},
                       {"function_size", kFunctionSize},
                       {"vectors", 1},
                   });
    platform_->Add(device + ".registers", "memory", {{"size", kFunctionSize}});
    platform_->Add(device + ".function", function);
    platform_->Bind(down, device + ".endpoint.from_host");
    platform_->Bind(device + ".endpoint.to_host", up);
    platform_->Bind(device + ".endpoint.bar0", device + ".registers.socket");
    platform_->Bind(device + ".function.socket", device + ".endpoint.dma");
  }

  std::uint32_t LookAt(const std::string& port, std::uint64_t address) {
    std::uint32_t value = 0;
    platform_->DebugRead(port, address,
                         std::as_writable_bytes(std::span{&value, 1}));
    return value;
  }

  std::function<void(PcieHost&)> host_ = [](PcieHost&) {};
  std::function<void(BusDriver&)> second_function_ = [](BusDriver&) {};
  // Declared before the platform, which holds a reference to it.
  std::vector<RecordedAccess> messages_;
  std::unique_ptr<socpuppet::Platform> platform_;
};

TYPED_TEST_SUITE_P(PcieSwitchContract);

// When the function's DMA starts, in the tests where it does: after the
// host's accesses at time 0, which take none.
inline sc_core::sc_time AfterTheBringUp() { return {10, sc_core::SC_NS}; }

// 🎓 A host tells a bridge by its class, and what kind of bridge by its PCI
// Express capability, whose first register says in bits 7 to 4 what kind of
// port it is: 5 is a switch's upstream port, and 6 a downstream port.
TYPED_TEST_P(PcieSwitchContract, TheHostFindsAnUpstreamPortWithBridgesBeneath) {
  constexpr std::uint32_t kPciToPciBridge = 0x06'04'00;
  std::vector<std::uint32_t> classes;
  std::vector<std::uint32_t> port_types;

  this->Run([&](PcieHost& host) {
    for (const PciAddress port : {
             this->kUpstreamPort,
             this->kFirstPort,
             this->kSecondPort,
             this->kEmptyPort,
         }) {
      classes.push_back(host.ClassCodeOf(port));
      port_types.push_back(host.PciExpressPortTypeOf(port));
    }
  });

  EXPECT_THAT(classes, ::testing::Each(kPciToPciBridge));
  EXPECT_THAT(port_types, ::testing::ElementsAre(5, 6, 6, 6));
}

TYPED_TEST_P(PcieSwitchContract,
             TheHostFindsEachDeviceOnTheBusBeneathItsDownstreamPort) {
  PcieHost::Identity first;
  PcieHost::Identity second;

  this->Run([&](PcieHost& host) {
    first = host.IdsOf(this->kFirst);
    second = host.IdsOf(this->kSecond);
  });

  EXPECT_EQ(first.device, this->kFirstDeviceId);
  EXPECT_EQ(second.device, this->kSecondDeviceId);
}

TYPED_TEST_P(PcieSwitchContract, APlacePastTheLastDownstreamPortReadsAsEmpty) {
  PciAccess read{};

  this->Run([&](PcieHost& host) {
    read = host.ReadConfig(this->kPastTheLastPort, 0x00);
  });

  EXPECT_EQ(read.response, tlm::TLM_OK_RESPONSE);
  EXPECT_EQ(read.value, 0xFFFF'FFFFU);
}

TYPED_TEST_P(PcieSwitchContract,
             TheBusBeneathADownstreamPortWithNothingOnItReadsAsEmpty) {
  PciAccess read{};

  this->Run([&](PcieHost& host) {
    read = host.ReadConfig(this->kBeneathEmptyPort, 0x00);
  });

  EXPECT_EQ(read.response, tlm::TLM_OK_RESPONSE);
  EXPECT_EQ(read.value, 0xFFFF'FFFFU);
}

// 🎓 A bridge passes a configuration access on only if the bus is one of
// those the host told it are beneath it. An access the bridges above pass on
// for a bus the switch does not know is therefore nobody's: the upstream
// port does not take it for its own.
TYPED_TEST_P(PcieSwitchContract, ABusTheUpstreamPortWasNotToldOfReadsAsEmpty) {
  PciAccess read{};

  this->Run([&](PcieHost& host) {
    host.NumberBuses(this->kUpstreamPort, TypeParam::kBus, this->kInside,
                     this->kFirst.bus);
    read = host.ReadConfig(this->kSecond, 0x00);
  });

  EXPECT_EQ(read.response, tlm::TLM_OK_RESPONSE);
  EXPECT_EQ(read.value, 0xFFFF'FFFFU);
}

TYPED_TEST_P(PcieSwitchContract,
             AWriteInOneDownstreamPortsWindowReachesOnlyTheDeviceBeneathIt) {
  this->Run([&](PcieHost& host) {
    host.Write(this->kSecondPortsMiB + 0x20, 0xC0FFEE);
  });

  EXPECT_EQ(this->FunctionRegister("second", 0x20), 0xC0FFEEU);
  EXPECT_EQ(this->FunctionRegister("first", 0x20), 0U);
}

// The first device's registers are where only the second's port passes
// anything on, so on a bus the devices shared the first would claim the
// access, and beneath a switch it is never offered it.
TYPED_TEST_P(PcieSwitchContract,
             ADeviceWhoseBarIsInAnothersWindowIsNotReachedThere) {
  constexpr std::uint32_t kHalfAMiB = 0x8'0000;
  PciAccess write{};

  this->Run([&](PcieHost& host) {
    host.PlaceBar0(this->kSecond, this->kSecondPortsMiB + kHalfAMiB);
    host.PlaceBar0(this->kFirst, this->kSecondPortsMiB);
    write = host.Write(this->kSecondPortsMiB + 0x20, 0xC0FFEE);
  });

  EXPECT_EQ(write.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  EXPECT_EQ(this->FunctionRegister("first", 0x20), 0U);
}

TYPED_TEST_P(PcieSwitchContract,
             AnAccessInNoDownstreamPortsWindowGetsAnAddressError) {
  PciAccess read{};

  this->Run(
      [&](PcieHost& host) { read = host.Read(this->kNoDownstreamPortsMiB); });

  EXPECT_EQ(read.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
}

TYPED_TEST_P(PcieSwitchContract,
             AnAccessInAnEmptyDownstreamPortsWindowGetsAnAddressError) {
  PciAccess read{};

  this->Run([&](PcieHost& host) { read = host.Read(this->kEmptyPortsMiB); });

  EXPECT_EQ(read.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
}

// Both have to hold it: the second port's window and its device's BAR move
// to where the upstream port passes nothing on.
TYPED_TEST_P(PcieSwitchContract,
             AnAccessOutsideTheUpstreamPortsWindowReachesNoDevice) {
  PciAccess write{};

  this->Run([&](PcieHost& host) {
    host.OpenMemoryWindow(this->kSecondPort, this->kPastTheUpstreamPort,
                          this->kPastTheUpstreamPort + this->kMiB - 1);
    host.PlaceBar0(this->kSecond, this->kPastTheUpstreamPort);
    write = host.Write(this->kPastTheUpstreamPort + 0x20, 0xC0FFEE);
  });

  EXPECT_EQ(write.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  EXPECT_EQ(this->FunctionRegister("second", 0x20), 0U);
}

// 🎓 A bridge passes a packet up as it came, so the root complex, and an
// IOMMU after it, sees which function sent it: its requester ID, which is
// its bus << 8 | device << 3 | function.
TYPED_TEST_P(PcieSwitchContract,
             WhatADeviceSendsUpArrivesMarkedWithWhereTheHostFoundIt) {
  constexpr std::uint16_t kRequesterId = TestFixture::kSecond.bus << 8U;

  this->Run([](PcieHost&) {},
            [&](BusDriver& function) {
              function.WaitFor(AfterTheBringUp());
              function.Write32(this->kMessagesBase, 0x1234);
            });

  EXPECT_THAT(this->Messages(), ::testing::ElementsAre(::testing::Field(
                                    &RecordedAccess::requester_id,
                                    ::testing::Optional(kRequesterId))));
}

TYPED_TEST_P(PcieSwitchContract,
             ADownstreamPortThatIsNotABusMasterPassesNothingUp) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;

  this->Run(
      [&](PcieHost& host) {
        host.StopCommand(this->kSecondPort, PcieHost::kBusMastering);
      },
      [&](BusDriver& function) {
        function.WaitFor(AfterTheBringUp());
        response = function.Write32(this->kMessagesBase, 0x1234);
      });

  EXPECT_EQ(response, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_THAT(this->Messages(), ::testing::IsEmpty());
}

TYPED_TEST_P(PcieSwitchContract,
             AnUpstreamPortThatIsNotABusMasterPassesNothingUp) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;

  this->Run(
      [&](PcieHost& host) {
        host.StopCommand(this->kUpstreamPort, PcieHost::kBusMastering);
      },
      [&](BusDriver& function) {
        function.WaitFor(AfterTheBringUp());
        response = function.Write32(this->kMessagesBase, 0x1234);
      });

  EXPECT_EQ(response, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_THAT(this->Messages(), ::testing::IsEmpty());
}

TYPED_TEST_P(PcieSwitchContract, ADebuggerSeesADevicesRegistersThroughIt) {
  this->Run([&](PcieHost& host) {
    host.Write(this->kSecondPortsMiB + 0x20, 0xC0FFEE);
  });

  EXPECT_EQ(this->HostLooksAt(this->kSecondPortsMiB + 0x20), 0xC0FFEEU);
}

TYPED_TEST_P(PcieSwitchContract,
             ADebuggerSeesWhoIsOnEachBusAndThatAnEmptyOneIsEmpty) {
  std::vector<std::uint64_t> places;
  this->Run([&](PcieHost& host) {
    for (const PciAddress place : {
             this->kFirst,
             this->kSecond,
             this->kBeneathEmptyPort,
             this->kPastTheLastPort,
         }) {
      places.push_back(host.ConfigAddressOf(place, 0x00));
    }
  });

  std::vector<std::uint32_t> ids;
  ids.reserve(places.size());
  for (const std::uint64_t place : places) {
    ids.push_back(this->HostLooksAt(place));
  }

  EXPECT_THAT(ids,
              ::testing::ElementsAre(
                  std::uint32_t{this->kFirstDeviceId} << 16U | this->kVendorId,
                  std::uint32_t{this->kSecondDeviceId} << 16U | this->kVendorId,
                  0xFFFF'FFFFU, 0xFFFF'FFFFU));
}

// A debugger may also look from a device's side: through its DMA port, up
// through the switch, at the host's bus. Here it finds the root port in the
// configuration window. Looking is not the device being a bus master, so a
// port that is not one does not stop it.
TYPED_TEST_P(PcieSwitchContract, ADebuggerSeesTheHostsBusFromADevicesSide) {
  this->Run([&](PcieHost& host) {
    host.StopCommand(this->kSecondPort, PcieHost::kBusMastering);
  });

  EXPECT_EQ(this->SecondFunctionLooksAt(this->kEcamBase),
            this->HostLooksAt(this->kEcamBase));
  EXPECT_NE(this->SecondFunctionLooksAt(this->kEcamBase), 0U);
}

REGISTER_TYPED_TEST_SUITE_P(
    PcieSwitchContract, TheHostFindsAnUpstreamPortWithBridgesBeneath,
    TheHostFindsEachDeviceOnTheBusBeneathItsDownstreamPort,
    APlacePastTheLastDownstreamPortReadsAsEmpty,
    TheBusBeneathADownstreamPortWithNothingOnItReadsAsEmpty,
    ABusTheUpstreamPortWasNotToldOfReadsAsEmpty,
    AWriteInOneDownstreamPortsWindowReachesOnlyTheDeviceBeneathIt,
    ADeviceWhoseBarIsInAnothersWindowIsNotReachedThere,
    AnAccessInNoDownstreamPortsWindowGetsAnAddressError,
    AnAccessInAnEmptyDownstreamPortsWindowGetsAnAddressError,
    AnAccessOutsideTheUpstreamPortsWindowReachesNoDevice,
    WhatADeviceSendsUpArrivesMarkedWithWhereTheHostFoundIt,
    ADownstreamPortThatIsNotABusMasterPassesNothingUp,
    AnUpstreamPortThatIsNotABusMasterPassesNothingUp,
    ADebuggerSeesADevicesRegistersThroughIt,
    ADebuggerSeesWhoIsOnEachBusAndThatAnEmptyOneIsEmpty,
    ADebuggerSeesTheHostsBusFromADevicesSide);

#endif  // TESTS_CPP_CONTRACTS_PCIE_SWITCH_CONTRACT_H_
