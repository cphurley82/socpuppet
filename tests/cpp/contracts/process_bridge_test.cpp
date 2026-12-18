#include <cstddef>
#include <cstdint>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "tests/cpp/contracts/process_bridge_contract.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/process_bridge_rigs.h"
#include "tests/cpp/support/process_bridge_scene.h"
#include "tests/cpp/support/threads.h"

namespace {

INSTANTIATE_TYPED_TEST_SUITE_P(InOneKernel, ProcessBridgeContract,
                               ::testing::Types<InOneKernel>);
INSTANTIATE_TYPED_TEST_SUITE_P(OverALocalSocket, ProcessBridgeContract,
                               ::testing::Types<ProcessEach>);
INSTANTIATE_TYPED_TEST_SUITE_P(InOneKernel, ProcessBridgeRunningFreeContract,
                               ::testing::Types<InOneKernel>);
INSTANTIATE_TYPED_TEST_SUITE_P(OverALocalSocket,
                               ProcessBridgeRunningFreeContract,
                               ::testing::Types<ProcessEach>);
INSTANTIATE_TYPED_TEST_SUITE_P(InOneKernelInStep, ProcessBridgeContract,
                               ::testing::Types<InStep<InOneKernel>>);
INSTANTIATE_TYPED_TEST_SUITE_P(OverALocalSocketInStep, ProcessBridgeContract,
                               ::testing::Types<InStep<ProcessEach>>);
INSTANTIATE_TYPED_TEST_SUITE_P(InOneKernelInStep, ProcessBridgeInStepContract,
                               ::testing::Types<InStep<InOneKernel>>);
INSTANTIATE_TYPED_TEST_SUITE_P(OverALocalSocketInStep,
                               ProcessBridgeInStepContract,
                               ::testing::Types<InStep<ProcessEach>>);

INSTANTIATE_TYPED_TEST_SUITE_P(OverALocalSocket,
                               ProcessBridgeBetweenProcessesContract,
                               ::testing::Types<ProcessEach>);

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

}  // namespace
