#include "socpuppet/models/scale_up_link.h"

#include <cstdint>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include "socpuppet/core/in_process_pipe.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "tests/cpp/contracts/scale_up_link_contract.h"

namespace scale_up_contract {
namespace {

// Each card's port wired straight to its switch port: one kernel, as a
// blade in one process has them.
struct DirectRig {
  static void Register(socpuppet::Registry&, socpuppet::ProcessBridges&) {}

  static void Join(socpuppet::Platform& platform, const std::string& card,
                   std::uint32_t switch_port) {
    const std::string port = std::to_string(switch_port);
    platform.Bind(card + ".port.link", "fabric.switch.from_port" + port);
    platform.Bind("fabric.switch.to_port" + port, card + ".port.from_link");
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(Direct, ScaleUpLinkContract,
                               ::testing::Types<DirectRig>);

// Card a's link crosses a process bridge, both ways, its two ends joined by
// a pipe in this process: where a bridge will stand when a card is a
// process of its own (M45). Card b's is wired straight.
//
//   a.port.link ─▶ a.near ══ a.far ─▶ fabric.switch.from_port0
//   fabric.switch.to_port0 ─▶ a.far ══ a.near ─▶ a.port.from_link
struct BridgedRig {
  static void Register(socpuppet::Registry& registry,
                       socpuppet::ProcessBridges& bridges) {
    auto [near, far] = socpuppet::InProcessPipe::Pair();
    // Each end owns its end of the pipe, which the registry holds until
    // the end is made.
    using Held = std::shared_ptr<std::unique_ptr<socpuppet::ProcessBridgePipe>>;
    for (const auto& [name, pipe] : {
             std::pair{"bridge_end_near",
                       std::make_shared<Held::element_type>(std::move(near))},
             std::pair{"bridge_end_far",
                       std::make_shared<Held::element_type>(std::move(far))},
         }) {
      registry.Add(name, [&bridges, pipe](const char* end,
                                          socpuppet::Parameters&) {
        auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
            end, std::move(*pipe), bridges, socpuppet::ScaleUpLinkExtensions());
        std::vector<socpuppet::Port> ports{
            socpuppet::TargetPort("target", module->target),
            socpuppet::InitiatorPort("initiator", module->initiator),
        };
        return socpuppet::Instance{
            .module = std::move(module),
            .ports = std::move(ports),
        };
      });
    }
  }

  static void Join(socpuppet::Platform& platform, const std::string& card,
                   std::uint32_t switch_port) {
    if (card != "a") {
      DirectRig::Join(platform, card, switch_port);
      return;
    }
    platform.Add("a.near", "bridge_end_near");
    platform.Add("a.far", "bridge_end_far");
    platform.Bind("a.port.link", "a.near.target");
    platform.Bind("a.far.initiator", "fabric.switch.from_port0");
    platform.Bind("fabric.switch.to_port0", "a.far.target");
    platform.Bind("a.near.initiator", "a.port.from_link");
  }
};

INSTANTIATE_TYPED_TEST_SUITE_P(ThroughAProcessBridge, ScaleUpLinkContract,
                               ::testing::Types<BridgedRig>);

}  // namespace
}  // namespace scale_up_contract
