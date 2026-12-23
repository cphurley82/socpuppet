#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>
#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/in_process_pipe.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "tests/cpp/contracts/scale_up_forwarder_contract.h"

namespace scale_up_forwarding {
namespace {

std::string SocketFrom(const End& end) {
  return end.card + ".forwarder.from_port" + std::to_string(end.port);
}
std::string SocketTo(const End& end) {
  return end.card + ".forwarder.to_port" + std::to_string(end.port);
}

// Each forwarder wired straight to its neighbour's: one kernel.
struct DirectRig {
  static void Register(socpuppet::Registry&, socpuppet::ProcessBridges&) {}
  // Nothing of its own holds a message on its way.
  static bool Quiet() { return true; }

  static void Join(socpuppet::Platform& platform, const End& one,
                   const End& other) {
    platform.Bind(SocketTo(one), SocketFrom(other));
    platform.Bind(SocketTo(other), SocketFrom(one));
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(Direct, ScaleUpForwarderContract,
                               ::testing::Types<DirectRig>);

// How many messages are on the slow wires of this process's one kernel.
int on_the_slow_wires = 0;

// A wire that takes its time: what goes in comes out a while later.
class SlowWire : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<SlowWire> target{"target"};
  tlm_utils::simple_initiator_socket<SlowWire> initiator{"initiator"};

  explicit SlowWire(const sc_core::sc_module_name& name) : sc_module(name) {
    target.register_b_transport(this, &SlowWire::Carry);
  }

 private:
  void Carry(tlm::tlm_generic_payload& transaction, sc_core::sc_time& delay) {
    ++on_the_slow_wires;
    wait(3 * kAMoment);
    initiator->b_transport(transaction, delay);
    wait(3 * kAMoment);
    --on_the_slow_wires;
  }
};

// One kernel, and each link a slow wire each way: whatever a forwarder asks
// or tells a far end, other things happen before it is answered.
struct SlowRig {
  static void Register(socpuppet::Registry& registry,
                       socpuppet::ProcessBridges&) {
    registry.Add("slow_wire", [](const char* name, socpuppet::Parameters&) {
      auto module = std::make_unique<SlowWire>(name);
      std::vector<socpuppet::Port> ports{
          socpuppet::TargetPort("target", module->target),
          socpuppet::InitiatorPort("initiator", module->initiator),
      };
      return socpuppet::Instance{.module = std::move(module),
                                 .ports = std::move(ports)};
    });
  }

  static void Join(socpuppet::Platform& platform, const End& one,
                   const End& other) {
    Lay(platform, one, other);
    Lay(platform, other, one);
  }

  // ⚠️ A forwarder's own process is still waiting in a wire for the answer
  // to what it sent a while after the scripts are done: the last link's
  // training, or word of a link taken down. SystemC never unwinds a
  // process's stack, so a run that ended there would leave the transaction
  // on it never destroyed, which the sanitizers' tests report as a leak.
  static bool Quiet() { return on_the_slow_wires == 0; }

 private:
  static void Lay(socpuppet::Platform& platform, const End& from,
                  const End& to) {
    const std::string wire = "from_" + from.card + ".to_" + to.card;
    platform.Add(wire, "slow_wire");
    platform.Bind(SocketTo(from), wire + ".target");
    platform.Bind(wire + ".initiator", SocketFrom(to));
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(OverSlowWires, ScaleUpForwarderContract,
                               ::testing::Types<SlowRig>);

// Every link crosses a process bridge, both ways, its two ends joined by a
// pipe in this process: where the bridges stand when each card is a process
// of its own. A forwarded access crosses two of them. A link's bridge is
// named for the card at its `one` end, which is another for each link.
//
//   one.to_port ─▶ one's end ══ other's end ─▶ other.from_port, and back
struct BridgedRig {
  static void Register(socpuppet::Registry& registry,
                       socpuppet::ProcessBridges& bridges) {
    for (const std::string link : {"a", "b", "c"}) {
      auto [one, other] = socpuppet::InProcessPipe::Pair();
      AddEnd(registry, bridges, "bridge_" + link + "_one", std::move(one));
      AddEnd(registry, bridges, "bridge_" + link + "_other", std::move(other));
    }
  }
  // Nothing of its own holds a message on its way.
  static bool Quiet() { return true; }

  static void Join(socpuppet::Platform& platform, const End& one,
                   const End& other) {
    const std::string link = "bridge_" + one.card;
    platform.Add(link + ".one", link + "_one");
    platform.Add(link + ".other", link + "_other");
    platform.Bind(SocketTo(one), link + ".one.target");
    platform.Bind(link + ".other.initiator", SocketFrom(other));
    platform.Bind(SocketTo(other), link + ".other.target");
    platform.Bind(link + ".one.initiator", SocketFrom(one));
  }

 private:
  static void AddEnd(socpuppet::Registry& registry,
                     socpuppet::ProcessBridges& bridges,
                     const std::string& name,
                     std::unique_ptr<socpuppet::ProcessBridgePipe> pipe) {
    // The end owns its end of the pipe, which the registry holds until the
    // end is made.
    auto held = std::make_shared<std::unique_ptr<socpuppet::ProcessBridgePipe>>(
        std::move(pipe));
    registry.Add(name, [&bridges, held](const char* end,
                                        socpuppet::Parameters&) {
      auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
          end, std::move(*held), bridges, socpuppet::ScaleUpLinkExtensions());
      std::vector<socpuppet::Port> ports{
          socpuppet::TargetPort("target", module->target),
          socpuppet::InitiatorPort("initiator", module->initiator),
      };
      return socpuppet::Instance{.module = std::move(module),
                                 .ports = std::move(ports)};
    });
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(ThroughProcessBridges, ScaleUpForwarderContract,
                               ::testing::Types<BridgedRig>);

}  // namespace
}  // namespace scale_up_forwarding
