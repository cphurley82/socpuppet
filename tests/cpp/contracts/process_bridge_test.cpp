#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <string>
#include <thread>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "tests/cpp/contracts/process_bridge_contract.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/error_ending_the_run.h"
#include "tests/cpp/support/process_bridge_rigs.h"
#include "tests/cpp/support/process_bridge_scene.h"
#include "tests/cpp/support/processor_time.h"
#include "tests/cpp/support/threads.h"

namespace {

INSTANTIATE_TYPED_TEST_SUITE_P(InOneKernel, ProcessBridgeContract,
                               ::testing::Types<InOneKernel>);
INSTANTIATE_TYPED_TEST_SUITE_P(OverALocalSocket, ProcessBridgeContract,
                               ::testing::Types<ProcessEach>);

// A side with nothing to do waits, neither ending its run nor spinning,
// and answers a crossing that comes a second of the wall later. Only over
// a socket: in one kernel, a side slow to ask holds up the others with it.
// ⚠️ What is measured is the processor time the idle side's process
// takes, not how long the run takes.
TEST(OverALocalSocket,
     AnIdleSideWaitsWithoutSpinningAndAnswersACrossingASecondLater) {
  constexpr std::chrono::milliseconds kTheFarSideIsSlowToAskFor{1000};
  const std::chrono::nanoseconds before = ProcessorTimeOfThisProcess();

  RunTheScene<ProcessEach>(
      {kNoScript, [&](BusDriver& b) {
         std::this_thread::sleep_for(kTheFarSideIsSlowToAskFor);
         EXPECT_EQ(b.Read32(kNextSide + 0x20),
                   socpuppet::LoadLittleEndian<std::uint32_t>(
                       MemoryAt<4>("a", 0x20)));
       }});

  // A side that spun would take about the whole wait; one that waited,
  // almost none.
  EXPECT_LT(ProcessorTimeOfThisProcess() - before,
            kTheFarSideIsSlowToAskFor / 2);
}

// 🎓 A process of one thread: no thread of the bridge's own reads its
// pipes, so a process needs only the core its kernel runs on.
TEST(OverALocalSocket, ABridgeAddsNoThreadToTheProcessItCrossesFrom) {
  const std::size_t before = ThreadsOfThisProcess();

  RunTheScene<ProcessEach>({[&](BusDriver& a) {
                              EXPECT_EQ(
                                  a.Read32(kNextSide + 0x20),
                                  socpuppet::LoadLittleEndian<std::uint32_t>(
                                      MemoryAt<4>("b", 0x20)));
                              EXPECT_EQ(ThreadsOfThisProcess(), before);
                            },
                            kNoScript});
}

// A call waiting on the stack for a reply that is slow to come spins only
// briefly, then sleeps until something comes: a process sharing its core
// gives it back. The far side's script holds its kernel for a second of the
// wall before it can answer. ⚠️ What is measured is the processor time the
// waiting side's process takes, not how long the run takes.
TEST(OverALocalSocket, ACallWaitingForASlowFarSideSleepsRatherThanSpins) {
  constexpr std::chrono::milliseconds kTheFarSideIsSlowToAnswerFor{1000};
  const std::chrono::nanoseconds before = ProcessorTimeOfThisProcess();

  RunTheScene<ProcessEach>(
      {[&](BusDriver& a) {
         EXPECT_EQ(a.Read32(kNextSide + 0x20),
                   socpuppet::LoadLittleEndian<std::uint32_t>(
                       MemoryAt<4>("b", 0x20)));
       },
       [&](BusDriver& /*b*/) {
         std::this_thread::sleep_for(kTheFarSideIsSlowToAnswerFor);
       }});

  // A side that spun would take about the whole wait; one that slept,
  // almost none.
  EXPECT_LT(ProcessorTimeOfThisProcess() - before,
            kTheFarSideIsSlowToAnswerFor / 2);
}

// Reads across to the next side until a read fails, as one will once the
// far side has gone: until then, it may answer.
tlm::tlm_response_status CrossUntilACrossingFails(BusDriver& side) {
  std::array<std::uint8_t, 4> bytes{};
  tlm::tlm_response_status status = tlm::TLM_OK_RESPONSE;
  while (status == tlm::TLM_OK_RESPONSE) {
    status = side.Read(kNextSide + 0x20, bytes);
  }
  return status;
}

// ⚠️ A far side may end mid-run, its process gone and its socket closed:
// a crossing to it fails rather than waiting for ever, and the run ends
// with an error that names the bridge.
TEST(OverALocalSocket,
     ACrossingToAFarSideThatHasGoneFailsAndTheRunSaysWhichBridge) {
  tlm::tlm_response_status status = tlm::TLM_OK_RESPONSE;

  const std::string error = ErrorEndingTheRun([&] {
    RunTheScene<ProcessEach>(
        {[&](BusDriver& a) { status = CrossUntilACrossingFails(a); },
         [](BusDriver& /*b*/) { std::_Exit(0); }});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
  EXPECT_EQ(status, tlm::TLM_GENERIC_ERROR_RESPONSE);
}

// 🎓 A closed socket is always readable, so a side that only waited on it
// would spin for ever: one with nothing to do whose far side has gone ends
// its run with the same error.
TEST(OverALocalSocket, AnIdleSideWhoseFarSideHasGoneEndsItsRunSayingWhich) {
  const std::string error = ErrorEndingTheRun([] {
    RunTheScene<ProcessEach>(
        {kNoScript, [](BusDriver& /*b*/) { std::_Exit(0); }});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
}

// Has b say goodbye, its script done, then leave two steps of its kernel
// on: its run says goodbye between one step and the next.
void SayGoodbyeThenLeave(BusDriver& /*b*/) {
  sc_core::sc_spawn([] {
    sc_core::wait(1, sc_core::SC_NS);
    sc_core::wait(1, sc_core::SC_NS);
    std::_Exit(0);
  });
}

// A far side's goodbye promises it will ask nothing more, not that it will
// answer nothing more: one that leaves with a crossing to it still to come
// has left mid-run too.
TEST(OverALocalSocket,
     AFarSideThatLeavesAfterItsGoodbyeWithACrossingToItToComeLeftMidRun) {
  tlm::tlm_response_status status = tlm::TLM_OK_RESPONSE;

  const std::string error = ErrorEndingTheRun([&] {
    RunTheScene<ProcessEach>(
        {[&](BusDriver& a) { status = CrossUntilACrossingFails(a); },
         SayGoodbyeThenLeave});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
  EXPECT_EQ(status, tlm::TLM_GENERIC_ERROR_RESPONSE);
}

// A side whose work waits on something only a far side could bring, once
// that far side has gone, would wait for ever: its run ends saying which.
TEST(OverALocalSocket, ASideLeftWaitingOnAFarSideThatHasGoneEndsSayingWhich) {
  const std::string error = ErrorEndingTheRun([] {
    RunTheScene<ProcessEach>({[](BusDriver& /*a*/) {
                                const sc_core::sc_event never;
                                sc_core::wait(never);
                              },
                              SayGoodbyeThenLeave});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
}

// 🎓 A one-bit wire, an interrupt line say, crosses too: free-running, one
// raised or lowered in one process is so in the other before the next
// crossing from it is made there. A wire crosses once it is seen on its
// own side, a delta cycle after it is written; a delta alone could lose
// the race with the script's crossing, so the script lets a moment pass.
// ⚠️ Only between processes: in one kernel, the far side's request is
// answered by the call waiting for it, before the far end's own thread can
// set the wire (models/process_bridge_end.h).
TEST(OverALocalSocket,
     AWireRaisedOrLoweredInOneProcessIsSoInTheOtherBeforeTheNextCrossing) {
  const sc_core::sc_time a_moment{1, sc_core::SC_NS};
  RunTheScene<ProcessEach>(
      {[&](BusDriver& a) {
         a.Write32(kWireSetter, 1);
         a.WaitFor(a_moment);
         EXPECT_EQ(a.Read32(kNextSide + kWireReader + WireReader::kLevel), 1U);
         a.Write32(kWireSetter, 0);
         a.WaitFor(a_moment);
         EXPECT_EQ(a.Read32(kNextSide + kWireReader + WireReader::kLevel), 0U);
       },
       kNoScript});
}

// A far process busy for a while takes a wire's rise and fall together:
// they are still set one after the other there, so the rise is seen, as an
// edge-triggered interrupt needs. The far side's script holds its kernel
// for a while of the wall, so that both come before it looks.
TEST(OverALocalSocket, AWirePulsedWhileTheFarProcessIsBusyIsSeenToRiseThere) {
  constexpr std::chrono::milliseconds kTheFarSideIsBusyFor{200};
  const sc_core::sc_time a_moment{1, sc_core::SC_NS};
  RunTheScene<ProcessEach>(
      {[&](BusDriver& a) {
         a.Write32(kWireSetter, 1);
         a.WaitFor(a_moment);
         a.Write32(kWireSetter, 0);
         a.WaitFor(a_moment);
         EXPECT_EQ(a.Read32(kNextSide + kWireReader + WireReader::kRises), 1U);
       },
       [&](BusDriver& /*b*/) {
         std::this_thread::sleep_for(kTheFarSideIsBusyFor);
       }});
}

}  // namespace
