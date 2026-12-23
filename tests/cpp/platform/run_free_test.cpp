#include "socpuppet/models/run_free.h"

#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>
#include <utility>
#include <vector>

#include <gtest/gtest.h>
#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/in_process_pipe.h"
#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "tests/cpp/support/recording_target.h"
#include "tests/cpp/support/riscv_program.h"
#include "tests/cpp/support/test_components.h"
#include "tests/cpp/support/the_cpu.h"

namespace {

using socpuppet::ProcessBridgeMessage;

sc_core::sc_time Quantum() { return {100, sc_core::SC_US}; }
constexpr std::uint64_t kResetVector = 0x8000'0000;
constexpr std::uint64_t kDoorbell = kResetVector + 0x1000;

// A target that, written to, sends a request through `pipe` as though from
// a far process, then a goodbye, and notes the time of the write as the
// master that made it sees time.
class Doorbell : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<Doorbell> socket{"socket"};

  Doorbell(const sc_core::sc_module_name& name,
           socpuppet::ProcessBridgePipe& pipe, sc_core::sc_time& rung_at)
      : sc_module(name), pipe_(pipe), rung_at_(rung_at) {
    socket.register_b_transport(this, &Doorbell::b_transport);
  }

 private:
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& delay) {
    rung_at_ = sc_core::sc_time_stamp() + delay;
    pipe_.Send({
        .kind = ProcessBridgeMessage::Kind::kRequest,
        .command = ProcessBridgeMessage::Command::kWrite,
        .length = 4,
        .id = 1,
        .data = {1, 2, 3, 4},
    });
    pipe_.Send({.kind = ProcessBridgeMessage::Kind::kGoodbye, .data = {}});
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }

  socpuppet::ProcessBridgePipe& pipe_;
  sc_core::sc_time& rung_at_;
};

// A hart that only computes, and a process bridge end whose far process
// the test plays through the other end of an in-process pipe. Once well
// into its run the hart rings a doorbell, which sends the far process's
// request; the end makes it on a target that notes when.
//
//   cpu ─▶ bus ─┬─ kResetVector ─▶ ram
//               └─ kDoorbell ────▶ doorbell ══ pipe ══▶ end ─▶ answered
struct ABusyHartAndABridge {
  ABusyHartAndABridge() : platform{Components()} {
    platform.SetQuantum(Quantum());
    AddTheCpu(platform, "cpu", {{"xlen", 64}, {"reset_vector", kResetVector}});
    platform.Add("bus", "router",
                 {
                     {"outputs", 2},
                     {"out0.base", kResetVector},
                     {"out0.size", 0x1000},
                     {"out1.base", kDoorbell},
                     {"out1.size", 4},
                 });
    platform.Add("ram", "memory", {{"size", 0x1000}});
    platform.Add("doorbell", "doorbell");
    platform.Add("end", "process_bridge_end_on_a_test_pipe");
    platform.Add("answered", "recording_target");
    platform.Bind("cpu.socket", "bus.target");
    platform.Bind("bus.out0", "ram.socket");
    platform.Bind("bus.out1", "doorbell.socket");
    platform.Bind("end.initiator", "answered.socket");
    platform.Elaborate();
  }

  socpuppet::Registry Components() {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    registry.Add("doorbell", [this](const char* name, socpuppet::Parameters&) {
      auto module = std::make_unique<Doorbell>(name, *far_process, rung_at);
      std::vector<socpuppet::Port> ports{
          socpuppet::TargetPort("socket", module->socket),
      };
      return socpuppet::Instance{
          .module = std::move(module),
          .ports = std::move(ports),
      };
    });
    registry.Add("process_bridge_end_on_a_test_pipe",
                 [this](const char* name, socpuppet::Parameters&) {
                   auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
                       name, *near_end, bridges);
                   std::vector<socpuppet::Port> ports{
                       socpuppet::TargetPort("target", module->target,
                                             /*required=*/false),
                       socpuppet::InitiatorPort("initiator", module->initiator),
                   };
                   return socpuppet::Instance{
                       .module = std::move(module),
                       .ports = std::move(ports),
                   };
                 });
    AddRecordingTarget(registry, "recording_target", answered);
    return registry;
  }

  void LoadThe(const riscv::Program& program) {
    platform.DebugWrite("cpu.socket", kResetVector,
                        std::as_bytes(std::span{program}));
  }

  std::pair<std::unique_ptr<socpuppet::ProcessBridgePipe>,
            std::unique_ptr<socpuppet::ProcessBridgePipe>>
      pipe = socpuppet::InProcessPipe::Pair();
  std::unique_ptr<socpuppet::ProcessBridgePipe>& near_end = pipe.first;
  std::unique_ptr<socpuppet::ProcessBridgePipe>& far_process = pipe.second;
  socpuppet::ProcessBridges bridges;
  sc_core::sc_time rung_at;
  std::vector<RecordedAccess> answered;
  socpuppet::Platform platform;
};

// Counts down, two instructions each time round, for at least 250 us of
// the hart's time (100 ns an instruction, the faster of the two CPUs), so
// that it rings well past its first quantum and part way into another;
// then rings the doorbell and goes on computing for ever.
riscv::Program CountDownRingThenSpin() {
  constexpr std::int32_t kCountDown = 1250;
  using riscv::kT0;
  using riscv::kT1;
  using riscv::kZero;
  return {
      riscv::Auipc(kT0, 1),        // t0 = the doorbell, a page on
      riscv::Li(kT1, kCountDown),  // t1 = how many times round
      riscv::Addi(kT1, kT1, -1),   // round: t1 -= 1
      riscv::Bne(kT1, kZero, -4),  //   and again until it is 0
      riscv::Sw(kZero, kT0, 0),    // ring the doorbell
      riscv::Jal(kZero, 0),        // compute for ever
  };
}

// 🎓 A hart that only computes runs a quantum ahead of the kernel, then
// gives the kernel back, and a process running free reads its pipes only
// then. A far process's request that comes in the middle of a quantum is
// answered as the hart gives the kernel back: at the kernel's time, which
// is that quantum's start, after at most the rest of the quantum's work.
// So it is answered within a quantum of the hart's work.
TEST(WhenAFarProcessAsksWhileTheHartHereComputes,
     ItIsAnsweredAtTheStartOfTheQuantumItCameIn) {
  ABusyHartAndABridge scene;
  scene.LoadThe(CountDownRingThenSpin());

  socpuppet::RunFree(scene.platform, scene.bridges,
                     [&] { return !scene.answered.empty(); });

  ASSERT_EQ(scene.answered.size(), 1U);
  ASSERT_GT(scene.rung_at, Quantum()) << "the hart rang in its first quantum";
  EXPECT_LE(scene.answered.front().Time(), scene.rung_at);
}

// A process bridge end with nothing behind it, whose far process the test
// plays through the other end of an in-process pipe.
struct AnIdleSideAndABridge {
  AnIdleSideAndABridge() : platform{Components()} {
    platform.Add("end", "process_bridge_end_on_a_test_pipe");
    platform.Elaborate();
  }

  socpuppet::Registry Components() {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    registry.Add("process_bridge_end_on_a_test_pipe",
                 [this](const char* name, socpuppet::Parameters&) {
                   auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
                       name, *near_end, bridges);
                   std::vector<socpuppet::Port> ports{
                       socpuppet::TargetPort("target", module->target,
                                             /*required=*/false),
                       socpuppet::InitiatorPort("initiator", module->initiator,
                                                /*required=*/false),
                   };
                   return socpuppet::Instance{
                       .module = std::move(module),
                       .ports = std::move(ports),
                   };
                 });
    return registry;
  }

  std::pair<std::unique_ptr<socpuppet::ProcessBridgePipe>,
            std::unique_ptr<socpuppet::ProcessBridgePipe>>
      pipe = socpuppet::InProcessPipe::Pair();
  std::unique_ptr<socpuppet::ProcessBridgePipe>& near_end = pipe.first;
  std::unique_ptr<socpuppet::ProcessBridgePipe>& far_process = pipe.second;
  socpuppet::ProcessBridges bridges;
  socpuppet::Platform platform;
};

// A side whose work is answering its far ends, an SSD's whose host is in
// another process say, runs until every far end has said goodbye. A
// goodbye that comes alone is seen before the run waits again, or the run
// would wait for ever for what has already come.
TEST(WhenASideRunsUntilEveryFarEndHasSaidGoodbye,
     AGoodbyeComingAloneWhileItIsIdleIsAnsweredAndTheRunEnds) {
  AnIdleSideAndABridge scene;
  scene.platform.Run();  // to where nothing is due
  scene.far_process->Send(
      {.kind = ProcessBridgeMessage::Kind::kGoodbye, .data = {}});

  socpuppet::RunFree(scene.platform, scene.bridges,
                     [&] { return scene.bridges.EveryFarEndHasSaidGoodbye(); });

  const std::vector<ProcessBridgeMessage> said =
      scene.far_process->TakeWhatHasCome();
  ASSERT_EQ(said.size(), 1U);
  EXPECT_EQ(said.front().kind, ProcessBridgeMessage::Kind::kGoodbye);
}

}  // namespace
