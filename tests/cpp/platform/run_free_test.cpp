#include "socpuppet/models/run_free.h"

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <span>
#include <thread>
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
#include "socpuppet/platform/debugged_cpus.h"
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

// 🎭 A far process that answers a debugger's read from this side at once,
// and asks something of its own at the same moment, so that the two come
// together. It answers a goodbye with a goodbye. It gives no descriptor: a
// wait on it lasts as long as the wait is given.
class FarEndThatAsksAsItAnswersADebugger final
    : public socpuppet::ProcessBridgePipe {
 public:
  void Send(const ProcessBridgeMessage& message) override {
    if (message.kind == ProcessBridgeMessage::Kind::kGoodbye) {
      coming_.push_back(
          {.kind = ProcessBridgeMessage::Kind::kGoodbye, .data = {}});
    }
    if (message.kind != ProcessBridgeMessage::Kind::kRequest) return;
    coming_.push_back({
        .kind = ProcessBridgeMessage::Kind::kReply,
        .length = message.length,
        .status = static_cast<std::int8_t>(tlm::TLM_OK_RESPONSE),
        .id = message.id,
        .data = std::vector<std::uint8_t>(message.length),
    });
    coming_.push_back({
        .kind = ProcessBridgeMessage::Kind::kRequest,
        .command = ProcessBridgeMessage::Command::kRead,
        .address = 0x40,
        .length = 4,
        .id = 1,
        .data = {},
    });
  }
  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    return std::exchange(coming_, {});
  }
  std::optional<int> Descriptor() const override { return std::nullopt; }
  bool FarEndHasGone() const override { return false; }

 private:
  std::vector<ProcessBridgeMessage> coming_;
};

// A side that answers its far end on a recording target, and has nothing
// else to do for ten seconds of its own time: as a card's does whose
// processor sleeps until its timer.
//
//   sleeper ─▶ end ══ the stand-in far process
//   end.initiator ─▶ made
struct ASideIdleForLongAndABridge {
  ASideIdleForLongAndABridge() : platform{Components()} {
    platform.Add("sleeper", "sleeper");
    platform.Add("end", "process_bridge_end_on_a_test_pipe");
    platform.Add("made", "recording_target");
    platform.Bind("sleeper.socket", "end.target");
    platform.Bind("end.initiator", "made.socket");
    platform.Elaborate();
  }

  socpuppet::Registry Components() {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    AddBusDriver(registry, "sleeper", [](BusDriver&) {
      sc_core::wait(static_cast<double>(kIdleForOnTheWall.count()),
                    sc_core::SC_SEC);
    });
    AddRecordingTarget(registry, "recording_target", made);
    registry.Add("process_bridge_end_on_a_test_pipe",
                 [this](const char* name, socpuppet::Parameters&) {
                   auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
                       name, far_process, bridges);
                   std::vector<socpuppet::Port> ports{
                       socpuppet::TargetPort("target", module->target),
                       socpuppet::InitiatorPort("initiator", module->initiator),
                   };
                   return socpuppet::Instance{
                       .module = std::move(module),
                       .ports = std::move(ports),
                   };
                 });
    return registry;
  }

  // Idle time passes at the wall's pace, so the side's sleep is as long on
  // the wall: far longer than a run that ends at once.
  static constexpr std::chrono::seconds kIdleForOnTheWall{10};
  std::vector<RecordedAccess> made;
  FarEndThatAsksAsItAnswersADebugger far_process;
  socpuppet::ProcessBridges bridges;
  socpuppet::Platform platform;
};

// ⚠️ A far end's request may be taken by other than the run's own look: a
// debugger's access across a bridge takes whatever comes while it waits
// for its reply, and leaves the request for the kernel. The run then finds
// this moment still to finish, and what finishing it does may be what the
// run is until: it looks at that before it waits for the side's idle time
// to pass. Here what the run is until looks at the far side's memory
// first, as a script that watches a far chip does.
TEST(WhenADebugReadFromWhatTheRunIsUntilTookAFarEndsRequest,
     TheRunSeesItAnsweredWithoutWaitingForTheSidesIdleTimeToPass) {
  ASideIdleForLongAndABridge scene;
  scene.platform.Run(sc_core::sc_time(1, sc_core::SC_US));  // asleep by now
  bool has_looked_across = false;
  const auto the_far_ends_request_is_answered = [&] {
    if (!std::exchange(has_looked_across, true)) {
      std::array<std::byte, 4> bytes{};
      scene.platform.DebugRead("sleeper.socket", 0x40, bytes);
    }
    return !scene.made.empty();
  };

  const auto began = std::chrono::steady_clock::now();
  socpuppet::RunFree(scene.platform, scene.bridges,
                     the_far_ends_request_is_answered);
  const auto ran_for = std::chrono::steady_clock::now() - began;

  // Half: the side is a microsecond into its sleep already, so a run that
  // waited it out lasts a little under the whole.
  EXPECT_LT(ran_for, scene.kIdleForOnTheWall / 2);
}

// 🎭 A stand-in for a CPU with a GDB server, in what matters to a run that
// waits: it counts as one a debugger may stop, and its debugger speaks on a
// thread of its own. What the debugger says is a request for SystemC's
// thread, which the kernel takes when it next runs: as QBox's CPU makes one
// when QEMU stops for a debugger, or reads a device's register for it.
class CpuItsDebuggerSpeaksTo : public sc_core::sc_prim_channel {
 public:
  // From the debugger's thread: says something, once the run has had
  // `after` to start waiting.
  void HearFromItsDebugger(std::chrono::milliseconds after) {
    debugger_ = std::jthread([this, after] {
      std::this_thread::sleep_for(after);
      async_request_update();
    });
  }

  // On SystemC's thread: whether the kernel has taken what it said.
  bool WasHeard() const { return was_heard_; }

 private:
  void update() override { was_heard_ = true; }

  socpuppet::ACpuADebuggerMayStop counted_;
  bool was_heard_ = false;
  std::jthread debugger_;
};

// The side that is idle for ten seconds, with such a CPU on it.
struct ASideIdleForLongWithACpuADebuggerMayStop {
  // Before the side: a channel is made before the platform is elaborated.
  CpuItsDebuggerSpeaksTo cpu;
  ASideIdleForLongAndABridge side;
};

// How long after a run begins it is taken to be waiting. ⚠️ If the run is
// not waiting yet, the kernel hears the debugger at once, so a test can
// pass that should fail: it never fails when it should pass.
constexpr std::chrono::milliseconds kWaitingBy{100};

// 🎓 Idle time passes at the wall's pace: the run waits, outside the
// kernel, for what comes through a pipe or for the next thing due. A
// debugger comes through neither, and firmware is debugged while it sleeps:
// a run that waited the idle time out would leave Ctrl-C in GDB unanswered
// for as long.
TEST(WhenADebuggerSpeaksToACpuWhileTheRunWaitsOutIdleTime,
     TheKernelHearsItLongBeforeTheIdleTimeHasPassed) {
  ASideIdleForLongWithACpuADebuggerMayStop scene;
  scene.side.platform.Run(sc_core::sc_time(1, sc_core::SC_US));  // asleep
  scene.cpu.HearFromItsDebugger(kWaitingBy);

  const auto began = std::chrono::steady_clock::now();
  socpuppet::RunFree(scene.side.platform, scene.side.bridges,
                     [&] { return scene.cpu.WasHeard(); });
  const auto ran_for = std::chrono::steady_clock::now() - began;

  EXPECT_LT(ran_for, scene.side.kIdleForOnTheWall / 2);
}

// The side with nothing behind its bridge, with such a CPU on it.
struct AnIdleSideWithACpuADebuggerMayStop {
  CpuItsDebuggerSpeaksTo cpu;
  AnIdleSideAndABridge side;
};

// 🎓 Firmware that sleeps until its far end rings has no timer ahead, so
// the kernel has nothing scheduled and the run waits for the pipes alone.
// Here the far end is in this process, whose pipe gives nothing to wait
// on: without the CPU, such a run says nothing will come and gives up. A
// debugger may come, so it waits for one.
TEST(WhenADebuggerSpeaksToACpuWhileTheRunHasNothingScheduled,
     TheKernelHearsItThoughNothingCouldComeThroughAPipe) {
  AnIdleSideWithACpuADebuggerMayStop scene;
  scene.side.platform.Run();  // to where nothing is due
  // The far end has said goodbye already, so the run ends as it is heard.
  scene.side.far_process->Send(
      {.kind = ProcessBridgeMessage::Kind::kGoodbye, .data = {}});
  scene.cpu.HearFromItsDebugger(kWaitingBy);

  socpuppet::RunFree(scene.side.platform, scene.side.bridges,
                     [&] { return scene.cpu.WasHeard(); });

  EXPECT_TRUE(scene.cpu.WasHeard());
}

}  // namespace
