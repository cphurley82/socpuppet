#include <array>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/in_process_pipe.h"
#include "socpuppet/core/little_endian.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/pcie_link.h"
#include "socpuppet/models/pcie_link_extensions.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/process_bridge_extensions.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/transport.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/line_driver.h"
#include "tests/cpp/support/pcie_host.h"
#include "tests/cpp/support/recording_target.h"
#include "tests/cpp/support/test_components.h"

namespace socpuppet {

namespace {

// Where a function's identifiers are in its configuration space.
constexpr std::uint64_t kIds = 0x00;

// The one function behind the root complex, and one that is not there.
constexpr PciAddress kEndpoint{.bus = 0, .device = 0, .function = 0};
constexpr PciAddress kNobody{.bus = 0, .device = 1, .function = 0};

// A host with a PCIe root complex, and one endpoint behind it.
//
//   host.driver ─▶ host.bus ─┬─▶ host.memory
//                     ▲      ├─▶ host.messages
//                     │      ├─▶ host.rc (configuration window)
//                     │      └─▶ host.rc (memory window)
//                     └───────── host.rc (the device's own accesses)
//   host.rc ══ device.endpoint ─▶ device.registers
//                     ▲  ▲
//                     │  └─────── device.line (interrupt vector 1)
//                     └────────── device.function
//
// Or, given Link::kAcrossAProcessBridge, the link ══ is a process bridge's
// two ends in this one kernel, over an in-process pipe:
//
//   host.rc.to_device ─▶ host.bridge ─▶ host.rc.from_device
//                           ║
//   device.endpoint.from_host ◀─ device.bridge ◀─ device.endpoint.to_host
//
// `device.registers` is a RAM standing where a function's register block
// would be, `device.function` is a test's hands on the function's DMA
// port, and `device.line` its hand on one of the function's interrupt
// lines. `host.messages` writes down every access it gets, and is where
// the tests have interrupt messages sent.
enum class Link { kDirect, kAcrossAProcessBridge };

using InProcessPipes =
    std::pair<std::unique_ptr<InProcessPipe>, std::unique_ptr<InProcessPipe>>;

struct HostWithAnEndpoint {
  static constexpr std::uint64_t kMemoryBase = 0x8000'0000;
  static constexpr std::uint64_t kMemorySize = 0x1'0000;
  static constexpr std::uint64_t kMessagesBase = 0x2000'0000;
  static constexpr std::uint64_t kMessagesSize = 0x1000;
  // One bus's worth of configuration space: 256 functions of 4 KiB.
  static constexpr std::uint64_t kEcamBase = 0x3000'0000;
  static constexpr std::uint64_t kEcamSize = 0x10'0000;
  static constexpr std::uint64_t kWindowBase = 0x4000'0000;
  static constexpr std::uint64_t kWindowSize = 0x10'0000;
  // What the endpoint is told to say it is.
  static constexpr std::uint16_t kVendorId = 0x5350;
  static constexpr std::uint16_t kDeviceId = 0xC0DE;
  // Mass storage, non-volatile memory, NVMe: what an NVMe drive says.
  static constexpr std::uint32_t kClassCode = 0x01'08'02;
  static constexpr std::uint64_t kFunctionSize = 0x2000;
  static constexpr std::uint64_t kVectors = 2;

  // What a test has the three actors do. Each is left idle if not given.
  struct Actors {
    std::function<void(PcieHost&)> host = [](PcieHost&) {};
    // What the function does with its DMA port.
    std::function<void(BusDriver&)> function = [](BusDriver&) {};
    // And with the interrupt line of its vector 1.
    Drive line = [](LineDriver&) {};
  };

  explicit HostWithAnEndpoint(const Actors& actors, Link link = Link::kDirect)
      : platform{WithActors(actors, messages, pipes, bridges)} {
    platform.Add("host.driver", "host_driver");
    platform.Add("host.bus", "router",
                 {
                     {"inputs", 2},
                     {"outputs", 4},
                     {"out0.base", kMemoryBase},
                     {"out0.size", kMemorySize},
                     {"out1.base", kEcamBase},
                     {"out1.size", kEcamSize},
                     {"out2.base", kWindowBase},
                     {"out2.size", kWindowSize},
                     {"out3.base", kMessagesBase},
                     {"out3.size", kMessagesSize},
                 });
    platform.Add("host.memory", "memory", {{"size", kMemorySize}});
    platform.Add("host.messages", "recorder");
    platform.Add("host.rc", "pcie_root_complex", {{"mmio_base", kWindowBase}});
    platform.Add("device.endpoint", "pcie_endpoint",
                 {
                     {"vendor_id", kVendorId},
                     {"device_id", kDeviceId},
                     {"class_code", kClassCode},
                     {"function_size", kFunctionSize},
                     {"vectors", kVectors},
                 });
    platform.Add("device.registers", "memory", {{"size", kFunctionSize}});
    platform.Add("device.function", "function_driver");
    platform.Add("device.line", "line_driver");
    platform.Bind("host.driver.socket", "host.bus.target");
    platform.Bind("host.bus.out0", "host.memory.socket");
    platform.Bind("host.bus.out1", "host.rc.ecam");
    platform.Bind("host.bus.out2", "host.rc.mmio");
    platform.Bind("host.bus.out3", "host.messages.socket");
    platform.Bind("host.rc.dma", "host.bus.in1");
    if (link == Link::kDirect) {
      platform.Bind("host.rc.to_device", "device.endpoint.from_host");
      platform.Bind("device.endpoint.to_host", "host.rc.from_device");
    } else {
      platform.Add("host.bridge", "process_bridge_end_on_a_test_pipe",
                   {{"pipe", 0}});
      platform.Add("device.bridge", "process_bridge_end_on_a_test_pipe",
                   {{"pipe", 1}});
      platform.Bind("host.rc.to_device", "host.bridge.target");
      platform.Bind("host.bridge.initiator", "host.rc.from_device");
      platform.Bind("device.endpoint.to_host", "device.bridge.target");
      platform.Bind("device.bridge.initiator", "device.endpoint.from_host");
    }
    platform.Bind("device.endpoint.bar0", "device.registers.socket");
    platform.Bind("device.function.socket", "device.endpoint.dma");
    platform.Bind("device.line.line", "device.endpoint.irq1");
    platform.Elaborate();
  }

  static Registry WithActors(const Actors& actors,
                             std::vector<RecordedAccess>& messages,
                             const InProcessPipes& pipes,
                             ProcessBridges& bridges) {
    Registry registry = BuiltinComponents();
    registry.Add(
        "process_bridge_end_on_a_test_pipe",
        [&pipes, &bridges](const char* name, Parameters& parameters) {
          auto end = std::make_unique<ProcessBridgeEnd>(
              name,
              parameters.Required("pipe") == 0 ? *pipes.first : *pipes.second,
              bridges, PcieLinkExtensions());
          std::vector<Port> ports{
              TargetPort("target", end->target),
              InitiatorPort("initiator", end->initiator),
          };
          return Instance{.module = std::move(end), .ports = std::move(ports)};
        });
    AddBusDriver(registry, "host_driver", [host = actors.host](BusDriver& bus) {
      PcieHost pci{bus, kEcamBase};
      host(pci);
    });
    AddBusDriver(registry, "function_driver", actors.function);
    AddLineDriver(registry, "line_driver", actors.line);
    AddRecordingTarget(registry, "recorder", messages);
    return registry;
  }

  // What the RAM standing in for the function's registers holds at
  // `offset`.
  std::uint32_t FunctionRegister(std::uint64_t offset) {
    std::uint32_t value = 0;
    platform.DebugRead("device.endpoint.bar0", offset,
                       std::as_writable_bytes(std::span{&value, 1}));
    return value;
  }

  // What the host's memory holds at `address`.
  std::array<std::uint8_t, 4> HostMemory(std::uint64_t address) {
    std::array<std::uint8_t, 4> bytes{};
    platform.DebugRead("host.driver.socket", address,
                       std::as_writable_bytes(std::span{bytes}));
    return bytes;
  }

  // Puts a word in the host's memory, behind the host's back.
  void PlantInHostMemory(std::uint64_t address, std::uint32_t value) {
    platform.DebugWrite("host.driver.socket", address,
                        std::as_bytes(std::span{&value, 1}));
  }

  // What the host sees at `address` when it looks the debugger's way: in
  // no simulated time, and with nothing noticing.
  std::uint32_t HostLooksAt(std::uint64_t address) {
    return LooksAt("host.driver.socket", address);
  }

  // And what the function sees, looking the same way through its DMA port.
  std::uint32_t FunctionLooksAt(std::uint64_t address) {
    return LooksAt("device.function.socket", address);
  }

  std::uint32_t LooksAt(const char* via, std::uint64_t address) {
    std::uint32_t value = 0;
    platform.DebugRead(via, address,
                       std::as_writable_bytes(std::span{&value, 1}));
    return value;
  }

  // Every access `host.messages` has received. Declared before the
  // platform, which holds a reference to it.
  std::vector<RecordedAccess> messages;
  // The two ends of a process bridge's pipe, for a link that is one, and
  // what the bridge's calls wait on.
  InProcessPipes pipes = InProcessPipe::Pair();
  ProcessBridges bridges;
  Platform platform;
};

// Where the tests put the endpoint's registers, and where they have its
// interrupt messages sent.
constexpr std::uint64_t kPlace = HostWithAnEndpoint::kWindowBase + 0x1'0000;
constexpr std::uint64_t kMessageAddress =
    HostWithAnEndpoint::kMessagesBase + 0x40;
constexpr std::uint32_t kMessageData = 0xCAFE'0001;
// The vector whose interrupt line the tests drive.
constexpr std::uint32_t kVector = 1;

// When the function's interrupt line rises, in the tests where it does:
// late enough for the host to have set the endpoint up first.
sc_core::sc_time LineRisesAt() { return {10, sc_core::SC_NS}; }

// When the function's DMA starts, in the tests where it does: after the
// host has made its configuration accesses at time 0, which take none.
sc_core::sc_time DmaStartsAt() { return {10, sc_core::SC_NS}; }

// What a test varies in setting vector 1 up: which bits of the command
// register the host switches on, and where the vector's messages go.
struct VectorOne {
  std::uint32_t command = PcieHost::kMemoryDecoding | PcieHost::kBusMastering;
  std::uint64_t address = kMessageAddress;
};

// What a driver does to a function before it uses its interrupts: place
// its registers, switch on what `command` says (decoding memory and
// starting accesses of its own, unless a test leaves one out), and say
// where vector 1's messages go. The vector is left masked and MSI-X off,
// for the test to switch on.
PcieHost::Msix SetUpVectorOne(PcieHost& host, VectorOne options = {}) {
  host.PlaceBar0(kEndpoint, kPlace);
  host.Command(kEndpoint, options.command);
  const PcieHost::Msix msix =
      host.FindMsix(kEndpoint).value_or(PcieHost::Msix{});
  host.SetUpVector(msix, kVector, options.address, kMessageData);
  return msix;
}

void RaiseTheLineOnce(LineDriver& line) {
  line.WaitFor(LineRisesAt());
  line.Set(true);
}

// The messages a test expects to find: one write of vector 1's data to its
// address, as many times as given.
std::vector<std::pair<std::uint64_t, std::vector<std::uint8_t>>> Messages(
    std::size_t count) {
  return {count,
          {kMessageAddress - HostWithAnEndpoint::kMessagesBase,
           {0x01, 0x00, 0xFE, 0xCA}}};
}

// What the recorder received, as (offset, bytes written) pairs.
std::vector<std::pair<std::uint64_t, std::vector<std::uint8_t>>> Received(
    const std::vector<RecordedAccess>& accesses) {
  std::vector<std::pair<std::uint64_t, std::vector<std::uint8_t>>> received;
  received.reserve(accesses.size());
  for (const RecordedAccess& access : accesses) {
    received.emplace_back(access.address, access.written);
  }
  return received;
}

// An endpoint on its own, with a test's hands at the far end of its link
// where a root complex would be.
//
//   link.host ══ device.endpoint ─▶ device.registers
//   link.up   ◀══      ▲
//                      └────────── device.function
//
// `link.host` sends what a root complex sends down the link, and `link.up`
// writes down whatever comes up it.
struct AnEndpointOnItsOwn {
  struct Actors {
    std::function<void(BusDriver&)> link = [](BusDriver&) {};
    std::function<void(BusDriver&)> function = [](BusDriver&) {};
  };

  explicit AnEndpointOnItsOwn(const Actors& actors)
      : platform{WithActors(actors, up)} {
    platform.Add("link.host", "link_driver");
    platform.Add("link.up", "recorder");
    platform.Add("device.endpoint", "pcie_endpoint",
                 {
                     {"vendor_id", HostWithAnEndpoint::kVendorId},
                     {"device_id", HostWithAnEndpoint::kDeviceId},
                     {"class_code", HostWithAnEndpoint::kClassCode},
                     {"function_size", HostWithAnEndpoint::kFunctionSize},
                     {"vectors", HostWithAnEndpoint::kVectors},
                 });
    platform.Add("device.registers", "memory",
                 {{"size", HostWithAnEndpoint::kFunctionSize}});
    platform.Add("device.function", "function_driver");
    platform.Bind("link.host.socket", "device.endpoint.from_host");
    platform.Bind("device.endpoint.to_host", "link.up.socket");
    platform.Bind("device.endpoint.bar0", "device.registers.socket");
    platform.Bind("device.function.socket", "device.endpoint.dma");
    platform.Elaborate();
  }

  static Registry WithActors(const Actors& actors,
                             std::vector<RecordedAccess>& up) {
    Registry registry = BuiltinComponents();
    AddBusDriver(registry, "link_driver", actors.link);
    AddBusDriver(registry, "function_driver", actors.function);
    AddRecordingTarget(registry, "recorder", up);
    return registry;
  }

  // Everything that came up the link. Declared before the platform, which
  // holds a reference to it.
  std::vector<RecordedAccess> up;
  Platform platform;
};

// How a root complex has its devices: all on its own bus, or each beneath
// a root port of its own.
enum class Topology { kFlat, kRootPorts };

// The least a root port's memory window can be, and what it is counted in.
constexpr std::uint64_t kMiB = 0x10'0000;
// Room in a memory window for a whole MiB for each of two root ports.
constexpr std::uint64_t kTwoPortsWindowSize = 2 * kMiB;

// A host with a PCIe root complex and two endpoints behind it, each with a
// link of its own. On the flat bus they are devices 0 and 1 on bus 0; with
// root ports, devices 0 and 1 on bus 0 are the ports, and the endpoints
// are on the buses beneath them.
//
//   host.driver ─▶ host.bus ─┬─▶ host.memory
//                     ▲      ├─▶ host.messages
//                     │      └─▶ host.rc (both windows)
//                     └───────── host.rc (the devices' own accesses)
//   host.rc ══ first.endpoint  ─▶ first.registers    (link 0)
//           ══ second.endpoint ─▶ second.registers   (link 1)
//                     ▲
//                     └────────── second.function
//
// With root ports, each link leaves the root complex through its port:
//
//   host.rc ─ root port 0 (00:00.0) ══ first.endpoint   (on bus 1, say)
//           ─ root port 1 (00:01.0) ══ second.endpoint  (on bus 2)
//
// The two say they are different devices of the same vendor, so a test can
// tell which it reached. `second.function` is a test's hands on the
// second function's DMA port, and the first's, `first.function`, is idle.
struct HostWithTwoEndpoints {
  static constexpr std::uint16_t kFirstDeviceId = 0xC0DE;
  static constexpr std::uint16_t kSecondDeviceId = 0xC0DF;
  // Where the two endpoints are on the flat bus.
  static constexpr PciAddress kFirst{.bus = 0, .device = 0, .function = 0};
  static constexpr PciAddress kSecond{.bus = 0, .device = 1, .function = 0};
  // Room in the configuration window for three buses: the root complex's
  // own, and one beneath each root port.
  static constexpr std::uint64_t kEcamSize = 0x30'0000;

  struct Actors {
    std::function<void(PcieHost&)> host = [](PcieHost&) {};
    // What the second function does with its DMA port.
    std::function<void(BusDriver&)> second_function = [](BusDriver&) {};
  };

  explicit HostWithTwoEndpoints(const Actors& actors,
                                Topology topology = Topology::kFlat)
      : platform{WithActors(actors, messages)} {
    using Host = HostWithAnEndpoint;
    platform.Add("host.driver", "host_driver");
    platform.Add("host.bus", "router",
                 {
                     {"inputs", 2},
                     {"outputs", 4},
                     {"out0.base", Host::kMemoryBase},
                     {"out0.size", Host::kMemorySize},
                     {"out1.base", Host::kEcamBase},
                     {"out1.size", kEcamSize},
                     {"out2.base", Host::kWindowBase},
                     {"out2.size", kTwoPortsWindowSize},
                     {"out3.base", Host::kMessagesBase},
                     {"out3.size", Host::kMessagesSize},
                 });
    platform.Add("host.memory", "memory", {{"size", Host::kMemorySize}});
    platform.Add("host.messages", "recorder");
    platform.Add("host.rc", "pcie_root_complex",
                 {
                     {"mmio_base", Host::kWindowBase},
                     {"devices", 2},
                     {"root_ports", topology == Topology::kRootPorts ? 1 : 0},
                 });
    platform.Bind("host.driver.socket", "host.bus.target");
    platform.Bind("host.bus.out0", "host.memory.socket");
    platform.Bind("host.bus.out1", "host.rc.ecam");
    platform.Bind("host.bus.out2", "host.rc.mmio");
    platform.Bind("host.bus.out3", "host.messages.socket");
    platform.Bind("host.rc.dma", "host.bus.in1");
    AddEndpoint("first", kFirstDeviceId, "host.rc.to_device",
                "host.rc.from_device");
    AddEndpoint("second", kSecondDeviceId, "host.rc.to_device1",
                "host.rc.from_device1");
    platform.Add("first.function", "idle_function");
    platform.Bind("first.function.socket", "first.endpoint.dma");
    platform.Add("second.function", "function_driver");
    platform.Bind("second.function.socket", "second.endpoint.dma");
    platform.Elaborate();
  }

  // An endpoint, with a RAM where its function's registers would be, on
  // the link whose two ends on the root complex are `down` and `up`.
  void AddEndpoint(const std::string& device, std::uint16_t device_id,
                   const char* down, const char* up) {
    using Host = HostWithAnEndpoint;
    platform.Add(device + ".endpoint", "pcie_endpoint",
                 {
                     {"vendor_id", Host::kVendorId},
                     {"device_id", device_id},
                     {"class_code", Host::kClassCode},
                     {"function_size", Host::kFunctionSize},
                     {"vectors", Host::kVectors},
                 });
    platform.Add(device + ".registers", "memory",
                 {{"size", Host::kFunctionSize}});
    platform.Bind(down, device + ".endpoint.from_host");
    platform.Bind(device + ".endpoint.to_host", up);
    platform.Bind(device + ".endpoint.bar0", device + ".registers.socket");
  }

  static Registry WithActors(const Actors& actors,
                             std::vector<RecordedAccess>& messages) {
    Registry registry = BuiltinComponents();
    AddBusDriver(registry, "host_driver", [host = actors.host](BusDriver& bus) {
      PcieHost pci{bus, HostWithAnEndpoint::kEcamBase};
      host(pci);
    });
    AddBusDriver(registry, "function_driver", actors.second_function);
    AddBusDriver(registry, "idle_function", [](BusDriver&) {});
    AddRecordingTarget(registry, "recorder", messages);
    return registry;
  }

  // What the RAM standing in for `device`'s function's registers holds at
  // `offset`: "first" or "second".
  std::uint32_t FunctionRegister(const std::string& device,
                                 std::uint64_t offset) {
    std::uint32_t value = 0;
    platform.DebugRead(device + ".endpoint.bar0", offset,
                       std::as_writable_bytes(std::span{&value, 1}));
    return value;
  }

  // Puts `value` in the RAM standing in for `device`'s function's
  // registers, at `offset`, behind everybody's back.
  void PutInFunctionRegister(const std::string& device, std::uint64_t offset,
                             std::uint32_t value) {
    platform.DebugWrite(device + ".endpoint.bar0", offset,
                        std::as_bytes(std::span{&value, 1}));
  }

  // What the host sees at `address` when it looks the debugger's way: in
  // no simulated time, and with nothing noticing.
  std::uint32_t HostLooksAt(std::uint64_t address) {
    std::uint32_t value = 0;
    platform.DebugRead("host.driver.socket", address,
                       std::as_writable_bytes(std::span{&value, 1}));
    return value;
  }

  // Every access `host.messages` has received. Declared before the
  // platform, which holds a reference to it.
  std::vector<RecordedAccess> messages;
  Platform platform;
};

// Where the tests with two endpoints put each one's registers.
constexpr std::uint64_t kFirstPlace =
    HostWithAnEndpoint::kWindowBase + 0x1'0000;
constexpr std::uint64_t kSecondPlace =
    HostWithAnEndpoint::kWindowBase + 0x2'0000;

// What a driver does to both endpoints before it uses their registers:
// places each, and switches memory decoding on in each.
void PlaceBoth(PcieHost& host) {
  host.PlaceBar0(HostWithTwoEndpoints::kFirst, kFirstPlace);
  host.Command(HostWithTwoEndpoints::kFirst, PcieHost::kMemoryDecoding);
  host.PlaceBar0(HostWithTwoEndpoints::kSecond, kSecondPlace);
  host.Command(HostWithTwoEndpoints::kSecond, PcieHost::kMemoryDecoding);
}

// What a host's CPU puts on its own accesses for its own bus, as DBT-RISE
// puts its hart's number: nothing a PCIe link carries.
struct HartsOwn : tlm::tlm_extension<HartsOwn> {
  tlm::tlm_extension_base* clone() const override {
    return new HartsOwn(*this);
  }
  void copy_from(const tlm::tlm_extension_base& /*other*/) override {}
};

// What a stand-in device on a link was handed with an access: the
// response status the access carried, how far ahead of the simulation's
// clock it was, and whether it carried what the host's CPU put on it for
// its own bus.
struct Handed {
  tlm::tlm_response_status status;
  sc_core::sc_time delay;
  bool carried_the_hosts_own = false;
};

// 🎭 A stand-in for a device on a link: it writes down what it is handed
// with each memory access and answers with `answer`, whatever the address.
// Ports: "from_host", and "to_host", which it never uses.
class StandInDevice : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<StandInDevice> from_host{"from_host"};
  tlm_utils::simple_initiator_socket<StandInDevice> to_host{"to_host"};

  StandInDevice(const sc_core::sc_module_name& name,
                tlm::tlm_response_status answer, std::vector<Handed>& handed)
      : sc_module(name), answer_(answer), handed_(handed) {
    from_host.register_b_transport(this, &StandInDevice::FromHost);
    from_host.register_transport_dbg(this, &StandInDevice::FromHostDebug);
  }

 private:
  void FromHost(tlm::tlm_generic_payload& transaction,
                sc_core::sc_time& delay) {
    handed_.push_back({
        .status = transaction.get_response_status(),
        .delay = delay,
        .carried_the_hosts_own = CarriesTheHostsOwn(transaction),
    });
    transaction.set_response_status(answer_);
  }

  // A debugger's access, which it writes down too, and answers whole,
  // unless it refuses accesses: then it transfers nothing.
  unsigned FromHostDebug(tlm::tlm_generic_payload& transaction) {
    handed_.push_back({
        .status = transaction.get_response_status(),
        .delay = sc_core::SC_ZERO_TIME,
        .carried_the_hosts_own = CarriesTheHostsOwn(transaction),
    });
    return answer_ == tlm::TLM_ADDRESS_ERROR_RESPONSE
               ? 0
               : transaction.get_data_length();
  }

  static bool CarriesTheHostsOwn(const tlm::tlm_generic_payload& transaction) {
    return transaction.get_extension<HartsOwn>() != nullptr;
  }

  tlm::tlm_response_status answer_;
  std::vector<Handed>& handed_;
};

void AddStandInDevice(Registry& registry, std::string implementation,
                      tlm::tlm_response_status answer,
                      std::vector<Handed>& handed) {
  registry.Add(std::move(implementation), [answer, &handed](const char* name,
                                                            Parameters&) {
    auto module = std::make_unique<StandInDevice>(name, answer, handed);
    std::vector<Port> ports{
        TargetPort("from_host", module->from_host),
        InitiatorPort("to_host", module->to_host),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
}

// A host with a root complex and a 🎭 stand-in device on each of its two
// links, so a test can see what an access that the first device answers
// looks like when it reaches the second, and with root ports, which device
// an access is offered to at all.
//
//   host.driver ─▶ host.bus ─▶ host.rc ══ first.device   (device 0)
//                                      ══ second.device  (device 1)
//
// The first device answers every memory access with `first_answers`, and
// the second answers every one.
struct HostWithAStandInOnEachLink {
  HostWithAStandInOnEachLink(tlm::tlm_response_status first_answers,
                             const std::function<void(BusDriver&)>& host,
                             Topology topology = Topology::kFlat)
      : platform{WithHost(host, first_answers, handed_to_first,
                          handed_to_second, up)} {
    using Host = HostWithAnEndpoint;
    platform.Add("host.driver", "host_driver");
    platform.Add("host.bus", "router",
                 {
                     {"inputs", 1},
                     {"outputs", 2},
                     {"out0.base", Host::kEcamBase},
                     {"out0.size", HostWithTwoEndpoints::kEcamSize},
                     {"out1.base", Host::kWindowBase},
                     {"out1.size", kTwoPortsWindowSize},
                 });
    platform.Add("host.up", "recorder");
    platform.Add("host.rc", "pcie_root_complex",
                 {
                     {"mmio_base", Host::kWindowBase},
                     {"devices", 2},
                     {"root_ports", topology == Topology::kRootPorts ? 1 : 0},
                 });
    platform.Bind("host.driver.socket", "host.bus.target");
    platform.Bind("host.bus.out0", "host.rc.ecam");
    platform.Bind("host.bus.out1", "host.rc.mmio");
    platform.Bind("host.rc.dma", "host.up.socket");
    platform.Add("first.device", "first_device");
    platform.Bind("host.rc.to_device", "first.device.from_host");
    platform.Bind("first.device.to_host", "host.rc.from_device");
    platform.Add("second.device", "second_device");
    platform.Bind("host.rc.to_device1", "second.device.from_host");
    platform.Bind("second.device.to_host", "host.rc.from_device1");
    platform.Elaborate();
  }

  static Registry WithHost(const std::function<void(BusDriver&)>& host,
                           tlm::tlm_response_status first_answers,
                           std::vector<Handed>& handed_to_first,
                           std::vector<Handed>& handed_to_second,
                           std::vector<RecordedAccess>& up) {
    Registry registry = BuiltinComponents();
    AddBusDriver(registry, "host_driver", host);
    AddStandInDevice(registry, "first_device", first_answers, handed_to_first);
    AddStandInDevice(registry, "second_device", tlm::TLM_OK_RESPONSE,
                     handed_to_second);
    AddRecordingTarget(registry, "recorder", up);
    return registry;
  }

  // What each device was handed. Declared before the platform, which holds
  // references to them, as it does to `up`, which is there only because the
  // root complex's `dma` has to be bound to something.
  std::vector<Handed> handed_to_first;
  std::vector<Handed> handed_to_second;
  std::vector<RecordedAccess> up;
  Platform platform;
};

// How far ahead of the simulation's clock the host is when it makes an
// access, as a CPU running ahead in its quantum is.
sc_core::sc_time Lead() { return {7, sc_core::SC_NS}; }

// A memory write by a host running Lead() ahead, at `address`: the start of
// the memory window unless a test says.
tlm::tlm_response_status WriteAhead(
    BusDriver& bus, std::uint64_t address = HostWithAnEndpoint::kWindowBase) {
  std::array<std::uint8_t, 4> data{};
  sc_core::sc_time delay = Lead();
  return Transport(bus.socket, tlm::TLM_WRITE_COMMAND, address, data, delay);
}

// A configuration write as a root complex sends it down the link: to the
// register at `offset` of the function whose bus, device and function
// numbers are `to`, as a requester ID packs them.
void ConfigurationWrite(BusDriver& link, std::uint16_t to, std::uint64_t offset,
                        std::uint32_t value) {
  std::array data = LittleEndianBytes(value);
  tlm::tlm_generic_payload transaction;
  SetUpAccess(transaction, tlm::TLM_WRITE_COMMAND, 0, data);
  const AsConfigurationAccess access{transaction, offset, to};
  sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
  link.socket->b_transport(transaction, delay);
}

}  // namespace

TEST(WhenTheHostReadsTheIdsOfAFunctionThatIsNotThere, ItGetsAllOnesAndNoError) {
  PciAccess ids;
  HostWithAnEndpoint fixture{
      {.host = [&](PcieHost& host) { ids = host.ReadConfig(kNobody, kIds); }}};

  fixture.platform.Run();

  EXPECT_EQ(ids.response, tlm::TLM_OK_RESPONSE);
  EXPECT_EQ(ids.value, 0xFFFF'FFFFU);
}

TEST(WhenTheHostReadsTheIdsOfTheEndpoint, ItGetsTheVendorAndTheDevice) {
  PcieHost::Identity ids;
  HostWithAnEndpoint fixture{
      {.host = [&](PcieHost& host) { ids = host.IdsOf(kEndpoint); }}};

  fixture.platform.Run();

  EXPECT_EQ(ids.vendor, HostWithAnEndpoint::kVendorId);
  EXPECT_EQ(ids.device, HostWithAnEndpoint::kDeviceId);
}

TEST(WhenTheHostReadsTheClassOfTheEndpoint, ItGetsTheClassCodeItWasGiven) {
  std::uint32_t class_code = 0;
  HostWithAnEndpoint fixture{{
      .host = [&](PcieHost& host) { class_code = host.ClassCodeOf(kEndpoint); },
  }};

  fixture.platform.Run();

  EXPECT_EQ(class_code, HostWithAnEndpoint::kClassCode);
}

TEST(WhenTheHostLooksAtBar0, ItIsA64BitMemoryBar) {
  std::uint32_t kind = 0;
  HostWithAnEndpoint fixture{
      {.host = [&](PcieHost& host) { kind = host.KindOfBar0(kEndpoint); }}};

  fixture.platform.Run();

  EXPECT_EQ(kind, 0x4U);
}

TEST(WhenTheHostSizesBar0, ItIsAPowerOfTwoWithRoomForTheFunctionsRegisters) {
  std::uint64_t size = 0;
  HostWithAnEndpoint fixture{
      {.host = [&](PcieHost& host) { size = host.SizeOfBar0(kEndpoint); }}};

  fixture.platform.Run();

  EXPECT_TRUE(std::has_single_bit(size));
  EXPECT_GE(size, HostWithAnEndpoint::kFunctionSize);
}

TEST(WhenTheHostPlacesBar0, ItReadsBackTheAddressItChose) {
  std::uint64_t read_back = 0;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            host.PlaceBar0(kEndpoint, kPlace);
            read_back = host.PlaceOfBar0(kEndpoint);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(read_back, kPlace);
}

TEST(WhenBar0IsPlacedAndMemoryDecodingIsOn,
     AnAccessInsideItReachesTheFunctionAtItsOffset) {
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            host.PlaceBar0(kEndpoint, kPlace);
            host.Command(kEndpoint, PcieHost::kMemoryDecoding);
            host.Write(kPlace + 0x20, 0xC0FFEE);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(fixture.FunctionRegister(0x20), 0xC0FFEEU);
}

TEST(WhenMemoryDecodingIsOff,
     AnAccessToWhereBar0PointsGetsAnAddressErrorAndDoesNotReachTheFunction) {
  PciAccess write;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            host.PlaceBar0(kEndpoint, kPlace);
            write = host.Write(kPlace + 0x20, 0xC0FFEE);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(write.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  EXPECT_EQ(fixture.FunctionRegister(0x20), 0U);
}

TEST(WhenAnAccessInTheWindowIsOutsideBar0, ItGetsAnAddressError) {
  PciAccess read;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            host.PlaceBar0(kEndpoint, kPlace);
            host.Command(kEndpoint, PcieHost::kMemoryDecoding);
            read = host.Read(HostWithAnEndpoint::kWindowBase);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(read.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
}

TEST(WhenTheFunctionWritesToHostMemoryAndIsABusMaster, TheWriteLandsThere) {
  constexpr std::uint64_t kSomewhere = HostWithAnEndpoint::kMemoryBase + 0x100;
  const std::array<std::uint8_t, 4> written{0x11, 0x22, 0x33, 0x44};
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            host.Command(kEndpoint, PcieHost::kBusMastering);
          },
      .function =
          [&](BusDriver& function) {
            function.WaitFor(DmaStartsAt());
            function.Write(kSomewhere, written);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(fixture.HostMemory(kSomewhere), written);
}

TEST(WhenTheFunctionWritesToTheHostsBus,
     TheWriteArrivesMarkedAsFromBus0Device0Function0) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            host.Command(kEndpoint, PcieHost::kBusMastering);
          },
      .function =
          [](BusDriver& function) {
            function.WaitFor(DmaStartsAt());
            function.Write32(HostWithAnEndpoint::kMessagesBase, 0x1234);
          },
  }};

  fixture.platform.Run();

  EXPECT_THAT(fixture.messages,
              ::testing::ElementsAre(::testing::Field(
                  &RecordedAccess::requester_id, ::testing::Optional(0))));
}

// 🎓 A process bridge standing in for the link carries what a PCIe link's
// transactions say beyond address and bytes: down it, that an access is to
// a function's configuration space, and which function.
TEST(WhenTheLinkIsAProcessBridge, TheHostReadsTheIdsOfTheEndpointAcrossIt) {
  PcieHost::Identity ids;
  HostWithAnEndpoint fixture{
      {.host = [&](PcieHost& host) { ids = host.IdsOf(kEndpoint); }},
      Link::kAcrossAProcessBridge};

  fixture.platform.Run();

  EXPECT_EQ(ids.vendor, HostWithAnEndpoint::kVendorId);
  EXPECT_EQ(ids.device, HostWithAnEndpoint::kDeviceId);
}

// And up it, which function sent a transaction.
TEST(WhenTheLinkIsAProcessBridge, TheFunctionsWriteArrivesMarkedAsFromIt) {
  HostWithAnEndpoint fixture{
      {
          .host =
              [](PcieHost& host) {
                host.Command(kEndpoint, PcieHost::kBusMastering);
              },
          .function =
              [](BusDriver& function) {
                function.WaitFor(DmaStartsAt());
                function.Write32(HostWithAnEndpoint::kMessagesBase, 0x1234);
              },
      },
      Link::kAcrossAProcessBridge};

  fixture.platform.Run();

  EXPECT_THAT(fixture.messages,
              ::testing::ElementsAre(::testing::Field(
                  &RecordedAccess::requester_id, ::testing::Optional(0))));
}

// 🎓 A root complex ends the CPU's access and makes a transaction of its
// own on the link, a TLP, so what the CPU put on its access for its own bus
// stays there: a link that carries only PCIe's, as a process bridge does,
// takes the access all the same.
TEST(WhenTheLinkIsAProcessBridge,
     AnAccessCarryingTheHostCpusOwnExtensionIsAnsweredAcrossIt) {
  std::array<std::uint8_t, 4> ids{};
  HartsOwn harts_own;
  HostWithAnEndpoint fixture{
      {
          .host =
              [&](PcieHost& host) {
                host.Bus().ReadShaped(HostWithAnEndpoint::kEcamBase + kIds, ids,
                                      [&](tlm::tlm_generic_payload& access) {
                                        access.set_extension(&harts_own);
                                      });
              },
      },
      Link::kAcrossAProcessBridge};

  fixture.platform.Run();

  EXPECT_EQ(socpuppet::LoadLittleEndian<std::uint32_t>(ids),
            (std::uint32_t{HostWithAnEndpoint::kDeviceId} << 16U) |
                HostWithAnEndpoint::kVendorId);
}

TEST(WhenTheLinkIsAProcessBridge,
     TheHostLooksAtConfigurationSpaceByDebugAccessAcrossIt) {
  // The actors are Actors() and not {}: clang-tidy 23 takes the comma after
  // an empty {} for a trailing one (docs/upstream.md).
  HostWithAnEndpoint fixture{HostWithAnEndpoint::Actors(),
                             Link::kAcrossAProcessBridge};
  fixture.platform.Run();

  EXPECT_EQ(fixture.HostLooksAt(HostWithAnEndpoint::kEcamBase + kIds),
            (std::uint32_t{HostWithAnEndpoint::kDeviceId} << 16U) |
                HostWithAnEndpoint::kVendorId);
}

// The endpoint above is function 0:0.0, whose number is 0, as an
// extension that lost its value would say: what crosses is checked here.
TEST(APcieLinksExtensions, CrossAsBytesWithTheValuesTheyHad) {
  PcieConfigurationAccess access{0x1234};
  PcieRequesterId requester{0xBEEF};
  tlm::tlm_generic_payload here;
  here.set_extension(&access);
  here.set_extension(&requester);
  const ProcessBridgeExtensions extensions = PcieLinkExtensions();
  const std::optional<std::vector<std::uint8_t>> bytes =
      extensions.BytesOf(here);
  here.clear_extension(&access);
  here.clear_extension(&requester);

  // Not ASSERT_TRUE, which clang-tidy does not take for a check of it.
  if (!bytes) FAIL() << "the link's extensions gave no bytes for it";
  tlm::tlm_generic_payload there;
  ASSERT_TRUE(extensions.PutOn(*bytes, there));

  ASSERT_NE(ConfigurationAccessOf(there), nullptr);
  EXPECT_EQ(ConfigurationAccessOf(there)->to, 0x1234);
  EXPECT_EQ(RequesterIdOf(there), 0xBEEF);
}

// 🎓 A configuration access says whether it is for the device at the link's
// far end (type 0) or for one further down (type 1).
TEST(APcieLinksExtensions, CrossAsBytesWithTheConfigurationAccesssType) {
  PcieConfigurationAccess access{0x1234, PcieConfigurationType::kType1};
  tlm::tlm_generic_payload here;
  here.set_extension(&access);
  const ProcessBridgeExtensions extensions = PcieLinkExtensions();
  const std::optional<std::vector<std::uint8_t>> bytes =
      extensions.BytesOf(here);
  here.clear_extension(&access);

  // Not ASSERT_TRUE, which clang-tidy does not take for a check of it.
  if (!bytes) FAIL() << "the link's extensions gave no bytes for it";
  tlm::tlm_generic_payload there;
  ASSERT_TRUE(extensions.PutOn(*bytes, there));

  ASSERT_NE(ConfigurationAccessOf(there), nullptr);
  EXPECT_EQ(ConfigurationAccessOf(there)->type, PcieConfigurationType::kType1);
}

TEST(WhenTheFunctionWritesToHostMemoryAndIsNotABusMaster,
     TheWriteIsRefusedAndNothingLands) {
  constexpr std::uint64_t kSomewhere = HostWithAnEndpoint::kMemoryBase + 0x100;
  const std::array<std::uint8_t, 4> written{0x11, 0x22, 0x33, 0x44};
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  HostWithAnEndpoint fixture{{
      .function =
          [&](BusDriver& function) {
            response = function.Write(kSomewhere, written);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(response, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_EQ(fixture.HostMemory(kSomewhere),
            (std::array<std::uint8_t, 4>{0, 0, 0, 0}));
}

TEST(WhenTheHostLooksAtTheFunctionsRegistersByDebugAccess,
     ItSeesThemWhereBar0WasPlaced) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            host.PlaceBar0(kEndpoint, kPlace);
            host.Command(kEndpoint, PcieHost::kMemoryDecoding);
            host.Write(kPlace + 0x10, 0xC0FFEE);
          },
  }};
  fixture.platform.Run();

  EXPECT_EQ(fixture.HostLooksAt(kPlace + 0x10), 0xC0FFEEU);
}

TEST(WhenTheHostLooksAtConfigurationSpaceByDebugAccess, ItSeesTheIds) {
  HostWithAnEndpoint fixture{{}};
  fixture.platform.Run();

  EXPECT_EQ(fixture.HostLooksAt(HostWithAnEndpoint::kEcamBase + kIds),
            (std::uint32_t{HostWithAnEndpoint::kDeviceId} << 16U) |
                HostWithAnEndpoint::kVendorId);
}

TEST(WhenTheFunctionLooksAtHostMemoryByDebugAccess, ItSeesIt) {
  HostWithAnEndpoint fixture{{}};
  fixture.platform.Run();
  fixture.PlantInHostMemory(HostWithAnEndpoint::kMemoryBase + 0x10, 0xC0FFEE);

  EXPECT_EQ(fixture.FunctionLooksAt(HostWithAnEndpoint::kMemoryBase + 0x10),
            0xC0FFEEU);
}

TEST(WhenTheHostWalksTheCapabilityList,
     ItFindsMsixWithOneVectorForEachInterruptLine) {
  std::optional<PcieHost::Msix> msix;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            host.PlaceBar0(kEndpoint, kPlace);
            msix = host.FindMsix(kEndpoint);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(msix.value_or(PcieHost::Msix{}).vectors,
            HostWithAnEndpoint::kVectors);
}

TEST(WhenAVectorIsSetUpAndItsInterruptLineRises,
     ItsDataIsWrittenToItsAddressOnce) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MaskVector(msix, kVector, false);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(1));
}

TEST(WhenAVectorIsSetUpAndItsInterruptLineRises,
     ItsMessageIsMarkedAsFromBus0Device0Function0) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MaskVector(msix, kVector, false);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_THAT(fixture.messages,
              ::testing::ElementsAre(::testing::Field(
                  &RecordedAccess::requester_id, ::testing::Optional(0))));
}

TEST(WhenAMessageIsSentToAnAddressNothingAnswers,
     TheStatusRegisterSaysAMasterAbortWasReceived) {
  // Outside everything on the host's bus.
  constexpr std::uint64_t kNowhere = 0x5000'0000;
  std::uint16_t status = 0;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            const PcieHost::Msix msix =
                SetUpVectorOne(host, {.address = kNowhere});
            host.MaskVector(msix, kVector, false);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
            // Until after the line has risen.
            host.WaitFor(2 * LineRisesAt());
            status = host.StatusOf(kEndpoint);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_TRUE(status & PcieHost::kReceivedMasterAbort);
}

TEST(WhenAnInterruptLineRisesASecondTime, ASecondMessageIsSent) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MaskVector(msix, kVector, false);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
          },
      .line =
          [](LineDriver& line) {
            RaiseTheLineOnce(line);
            line.WaitFor(sc_core::sc_time{10, sc_core::SC_NS});
            line.Set(false);
            line.WaitFor(sc_core::sc_time{10, sc_core::SC_NS});
            line.Set(true);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(2));
}

TEST(WhenMsixIsNotEnabled, ARisingInterruptLineSendsNothing) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MaskVector(msix, kVector, false);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(0));
}

TEST(WhenTheDeviceIsNotABusMaster, ARisingInterruptLineSendsNothing) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix =
                SetUpVectorOne(host, {.command = PcieHost::kMemoryDecoding});
            host.MaskVector(msix, kVector, false);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(0));
}

TEST(WhenAVectorIsMasked, ItsRisingInterruptLineSendsNothingAndIsPending) {
  bool pending = false;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
            // Until after the line has risen.
            host.WaitFor(2 * LineRisesAt());
            pending = host.IsPending(msix, kVector);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(0));
  EXPECT_TRUE(pending);
}

TEST(WhenAPendingVectorIsUnmasked, ItsMessageIsSentAndItIsNoLongerPending) {
  bool pending = true;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
            // Until after the line has risen.
            host.WaitFor(2 * LineRisesAt());
            host.MaskVector(msix, kVector, false);
            // After the message has had time to go.
            host.WaitFor(sc_core::sc_time{10, sc_core::SC_NS});
            pending = host.IsPending(msix, kVector);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(1));
  EXPECT_FALSE(pending);
}

TEST(WhenEveryVectorIsMaskedAtOnce, ARisingInterruptLineSendsNothing) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MaskVector(msix, kVector, false);
            host.MsixControl(
                kEndpoint, msix,
                PcieHost::kMsixEnable | PcieHost::kMsixMaskEveryVector);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(0));
}

TEST(WhenTheHostWritesToThePendingBits, APendingVectorStaysPending) {
  bool pending = false;
  HostWithAnEndpoint fixture{{
      .host =
          [&](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
            // Until after the line has risen.
            host.WaitFor(2 * LineRisesAt());
            host.Write(msix.pending, 0);
            pending = host.IsPending(msix, kVector);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_TRUE(pending);
}

TEST(WhenEveryVectorIsUnmaskedAgain, AVectorThatRoseMeanwhileIsSent) {
  // A driver switches MSI-X on with every vector masked while it fills in
  // the table, and lets them all through at once when it is done. An
  // interrupt that came in between must not be lost.
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix = SetUpVectorOne(host);
            host.MaskVector(msix, kVector, false);
            host.MsixControl(
                kEndpoint, msix,
                PcieHost::kMsixEnable | PcieHost::kMsixMaskEveryVector);
            // Until after the line has risen.
            host.WaitFor(2 * LineRisesAt());
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(1));
}

TEST(WhenTheDeviceBecomesABusMaster, AVectorThatRoseBeforeIsSent) {
  HostWithAnEndpoint fixture{{
      .host =
          [](PcieHost& host) {
            const PcieHost::Msix msix =
                SetUpVectorOne(host, {.command = PcieHost::kMemoryDecoding});
            host.MaskVector(msix, kVector, false);
            host.MsixControl(kEndpoint, msix, PcieHost::kMsixEnable);
            // Until after the line has risen.
            host.WaitFor(2 * LineRisesAt());
            host.Command(kEndpoint, PcieHost::kBusMastering);
          },
      .line = RaiseTheLineOnce,
  }};

  fixture.platform.Run();

  EXPECT_EQ(Received(fixture.messages), Messages(1));
}

// A root complex offers an access down each link in turn (pcie_link.h),
// so a refusal must not make the access later for the next device.
TEST(WhenAnEndpointRefusesAMemoryAccess, ItTakesNoTimeOverIt) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  sc_core::sc_time delay = Lead();
  AnEndpointOnItsOwn fixture{{
      .link =
          [&](BusDriver& link) {
            // Its BAR is not placed, so no memory access is for it.
            std::array<std::uint8_t, 4> data{};
            response = Transport(link.socket, tlm::TLM_WRITE_COMMAND,
                                 HostWithAnEndpoint::kWindowBase, data, delay);
          },
  }};

  fixture.platform.Run();

  ASSERT_EQ(response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  EXPECT_EQ(delay, Lead());
}

TEST(WhenTheEndpointIsSentAConfigurationWriteForBus2Device3Function1,
     ItsDmaIsMarkedAsFrom0x0219) {
  // Bus 2 << 8 | device 3 << 3 | function 1.
  constexpr std::uint16_t kBus2Device3Function1 = 0x0219;
  // Anywhere will do: everything that comes up the link is written down.
  constexpr std::uint64_t kAnywhere = 0x0;
  AnEndpointOnItsOwn fixture{{
      .link =
          [](BusDriver& link) {
            ConfigurationWrite(link, kBus2Device3Function1, PcieHost::kCommand,
                               PcieHost::kBusMastering);
          },
      .function =
          [](BusDriver& function) {
            function.WaitFor(DmaStartsAt());
            function.Write32(kAnywhere, 0x1234);
          },
  }};

  fixture.platform.Run();

  EXPECT_THAT(fixture.up, ::testing::ElementsAre(::testing::Field(
                              &RecordedAccess::requester_id,
                              ::testing::Optional(kBus2Device3Function1))));
}

TEST(WhenTheHostReadsTheIdsOfDevice1OfTwo, ItGetsTheSecondEndpoints) {
  PcieHost::Identity ids;
  HostWithTwoEndpoints fixture{{
      .host =
          [&](PcieHost& host) {
            ids = host.IdsOf(HostWithTwoEndpoints::kSecond);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(ids.device, HostWithTwoEndpoints::kSecondDeviceId);
}

TEST(WhenTheHostReadsTheIdsOfDevice0OfTwo, ItGetsTheFirstEndpoints) {
  PcieHost::Identity ids;
  HostWithTwoEndpoints fixture{{
      .host =
          [&](PcieHost& host) {
            ids = host.IdsOf(HostWithTwoEndpoints::kFirst);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(ids.device, HostWithTwoEndpoints::kFirstDeviceId);
}

TEST(WhenTheHostWritesInsideTheFirstOfTwoPlacedBars,
     TheWriteReachesTheFirstFunctionAndNotTheSecond) {
  HostWithTwoEndpoints fixture{{
      .host =
          [](PcieHost& host) {
            PlaceBoth(host);
            host.Write(kFirstPlace + 0x20, 0xC0FFEE);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(fixture.FunctionRegister("first", 0x20), 0xC0FFEEU);
  EXPECT_EQ(fixture.FunctionRegister("second", 0x20), 0U);
}

TEST(WhenTheHostWritesInsideTheSecondOfTwoPlacedBars,
     TheWriteReachesTheSecondFunctionAndNotTheFirst) {
  HostWithTwoEndpoints fixture{{
      .host =
          [](PcieHost& host) {
            PlaceBoth(host);
            host.Write(kSecondPlace + 0x20, 0xC0FFEE);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(fixture.FunctionRegister("second", 0x20), 0xC0FFEEU);
  EXPECT_EQ(fixture.FunctionRegister("first", 0x20), 0U);
}

TEST(WhenTheHostLooksInsideTheSecondOfTwoPlacedBarsByDebugAccess,
     ItSeesTheSecondFunctionsRegisters) {
  HostWithTwoEndpoints fixture{{
      .host =
          [](PcieHost& host) {
            PlaceBoth(host);
            host.Write(kSecondPlace + 0x10, 0xC0FFEE);
          },
  }};
  fixture.platform.Run();

  EXPECT_EQ(fixture.HostLooksAt(kSecondPlace + 0x10), 0xC0FFEEU);
}

TEST(WhenTheSecondOfTwoFunctionsWritesToTheHostsBus,
     TheWriteArrivesMarkedAsFromBus0Device1Function0) {
  // Bus 0 << 8 | device 1 << 3 | function 0.
  constexpr std::uint16_t kBus0Device1Function0 = 0x0008;
  HostWithTwoEndpoints fixture{{
      .host =
          [](PcieHost& host) {
            host.Command(HostWithTwoEndpoints::kSecond,
                         PcieHost::kBusMastering);
          },
      .second_function =
          [](BusDriver& function) {
            function.WaitFor(DmaStartsAt());
            function.Write32(HostWithAnEndpoint::kMessagesBase, 0x1234);
          },
  }};

  fixture.platform.Run();

  EXPECT_THAT(fixture.messages,
              ::testing::ElementsAre(::testing::Field(
                  &RecordedAccess::requester_id,
                  ::testing::Optional(kBus0Device1Function0))));
}

TEST(WhenAnAccessInTheWindowIsOutsideBothOfTwoPlacedBars,
     ItGetsAnAddressError) {
  PciAccess read;
  HostWithTwoEndpoints fixture{{
      .host =
          [&](PcieHost& host) {
            PlaceBoth(host);
            read = host.Read(HostWithAnEndpoint::kWindowBase);
          },
  }};

  fixture.platform.Run();

  EXPECT_EQ(read.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
}

// TLM-2.0 has an initiator send an access marked incomplete, and a target
// that answers it change the mark.
TEST(WhenTheFirstOfTwoDevicesRefusesAMemoryAccess,
     TheSecondIsHandedItIncomplete) {
  HostWithAStandInOnEachLink fixture{tlm::TLM_ADDRESS_ERROR_RESPONSE,
                                     [](BusDriver& host) { WriteAhead(host); }};

  fixture.platform.Run();

  ASSERT_EQ(fixture.handed_to_second.size(), 1U);
  EXPECT_EQ(fixture.handed_to_second[0].status, tlm::TLM_INCOMPLETE_RESPONSE);
}

// ⚠️ An answer other than an address error claims the access, even one
// that is an error: one device's fault hides every device after it.
TEST(WhenTheFirstOfTwoDevicesAnswersAMemoryAccessWithAnotherError,
     TheHostGetsThatErrorAndTheSecondIsNotOfferedTheAccess) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  HostWithAStandInOnEachLink fixture{
      tlm::TLM_GENERIC_ERROR_RESPONSE,
      [&](BusDriver& host) { response = WriteAhead(host); }};

  fixture.platform.Run();

  EXPECT_EQ(response, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_THAT(fixture.handed_to_second, ::testing::IsEmpty());
}

TEST(WhenARootComplexIsGivenMoreDevicesThanABusHasRoomFor, ItIsRefused) {
  Platform platform{BuiltinComponents()};

  EXPECT_THAT(
      [&] {
        platform.Add("rc", "pcie_root_complex",
                     {{"mmio_base", 0}, {"devices", 33}});
      },
      ::testing::ThrowsMessage<std::invalid_argument>(
          ::testing::HasSubstr("devices")));
}

TEST(WhenARootComplexIsGivenNoDevices, ItIsRefused) {
  Platform platform{BuiltinComponents()};

  EXPECT_THAT(
      [&] {
        platform.Add("rc", "pcie_root_complex",
                     {{"mmio_base", 0}, {"devices", 0}});
      },
      ::testing::ThrowsMessage<std::invalid_argument>(
          ::testing::HasSubstr("devices")));
}

// ---- Root ports: each link beneath a bridge of its own on bus 0.

// What a root complex's root ports say they are: socpuppet's ("SP"), and
// its root port ("RP").
constexpr std::uint16_t kRootPortVendorId = 0x5350;
constexpr std::uint16_t kRootPortDeviceId = 0x5250;
// A bridge from one PCI bus to another.
constexpr std::uint32_t kPciToPciBridge = 0x06'04'00;
// Where the two root ports are: devices 0 and 1 on the root complex's bus.
constexpr PciAddress kRootPort0{.bus = 0, .device = 0, .function = 0};
constexpr PciAddress kRootPort1{.bus = 0, .device = 1, .function = 0};
// The first device on that bus past them, where nobody is.
constexpr PciAddress kPastTheRootPorts{.bus = 0, .device = 2, .function = 0};
// Where the two endpoints are once the host has numbered the bus beneath
// each port: device 0 of buses 1 and 2.
constexpr PciAddress kBeneathPort0{.bus = 1, .device = 0, .function = 0};
constexpr PciAddress kBeneathPort1{.bus = 2, .device = 0, .function = 0};

// What a host does first with each root port: numbers the bus beneath it,
// in the order it finds them, as Linux does. Neither has a bus beneath
// its own, so each port's secondary bus is also its last.
void NumberTheBusBeneathEachPort(PcieHost& host) {
  host.NumberBuses(kRootPort0, 0, kBeneathPort0.bus, kBeneathPort0.bus);
  host.NumberBuses(kRootPort1, 0, kBeneathPort1.bus, kBeneathPort1.bus);
}

TEST(WhenTheHostScansBus0OfARootComplexWithTwoRootPorts,
     ItFindsABridgeAtDevices0And1AndNobodyAfter) {
  std::vector<std::uint32_t> classes;
  PciAccess past{};
  HostWithTwoEndpoints fixture{
      {
          .host =
              [&](PcieHost& host) {
                classes.push_back(host.ClassCodeOf(kRootPort0));
                classes.push_back(host.ClassCodeOf(kRootPort1));
                past = host.ReadConfig(kPastTheRootPorts, kIds);
              },
      },
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_THAT(classes,
              ::testing::ElementsAre(kPciToPciBridge, kPciToPciBridge));
  EXPECT_EQ(past.value, 0xFFFF'FFFFU);
}

TEST(WhenTheHostReadsTheIdsOfARootPort, ItGetsSocpuppetsRootPorts) {
  PcieHost::Identity ids;
  HostWithTwoEndpoints fixture{
      {.host = [&](PcieHost& host) { ids = host.IdsOf(kRootPort1); }},
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(ids.vendor, kRootPortVendorId);
  EXPECT_EQ(ids.device, kRootPortDeviceId);
}

// A debugger looks at a root port as it looks at an endpoint, through the
// configuration window.
TEST(WhenTheHostLooksAtARootPortsIdsByDebugAccess, ItSeesSocpuppetsRootPort) {
  // Device 1 of bus 0: 32 KiB into the window, 4 KiB for each of the eight
  // functions of device 0 before it.
  constexpr std::uint64_t kRootPort1Ids =
      HostWithAnEndpoint::kEcamBase + 0x8000 + kIds;
  // Actors() and not {}, as above (docs/upstream.md).
  HostWithTwoEndpoints fixture{HostWithTwoEndpoints::Actors(),
                               Topology::kRootPorts};

  const std::uint32_t ids = fixture.HostLooksAt(kRootPort1Ids);

  EXPECT_EQ(ids, std::uint32_t{kRootPortDeviceId} << 16U | kRootPortVendorId);
}

TEST(WhenTheHostHasNumberedTheBusBeneathEachRootPort,
     ItFindsEachEndpointOnTheBusBeneathItsPort) {
  PcieHost::Identity first;
  PcieHost::Identity second;
  HostWithTwoEndpoints fixture{{
                                   .host =
                                       [&](PcieHost& host) {
                                         NumberTheBusBeneathEachPort(host);
                                         first = host.IdsOf(kBeneathPort0);
                                         second = host.IdsOf(kBeneathPort1);
                                       },
                               },
                               Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(first.device, HostWithTwoEndpoints::kFirstDeviceId);
  EXPECT_EQ(second.device, HostWithTwoEndpoints::kSecondDeviceId);
}

// 🎓 A link has one device at its far end, so on the bus beneath a root
// port there is only ever device 0.
TEST(WhenTheHostReadsDevice1OnTheBusBeneathARootPort, ItReadsAsEmpty) {
  PciAccess read{};
  HostWithTwoEndpoints fixture{
      {
          .host =
              [&](PcieHost& host) {
                NumberTheBusBeneathEachPort(host);
                read = host.ReadConfig({.bus = kBeneathPort1.bus, .device = 1},
                                       kIds);
              },
      },
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(read.value, 0xFFFF'FFFFU);
}

TEST(WhenTheHostReadsABusThatIsBeneathNoRootPort, ItReadsAsEmpty) {
  PciAccess read{};
  HostWithTwoEndpoints fixture{{
                                   .host =
                                       [&](PcieHost& host) {
                                         // Port 0 has bus 1 beneath it, and
                                         // nobody has bus 2.
                                         host.NumberBuses(kRootPort0, 0, 1, 1);
                                         read = host.ReadConfig(
                                             {.bus = 2, .device = 0}, kIds);
                                       },
                               },
                               Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(read.value, 0xFFFF'FFFFU);
}

// 🎓 A bridge passes on an access to any bus the host has said is beneath
// it, for a bridge further down to take. An endpoint has nothing beneath it,
// so it does not take one for its own.
TEST(WhenTheHostReadsABusPastTheEndpointBeneathARootPort, ItReadsAsEmpty) {
  PciAccess read{};
  HostWithTwoEndpoints fixture{{
                                   .host =
                                       [&](PcieHost& host) {
                                         // Port 0 is told of a second bus
                                         // beneath it, bus 2.
                                         host.NumberBuses(kRootPort0, 0, 1, 2);
                                         read = host.ReadConfig(
                                             {.bus = 2, .device = 0}, kIds);
                                       },
                               },
                               Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(read.response, tlm::TLM_OK_RESPONSE);
  EXPECT_EQ(read.value, 0xFFFF'FFFFU);
}

TEST(WhenADebuggerLooksAtABusPastTheEndpointBeneathARootPort, ItReadsAsEmpty) {
  constexpr std::uint64_t kBus2Ids =
      HostWithAnEndpoint::kEcamBase + 0x20'0000 + kIds;
  HostWithTwoEndpoints fixture{
      {.host = [](PcieHost& host) { host.NumberBuses(kRootPort0, 0, 1, 2); }},
      Topology::kRootPorts};
  fixture.platform.Run();

  EXPECT_EQ(fixture.HostLooksAt(kBus2Ids), 0xFFFF'FFFFU);
}

// A host may number the buses in any order it likes: what decides where a
// configuration access goes is the bus number in each port.
TEST(WhenTheHostNumbersTheRootPortsBusesTheOtherWayRound,
     EachEndpointIsOnItsOwnPortsBus) {
  PcieHost::Identity on_bus_1;
  PcieHost::Identity on_bus_2;
  HostWithTwoEndpoints fixture{
      {
          .host =
              [&](PcieHost& host) {
                host.NumberBuses(kRootPort0, 0, 2, 2);
                host.NumberBuses(kRootPort1, 0, 1, 1);
                on_bus_1 = host.IdsOf({.bus = 1, .device = 0});
                on_bus_2 = host.IdsOf({.bus = 2, .device = 0});
              },
      },
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(on_bus_1.device, HostWithTwoEndpoints::kSecondDeviceId);
  EXPECT_EQ(on_bus_2.device, HostWithTwoEndpoints::kFirstDeviceId);
}

// Where the tests of a root port's window open each port's: a MiB each,
// the first two of the memory window.
constexpr std::uint32_t kPort0Window = HostWithAnEndpoint::kWindowBase;
constexpr std::uint32_t kPort1Window = HostWithAnEndpoint::kWindowBase + kMiB;

// The host's PCI code, on a bus with nothing but configuration accesses
// and memory accesses to make.
PcieHost HostOn(BusDriver& bus) {
  return PcieHost{bus, HostWithAnEndpoint::kEcamBase};
}

// Gives a root port the MiB at `base` as its memory window.
void GiveAWindow(PcieHost& host, PciAddress port, std::uint32_t base) {
  host.OpenMemoryWindow(port, base, base + kMiB - 1);
}

// What a host does to a root port before anything beneath it can be
// reached in memory: gives it a window, and switches memory on in its
// command register.
void OpenAWindow(PcieHost& host, PciAddress port, std::uint32_t base) {
  GiveAWindow(host, port, base);
  host.Command(port, PcieHost::kMemoryDecoding);
}

// 🎓 With root ports nothing is offered round: the root complex reads each
// port's window and sends an access down the one link whose port holds
// it. So a device that answers everything with an error is not even asked
// about an access that is another's.
TEST(WhenAMemoryAccessFallsInTheSecondRootPortsWindow,
     OnlyTheDeviceBeneathThatPortIsOfferedIt) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  HostWithAStandInOnEachLink fixture{
      tlm::TLM_GENERIC_ERROR_RESPONSE,
      [&](BusDriver& bus) {
        PcieHost host = HostOn(bus);
        OpenAWindow(host, kRootPort0, kPort0Window);
        OpenAWindow(host, kRootPort1, kPort1Window);
        response = WriteAhead(bus, kPort1Window);
      },
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(response, tlm::TLM_OK_RESPONSE);
  EXPECT_THAT(fixture.handed_to_first, ::testing::IsEmpty());
  EXPECT_EQ(fixture.handed_to_second.size(), 1U);
}

TEST(WhenAMemoryAccessFallsInNoRootPortsWindow,
     TheRootComplexAnswersItWithAnAddressErrorAndNoDeviceIsOfferedIt) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  HostWithAStandInOnEachLink fixture{tlm::TLM_OK_RESPONSE,
                                     [&](BusDriver& bus) {
                                       // Port 1's window is never opened.
                                       PcieHost host = HostOn(bus);
                                       OpenAWindow(host, kRootPort0,
                                                   kPort0Window);
                                       response = WriteAhead(bus, kPort1Window);
                                     },
                                     Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  EXPECT_THAT(fixture.handed_to_first, ::testing::IsEmpty());
  EXPECT_THAT(fixture.handed_to_second, ::testing::IsEmpty());
}

// A port's window means nothing until the host switches memory on in its
// command register, as an endpoint's BAR means nothing until then.
TEST(WhenARootPortHasAWindowAndMemoryIsNotSwitchedOn,
     ItPassesNothingDownAndTheRootComplexAnswersWithAnAddressError) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  HostWithAStandInOnEachLink fixture{tlm::TLM_OK_RESPONSE,
                                     [&](BusDriver& bus) {
                                       PcieHost host = HostOn(bus);
                                       GiveAWindow(host, kRootPort1,
                                                   kPort1Window);
                                       response = WriteAhead(bus, kPort1Window);
                                     },
                                     Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  EXPECT_THAT(fixture.handed_to_first, ::testing::IsEmpty());
  EXPECT_THAT(fixture.handed_to_second, ::testing::IsEmpty());
}

// What a driver does before it uses either endpoint beneath the root
// ports: numbers each port's bus, opens each port's window (the first MiB
// of the memory window for port 0's, the second for port 1's) and lets
// each port be a bus master, then places each endpoint's registers at the
// start of its port's window and switches on memory and bus mastering in
// it.
void BringUpBothBeneathRootPorts(PcieHost& host) {
  constexpr std::uint32_t kBoth =
      PcieHost::kMemoryDecoding | PcieHost::kBusMastering;
  NumberTheBusBeneathEachPort(host);
  for (const auto& [port, endpoint, window] : {
           std::tuple{kRootPort0, kBeneathPort0, kPort0Window},
           std::tuple{kRootPort1, kBeneathPort1, kPort1Window},
       }) {
    GiveAWindow(host, port, window);
    host.Command(port, kBoth);
    host.PlaceBar0(endpoint, window);
    host.Command(endpoint, kBoth);
  }
}

TEST(WhenTheHostWritesInsideTheBarOfTheEndpointBeneathRootPort1,
     TheWriteReachesTheSecondFunctionAndNotTheFirst) {
  HostWithTwoEndpoints fixture{{
                                   .host =
                                       [](PcieHost& host) {
                                         BringUpBothBeneathRootPorts(host);
                                         host.Write(kPort1Window + 0x20,
                                                    0xC0FFEE);
                                       },
                               },
                               Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(fixture.FunctionRegister("second", 0x20), 0xC0FFEEU);
  EXPECT_EQ(fixture.FunctionRegister("first", 0x20), 0U);
}

// The first endpoint's registers are placed where port 1's window is, and
// so where port 0 passes nothing on: on the flat bus the first endpoint
// would claim an access there, and beneath a root port it is never offered
// it.
void PlaceTheFirstEndpointInPort1sWindow(PcieHost& host) {
  BringUpBothBeneathRootPorts(host);
  // Port 1's endpoint moves away, and port 0's moves into port 1's window.
  host.PlaceBar0(kBeneathPort1, kPort1Window + 0x8'0000);
  host.PlaceBar0(kBeneathPort0, kPort1Window);
}

TEST(WhenTheHostWritesToAnEndpointsBarOutsideItsRootPortsWindow,
     ItGetsAnAddressError) {
  PciAccess write{};
  HostWithTwoEndpoints fixture{
      {
          .host =
              [&](PcieHost& host) {
                PlaceTheFirstEndpointInPort1sWindow(host);
                write = host.Write(kPort1Window, 0xC0FFEE);
              },
      },
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(write.response, tlm::TLM_ADDRESS_ERROR_RESPONSE);
}

TEST(WhenADebuggerLooksAtAnEndpointsBarOutsideItsRootPortsWindow,
     ItSeesNothingThere) {
  // The function's registers are a RAM, so a debugger that reached them
  // would read back what was put there.
  constexpr std::uint32_t kMarker = 0xC0FFEE;
  HostWithTwoEndpoints fixture{{.host = PlaceTheFirstEndpointInPort1sWindow},
                               Topology::kRootPorts};
  fixture.platform.Run();
  fixture.PutInFunctionRegister("first", 0, kMarker);

  const std::uint32_t seen = fixture.HostLooksAt(kPort1Window);

  EXPECT_NE(seen, kMarker);
}

TEST(WhenTheEndpointBeneathRootPort1OnBus2WritesToTheHostsBus,
     TheWriteArrivesMarkedAsFromBus2Device0Function0) {
  // Bus 2 << 8 | device 0 << 3 | function 0.
  constexpr std::uint16_t kBus2Device0Function0 = 0x0200;
  HostWithTwoEndpoints fixture{
      {
          .host = BringUpBothBeneathRootPorts,
          .second_function =
              [](BusDriver& function) {
                function.WaitFor(DmaStartsAt());
                function.Write32(HostWithAnEndpoint::kMessagesBase, 0x1234);
              },
      },
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_THAT(fixture.messages,
              ::testing::ElementsAre(::testing::Field(
                  &RecordedAccess::requester_id,
                  ::testing::Optional(kBus2Device0Function0))));
}

// 🎓 A root port passes up what its device sends (DMA, and interrupt
// messages) only once the host has let the port be a bus master, as an
// endpoint sends nothing up until then.
TEST(WhenARootPortIsNotABusMaster, WhatItsDeviceSendsUpIsRefused) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  HostWithTwoEndpoints fixture{
      {
          .host =
              [](PcieHost& host) {
                BringUpBothBeneathRootPorts(host);
                host.StopCommand(kRootPort1, PcieHost::kBusMastering);
              },
          .second_function =
              [&](BusDriver& function) {
                function.WaitFor(DmaStartsAt());
                response =
                    function.Write32(HostWithAnEndpoint::kMessagesBase, 0x1234);
              },
      },
      Topology::kRootPorts};

  fixture.platform.Run();

  EXPECT_EQ(response, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_THAT(fixture.messages, ::testing::IsEmpty());
}

// 🎓 Whatever way an access goes down a link, it goes as the root
// complex's own transaction, as a real one makes a TLP: what the host's CPU
// put on its access for its own bus (DBT-RISE puts its hart's number) does
// not go with it. Flat and with root ports, by transport and by a
// debugger's.
class WhenTheHostsAccessCarriesSomethingOfItsOwn
    : public ::testing::TestWithParam<std::tuple<Topology, bool>> {
 protected:
  // A read of `address` carrying the CPU's own note, by debug transport if
  // the test's second parameter says so.
  void ReadCarryingTheHostsOwn(BusDriver& bus, std::uint64_t address) const {
    std::array<std::uint8_t, 4> data{};
    HartsOwn harts_own;
    tlm::tlm_generic_payload access;
    SetUpAccess(access, tlm::TLM_READ_COMMAND, address, data);
    access.set_extension(&harts_own);
    if (std::get<1>(GetParam())) {
      bus.socket->transport_dbg(access);
    } else {
      sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
      bus.socket->b_transport(access, delay);
    }
    access.clear_extension(&harts_own);
  }

  Topology GivenTopology() const { return std::get<0>(GetParam()); }

  // The second device: on bus 0 of the flat bus, and with root ports on
  // the bus beneath port 1, once the host has set the ports up.
  PciAddress SecondDevice() const {
    return GivenTopology() == Topology::kRootPorts
               ? kBeneathPort1
               : PciAddress{.bus = 0, .device = 1, .function = 0};
  }

  void SetUpThePorts(PcieHost& host) const {
    if (GivenTopology() != Topology::kRootPorts) return;
    NumberTheBusBeneathEachPort(host);
    OpenAWindow(host, kRootPort0, kPort0Window);
    OpenAWindow(host, kRootPort1, kPort1Window);
  }

  // Every access either device was handed.
  static std::vector<Handed> AllHanded(
      const HostWithAStandInOnEachLink& fixture) {
    std::vector<Handed> all = fixture.handed_to_first;
    all.insert(all.end(), fixture.handed_to_second.begin(),
               fixture.handed_to_second.end());
    return all;
  }
};

TEST_P(WhenTheHostsAccessCarriesSomethingOfItsOwn,
       AConfigurationAccessGoesDownALinkWithoutIt) {
  HostWithAStandInOnEachLink fixture{
      tlm::TLM_ADDRESS_ERROR_RESPONSE,
      [&](BusDriver& bus) {
        PcieHost host = HostOn(bus);
        SetUpThePorts(host);
        ReadCarryingTheHostsOwn(bus,
                                host.ConfigAddressOf(SecondDevice(), kIds));
      },
      GivenTopology()};

  fixture.platform.Run();

  ASSERT_THAT(fixture.handed_to_second, ::testing::Not(::testing::IsEmpty()));
  EXPECT_THAT(AllHanded(fixture), ::testing::Each(::testing::Field(
                                      &Handed::carried_the_hosts_own, false)));
}

TEST_P(WhenTheHostsAccessCarriesSomethingOfItsOwn,
       AMemoryAccessGoesDownALinkWithoutIt) {
  HostWithAStandInOnEachLink fixture{tlm::TLM_ADDRESS_ERROR_RESPONSE,
                                     [&](BusDriver& bus) {
                                       PcieHost host = HostOn(bus);
                                       SetUpThePorts(host);
                                       ReadCarryingTheHostsOwn(bus,
                                                               kPort1Window);
                                     },
                                     GivenTopology()};

  fixture.platform.Run();

  ASSERT_THAT(fixture.handed_to_second, ::testing::Not(::testing::IsEmpty()));
  EXPECT_THAT(AllHanded(fixture), ::testing::Each(::testing::Field(
                                      &Handed::carried_the_hosts_own, false)));
}

// "FlatByTransport", "WithRootPortsByDebug" and so on.
std::string TopologyAndHow(
    const ::testing::TestParamInfo<std::tuple<Topology, bool>>& param) {
  const auto [topology, debug] = param.param;
  return std::string(topology == Topology::kFlat ? "Flat" : "WithRootPorts") +
         (debug ? "ByDebug" : "ByTransport");
}

INSTANTIATE_TEST_SUITE_P(
    , WhenTheHostsAccessCarriesSomethingOfItsOwn,
    ::testing::Combine(::testing::Values(Topology::kFlat, Topology::kRootPorts),
                       ::testing::Bool()),
    TopologyAndHow);

}  // namespace socpuppet
