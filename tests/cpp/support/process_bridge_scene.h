#ifndef TESTS_CPP_SUPPORT_PROCESS_BRIDGE_SCENE_H_
#define TESTS_CPP_SUPPORT_PROCESS_BRIDGE_SCENE_H_

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <systemc>

#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/run_free.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/test_components.h"

// A scene for the process bridge: sides "a", "b", "c" and so on, each a bus
// with a memory and a window onto the next side, joined by process bridges.
// A side's bus driver runs the test's script for it, if it has one.
//
//   <side>.driver ─▶ <side>.bus ─┬─ kMemoryBase ─▶ <side>.memory
//                                └─ kNextSide ──▶ the end towards the next
//   the end from every neighbour ─▶ <side>.bus
//
// Two sides are joined by one bridge, each crossing to the other; three or
// more are a ring, each crossing to the next. Where each side runs, and the
// pipe between the two ends of each bridge, are the rig's: one kernel and a
// pipe in the process (tests/cpp/support/process_bridge_rigs.h), or a
// process each and a socket.

// What a side's bus driver does, or kNoScript for a side without one.
using Script = std::function<void(BusDriver&)>;
inline const Script kNoScript;

// Where a side's bus has its own memory, and its window onto the next side.
// An address in the window is the same offset on the next side's bus.
inline constexpr std::uint64_t kMemoryBase = 0;
inline constexpr std::uint64_t kMemorySize = 0x100;
inline constexpr std::uint64_t kNextSide = 0x1'0000;
inline constexpr std::uint64_t kWindowSize = 0x1'0000;
// An offset in the window that is past the far side's memory, where its bus
// has nothing.
inline constexpr std::uint64_t kNothingOnTheFarBus = kMemorySize;

// The name of the `index`th side: "a", "b", "c" ...
inline std::string SideName(std::size_t index) {
  return std::string(1, static_cast<char>('a' + index));
}

// What `side`'s memory holds at `offset` before anything writes to it: a
// pattern of its own, so that a read reaching the wrong side's memory, or
// the wrong offset, gives the wrong bytes.
inline std::uint8_t PatternAt(const std::string& side, std::uint64_t offset) {
  return static_cast<std::uint8_t>((offset * 7U) ^
                                   (0x11U * static_cast<unsigned>(side[0])));
}

template <std::size_t kLength>
std::array<std::uint8_t, kLength> MemoryAt(const std::string& side,
                                           std::uint64_t offset) {
  std::array<std::uint8_t, kLength> bytes{};
  for (std::size_t i = 0; i < kLength; ++i)
    bytes[i] = PatternAt(side, offset + i);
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
  for (std::size_t i = 0; i < sides; ++i) {
    bridges.push_back({.one = i, .other = (i + 1) % sides});
  }
  return bridges;
}

// Builds the sides of the scene that this process holds, and runs them
// free until every script here is done. `Rig` says which sides this process
// holds and makes this process's end of each bridge's pipe.
template <typename Rig>
void RunTheScene(const std::vector<Script>& scripts) {
  std::vector<std::string> sides;
  for (std::size_t i = 0; i < scripts.size(); ++i) sides.push_back(SideName(i));
  const std::vector<SceneBridge> bridges = BridgesOf(sides.size());
  Rig rig(sides, bridges);

  socpuppet::ProcessBridges process_bridges;
  std::vector<std::unique_ptr<socpuppet::ProcessBridgePipe>> pipes;
  socpuppet::Registry registry = socpuppet::BuiltinComponents();
  registry.Add("process_bridge_end", [&](const char* name,
                                         socpuppet::Parameters& parameters) {
    auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
        name, *pipes.at(parameters.Required("pipe")), process_bridges);
    std::vector<socpuppet::Port> ports{
        socpuppet::TargetPort("target", module->target, /*required=*/false),
        socpuppet::InitiatorPort("initiator", module->initiator,
                                 /*required=*/false),
    };
    return socpuppet::Instance{.module = std::move(module),
                               .ports = std::move(ports)};
  });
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
    const std::string& side = sides[i];
    if (!rig.Holds(side)) continue;
    std::vector<std::string> inputs;
    if (scripts[i]) {
      platform.Add(side + ".driver", side + "_driver");
      inputs.push_back(side + ".driver.socket");
    }
    std::string towards_the_next;
    for (const SceneBridge& bridge : bridges) {
      if (bridge.one != i && bridge.other != i) continue;
      const std::size_t far = bridge.one == i ? bridge.other : bridge.one;
      const std::string end = side + ".to_" + sides[far];
      pipes.push_back(rig.EndAt(side, sides[far]));
      platform.Add(end, "process_bridge_end", {{"pipe", pipes.size() - 1}});
      inputs.push_back(end + ".initiator");
      if (far == (i + 1) % sides.size()) towards_the_next = end;
    }
    platform.Add(side + ".bus", "router",
                 {{"inputs", inputs.size()},
                  {"outputs", 2},
                  {"out0.base", kMemoryBase},
                  {"out0.size", kMemorySize},
                  {"out1.base", kNextSide},
                  {"out1.size", kWindowSize}});
    platform.Add(side + ".memory", "memory", {{"size", kMemorySize}});
    platform.Bind(side + ".bus.out0", side + ".memory.socket");
    platform.Bind(side + ".bus.out1", towards_the_next + ".target");
    for (std::size_t input = 0; input < inputs.size(); ++input) {
      platform.Bind(inputs[input],
                    side + ".bus." +
                        (input == 0 ? "target" : "in" + std::to_string(input)));
    }
  }
  platform.Elaborate();
  for (const std::string& side : sides) {
    if (!rig.Holds(side)) continue;
    std::array<std::uint8_t, kMemorySize> pattern{};
    for (std::size_t offset = 0; offset < pattern.size(); ++offset) {
      pattern[offset] = PatternAt(side, offset);
    }
    platform.DebugWrite(side + ".bus.out0", 0,
                        std::as_bytes(std::span{pattern}));
  }

  socpuppet::RunFree(platform, process_bridges, [&] {
    return scripts_done == scripts_here &&
           (!rig.WaitsForTheFarEnds() || process_bridges.EveryFarEndHasGone());
  });
}

#endif  // TESTS_CPP_SUPPORT_PROCESS_BRIDGE_SCENE_H_
