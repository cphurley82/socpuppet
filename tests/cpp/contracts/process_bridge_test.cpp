#include <chrono>
#include <cstddef>
#include <cstdint>
#include <thread>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "tests/cpp/contracts/process_bridge_contract.h"
#include "tests/cpp/support/bus_driver.h"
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

}  // namespace
