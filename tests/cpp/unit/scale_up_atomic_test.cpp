#include <gtest/gtest.h>

#include "socpuppet/core/scale_up_link.h"

namespace socpuppet {

namespace {

TEST(AnAtomicAdd, AddsAndWrapsAt32Bits) {
  EXPECT_EQ(AfterAtomic(ScaleUpAtomicOperation::kAdd, 40, 2, 0), 42U);
  EXPECT_EQ(AfterAtomic(ScaleUpAtomicOperation::kAdd, 0xFFFF'FFFF, 2, 0), 1U);
}

TEST(ACompareAndSwap, SwapsOnlyWhatItWasToldToExpect) {
  EXPECT_EQ(AfterAtomic(ScaleUpAtomicOperation::kCompareAndSwap, 7, 9, 7), 9U);
  EXPECT_EQ(AfterAtomic(ScaleUpAtomicOperation::kCompareAndSwap, 8, 9, 7), 8U);
}

}  // namespace

}  // namespace socpuppet
