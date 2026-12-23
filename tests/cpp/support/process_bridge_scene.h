#ifndef TESTS_CPP_SUPPORT_PROCESS_BRIDGE_SCENE_H_
#define TESTS_CPP_SUPPORT_PROCESS_BRIDGE_SCENE_H_

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <string>
#include <utility>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/process_bridge_extensions.h"
#include "socpuppet/models/run_free.h"
#include "socpuppet/models/run_in_step.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/error_ending_the_run.h"
#include "tests/cpp/support/test_components.h"

// A scene for the process bridge: sides "a", "b", "c" and so on, each a bus
// with a memory and a window onto the next side, joined by process bridges.
// A side's bus driver runs the test's script for it, if it has one.
//
//   <side>.driver ─▶ <side>.bus ─┬─ kMemoryBase ─▶ <side>.memory
//                                ├─ kNextSide ──▶ the end towards the next
//                                ├─ kSpamEcho ──▶ <side>.spam_echo
//                                ├─ kWireSetter ─▶ <side>.wire_setter
//                                └─ kWireReader ─▶ <side>.wire_reader
//   the end from every neighbour ─▶ <side>.bus
//
// And one wire across each bridge, towards the next side:
//
//   <side>.wire_setter ─▶ the end towards the next ═▶ the next side's end
//                                         from this one ─▶ its wire_reader
//
// Two sides are joined by one bridge, each crossing to the other; three or
// more are a ring, each crossing to the next. Where each side runs, and the
// pipe between the two ends of each bridge, are the rig's: one kernel and a
// pipe in the process (tests/cpp/support/process_bridge_rigs.h), or a
// process each and a socket.

// 🎭 An extension a scene's transactions may carry, standing in for a
// link's own (a PCIe configuration access's, say): every end of the scene
// carries it across, as four bytes.
struct Spam : tlm::tlm_extension<Spam> {
  explicit Spam(std::uint32_t spam) : value(spam) {}
  tlm::tlm_extension_base* clone() const override { return new Spam(*this); }
  void copy_from(const tlm::tlm_extension_base& other) override {
    value = static_cast<const Spam&>(other).value;
  }
  std::uint32_t value;
};

inline socpuppet::ProcessBridgeExtensions SceneExtensions() {
  socpuppet::ProcessBridgeExtensions extensions;
  extensions.Carry<Spam>(
      4,
      [](const Spam& spam, std::span<std::uint8_t> bytes) {
        socpuppet::StoreLittleEndian(spam.value, bytes);
      },
      [](std::span<const std::uint8_t> bytes) {
        return Spam(socpuppet::LoadLittleEndian<std::uint32_t>(bytes));
      });
  return extensions;
}

// A target that answers a read with the value of the Spam it carries, and
// fails one that carries none.
class SpamEcho : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<SpamEcho> socket{"socket"};

  explicit SpamEcho(const sc_core::sc_module_name& name) : sc_module(name) {
    socket.register_b_transport(this, &SpamEcho::b_transport);
  }

 private:
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& /*delay*/) {
    const Spam* spam = nullptr;
    transaction.get_extension(spam);
    if (spam == nullptr) {
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    socpuppet::StoreLittleEndian(
        spam->value,
        std::span{transaction.get_data_ptr(), transaction.get_data_length()});
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }
};

// 🎭 A wire a script can raise: a write sets its line to the bit 0 of the
// first byte written.
class WireSetter : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<WireSetter> socket{"socket"};
  sc_core::sc_out<bool> line{"line"};

  explicit WireSetter(const sc_core::sc_module_name& name) : sc_module(name) {
    socket.register_b_transport(this, &WireSetter::b_transport);
  }

 private:
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& /*delay*/) {
    if (transaction.is_write()) {
      line.write((transaction.get_data_ptr()[0] & 1U) != 0);
    }
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }
};

// 🎭 And one it can look at: a read at kLevel gives its line's level, 1
// or 0, and at kRises how many times it has risen.
class WireReader : public sc_core::sc_module {
 public:
  static constexpr std::uint64_t kLevel = 0;
  static constexpr std::uint64_t kRises = 4;

  tlm_utils::simple_target_socket<WireReader> socket{"socket"};
  sc_core::sc_in<bool> line{"line"};

  explicit WireReader(const sc_core::sc_module_name& name) : sc_module(name) {
    socket.register_b_transport(this, &WireReader::b_transport);
    SC_METHOD(CountARise);
    sensitive << line.pos();
    dont_initialize();
  }

 private:
  void CountARise() { ++rises_; }

  // Not const, though it changes nothing: the socket takes a member
  // function that is not.
  // NOLINTNEXTLINE(readability-make-member-function-const)
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& /*delay*/) {
    const std::uint32_t level = line.read() ? 1U : 0U;
    const std::uint32_t value =
        transaction.get_address() == kRises ? rises_ : level;
    socpuppet::StoreLittleEndian(
        value,
        std::span{transaction.get_data_ptr(), transaction.get_data_length()});
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }

  std::uint32_t rises_ = 0;
};

// What a side's bus driver does, or kNoScript for a side without one.
using Script = std::function<void(BusDriver&)>;
inline const Script kNoScript;

// Where a side's bus has its own memory, and its window onto the next side.
// An address in the window is the same offset on the next side's bus.
inline constexpr std::uint64_t kMemoryBase = 0;
// As large as the largest transaction, so that one write can fill it.
inline constexpr std::uint64_t kMemorySize =
    socpuppet::kLargestProcessBridgeTransaction;
inline constexpr std::uint64_t kNextSide = 0x100'0000;
inline constexpr std::uint64_t kWindowSize = 0x100'0000;
// An offset in the window that is past the far side's memory, where its bus
// has nothing.
inline constexpr std::uint64_t kNothingOnTheFarBus = kMemorySize;
// Where a side's bus has its SpamEcho, its WireSetter and its WireReader.
inline constexpr std::uint64_t kSpamEcho = 0x20'0000;
inline constexpr std::uint64_t kWireSetter = 0x20'1000;
inline constexpr std::uint64_t kWireReader = 0x20'2000;

// How long a step is when a scene runs in step.
inline sc_core::sc_time SceneStep() { return {1, sc_core::SC_US}; }

// The name of the `index`th side: "a", "b", "c" ...
inline std::string SideName(std::size_t index) {
  // ⚠️ Named, and not `return std::string(1, ...)`: clang-tidy would have
  // that be `return {1, ...}`, which is a string of two characters
  // (docs/upstream.md).
  std::string name(1, static_cast<char>('a' + index));
  return name;
}

// What `side`'s memory holds at `offset` before anything writes to it: a
// pattern of its own, so that a read reaching the wrong side's memory, or
// the wrong offset, gives the wrong bytes.
inline std::uint8_t PatternAt(const std::string& side, std::uint64_t offset) {
  const std::uint64_t letter = static_cast<unsigned char>(side[0]);
  return static_cast<std::uint8_t>((offset * 7U) ^ (0x11U * letter));
}

template <std::size_t Length>
std::array<std::uint8_t, Length> MemoryAt(const std::string& side,
                                          std::uint64_t offset) {
  std::array<std::uint8_t, Length> bytes{};
  for (std::size_t i = 0; i < Length; ++i) {
    bytes[i] = PatternAt(side, offset + i);
  }
  return bytes;
}

// A process bridge of the scene: the sides at its two ends, by index.
struct SceneBridge {
  std::size_t one;
  std::size_t other;
};

// The bridges of a scene of `sides` sides: one for a pair, a ring for more.
inline std::vector<SceneBridge> BridgesOf(std::size_t sides) {
  if (sides == 2) return {{.one = 0, .other = 1}};
  std::vector<SceneBridge> bridges;
  bridges.reserve(sides);
  for (std::size_t i = 0; i < sides; ++i) {
    bridges.push_back({.one = i, .other = (i + 1) % sides});
  }
  return bridges;
}

// The components a scene is made of, beside the built-in ones. An end of a
// process bridge takes its pipe from `pipes`, by the index its `pipe`
// parameter gives; both outlive the platform.
inline socpuppet::Registry SceneComponents(
    const std::vector<std::unique_ptr<socpuppet::ProcessBridgePipe>>& pipes,
    socpuppet::ProcessBridges& process_bridges) {
  socpuppet::Registry registry = socpuppet::BuiltinComponents();
  registry.Add(
      "process_bridge_end_on_a_test_pipe",
      [&](const char* name, socpuppet::Parameters& parameters) {
        auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
            name, *pipes.at(parameters.Required("pipe")), process_bridges,
            SceneExtensions(), /*wires=*/1);
        std::vector<socpuppet::Port> ports{
            socpuppet::TargetPort("target", module->target, /*required=*/false),
            socpuppet::InitiatorPort("initiator", module->initiator,
                                     /*required=*/false),
            socpuppet::WireSinkPort("wire_in0", module->wire_in[0]),
            socpuppet::WireSourcePort("wire_out0", module->wire_out[0],
                                      /*required=*/false),
        };
        return socpuppet::Instance{
            .module = std::move(module),
            .ports = std::move(ports),
        };
      });
  registry.Add("wire_setter", [](const char* name, socpuppet::Parameters&) {
    auto module = std::make_unique<WireSetter>(name);
    std::vector<socpuppet::Port> ports{
        socpuppet::TargetPort("socket", module->socket),
        socpuppet::WireSourcePort("line", module->line),
    };
    return socpuppet::Instance{
        .module = std::move(module),
        .ports = std::move(ports),
    };
  });
  registry.Add("wire_reader", [](const char* name, socpuppet::Parameters&) {
    auto module = std::make_unique<WireReader>(name);
    std::vector<socpuppet::Port> ports{
        socpuppet::TargetPort("socket", module->socket),
        socpuppet::WireSinkPort("line", module->line),
    };
    return socpuppet::Instance{
        .module = std::move(module),
        .ports = std::move(ports),
    };
  });
  registry.Add("spam_echo", [](const char* name, socpuppet::Parameters&) {
    auto module = std::make_unique<SpamEcho>(name);
    std::vector<socpuppet::Port> ports{
        socpuppet::TargetPort("socket", module->socket),
    };
    return socpuppet::Instance{
        .module = std::move(module),
        .ports = std::move(ports),
    };
  });
  return registry;
}

// Adds the `i`th side of `sides` to `platform`: its bus and what is on it,
// its driver if it `has_a_script`, and its end of each of `bridges` that
// reaches it, whose pipe, from `rig`, goes into `pipes`.
template <typename Rig>
void AddTheSide(
    socpuppet::Platform& platform, Rig& rig,
    const std::vector<std::string>& sides,
    const std::vector<SceneBridge>& bridges, std::size_t i, bool has_a_script,
    std::vector<std::unique_ptr<socpuppet::ProcessBridgePipe>>& pipes) {
  const std::string& side = sides[i];
  std::vector<std::string> inputs;
  if (has_a_script) {
    platform.Add(side + ".driver", side + "_driver");
    inputs.push_back(side + ".driver.socket");
  }
  std::string towards_the_next;
  std::string from_the_previous;
  for (const SceneBridge& bridge : bridges) {
    if (bridge.one != i && bridge.other != i) continue;
    const std::size_t far = bridge.one == i ? bridge.other : bridge.one;
    const std::string end = side + ".to_" + sides[far];
    pipes.push_back(rig.EndAt(side, sides[far]));
    platform.Add(end, "process_bridge_end_on_a_test_pipe",
                 {{"pipe", pipes.size() - 1}});
    inputs.push_back(end + ".initiator");
    if (far == (i + 1) % sides.size()) towards_the_next = end;
    if (far == (i + sides.size() - 1) % sides.size()) {
      from_the_previous = end;
    }
  }
  platform.Add(side + ".bus", "router",
               {
                   {"inputs", inputs.size()},
                   {"outputs", 5},
                   {"out0.base", kMemoryBase},
                   {"out0.size", kMemorySize},
                   {"out1.base", kNextSide},
                   {"out1.size", kWindowSize},
                   {"out2.base", kSpamEcho},
                   {"out2.size", 4},
                   {"out3.base", kWireSetter},
                   {"out3.size", 4},
                   {"out4.base", kWireReader},
                   {"out4.size", 8},
               });
  platform.Add(side + ".memory", "memory", {{"size", kMemorySize}});
  platform.Bind(side + ".bus.out0", side + ".memory.socket");
  platform.Bind(side + ".bus.out1", towards_the_next + ".target");
  platform.Add(side + ".spam_echo", "spam_echo");
  platform.Bind(side + ".bus.out2", side + ".spam_echo.socket");
  platform.Add(side + ".wire_setter", "wire_setter");
  platform.Bind(side + ".bus.out3", side + ".wire_setter.socket");
  platform.Bind(side + ".wire_setter.line", towards_the_next + ".wire_in0");
  platform.Add(side + ".wire_reader", "wire_reader");
  platform.Bind(side + ".bus.out4", side + ".wire_reader.socket");
  platform.Bind(from_the_previous + ".wire_out0", side + ".wire_reader.line");
  for (std::size_t input = 0; input < inputs.size(); ++input) {
    platform.Bind(inputs[input],
                  side + ".bus." +
                      (input == 0 ? "target" : "in" + std::to_string(input)));
  }
}

// Fills `side`'s memory with its pattern.
inline void FillWithItsPattern(socpuppet::Platform& platform,
                               const std::string& side) {
  std::vector<std::uint8_t> pattern(kMemorySize);
  for (std::size_t offset = 0; offset < pattern.size(); ++offset) {
    pattern[offset] = PatternAt(side, offset);
  }
  platform.DebugWrite(side + ".bus.out0", 0, std::as_bytes(std::span{pattern}));
}

// Builds the sides of the scene that this process holds, and runs them
// until every script in the scene is done: free, or in step if the rig
// says so. `Rig` says which sides this process holds and makes this
// process's end of each bridge's pipe.
template <typename Rig>
void RunTheScene(const std::vector<Script>& scripts) {
  std::vector<std::string> sides;
  sides.reserve(scripts.size());
  for (std::size_t i = 0; i < scripts.size(); ++i) sides.push_back(SideName(i));
  const std::vector<SceneBridge> bridges = BridgesOf(sides.size());
  Rig rig(sides, bridges);

  socpuppet::ProcessBridges process_bridges;
  std::vector<std::unique_ptr<socpuppet::ProcessBridgePipe>> pipes;
  socpuppet::Registry registry = SceneComponents(pipes, process_bridges);
  std::size_t scripts_here = 0;
  std::size_t scripts_done = 0;
  for (std::size_t i = 0; i < sides.size(); ++i) {
    if (!rig.Holds(sides[i]) || !scripts[i]) continue;
    ++scripts_here;
    AddBusDriver(registry, sides[i] + "_driver",
                 [&scripts_done, script = scripts[i]](BusDriver& bus) {
                   script(bus);
                   ++scripts_done;
                 });
  }

  socpuppet::Platform platform{std::move(registry)};
  for (std::size_t i = 0; i < sides.size(); ++i) {
    if (!rig.Holds(sides[i])) continue;
    AddTheSide(platform, rig, sides, bridges, i, static_cast<bool>(scripts[i]),
               pipes);
  }
  platform.Elaborate();
  for (const std::string& side : sides) {
    if (rig.Holds(side)) FillWithItsPattern(platform, side);
  }

  const auto done = [&] { return scripts_done == scripts_here; };
  if constexpr (Rig::kInStep) {
    socpuppet::RunInStep(platform, process_bridges, done, SceneStep(),
                         Rig::kFarEndTimeout);
  } else {
    socpuppet::RunFree(platform, process_bridges, done);
  }
}

#endif  // TESTS_CPP_SUPPORT_PROCESS_BRIDGE_SCENE_H_
