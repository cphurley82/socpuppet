#include <gtest/gtest.h>

#include "tests/cpp/contracts/process_bridge_contract.h"
#include "tests/cpp/support/process_bridge_rigs.h"

namespace {

INSTANTIATE_TYPED_TEST_SUITE_P(InOneKernel, ProcessBridgeContract,
                               ::testing::Types<InOneKernel>);
INSTANTIATE_TYPED_TEST_SUITE_P(OverALocalSocket, ProcessBridgeContract,
                               ::testing::Types<ProcessEach>);

}  // namespace
