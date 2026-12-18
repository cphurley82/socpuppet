#include <chrono>
#include <cstdint>
#include <thread>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "tests/cpp/contracts/process_bridge_contract.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/process_bridge_rigs.h"
#include "tests/cpp/support/process_bridge_scene.h"
#include "tests/cpp/support/processor_time.h"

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

}  // namespace
