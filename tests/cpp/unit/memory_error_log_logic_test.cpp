#include "socpuppet/core/memory_error_log_logic.h"

#include <array>
#include <cstdint>
#include <optional>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/memory_error_log.h"

namespace socpuppet {

namespace {

// A memory's error log as its CPU sees it.
struct Rig {
  MemoryErrorLogLogic log;

  std::optional<std::uint32_t> Read32(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{};
    if (!log.ReadRegister(offset, bytes)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  void Write32(std::uint64_t offset, std::uint32_t value) {
    EXPECT_TRUE(log.WriteRegister(offset, LittleEndianBytes(value)));
  }

  void ExpectTheOldestIs(std::uint32_t kind, std::uint32_t address) const {
    EXPECT_EQ(Read32(MEMORY_ERROR_LOG_KIND), kind);
    EXPECT_EQ(Read32(MEMORY_ERROR_LOG_ADDRESS), address);
  }
  void TakeTheOldest() {
    Write32(MEMORY_ERROR_LOG_TAKE, MEMORY_ERROR_LOG_TAKE_OLDEST);
  }

  void Fill() {
    for (std::uint32_t each = 0; each < MemoryErrorLogLogic::kDepth; ++each) {
      log.Found(each, /*corrected=*/true);
    }
  }
};

}  // namespace

TEST(WhenNoErrorHasBeenFound, TheLogIsEmpty) {
  const Rig rig;

  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_STATUS), 0U);
  rig.ExpectTheOldestIs(MEMORY_ERROR_LOG_KIND_NONE, 0);
}

TEST(WhenAnErrorIsFoundAndPutRight, TheLogSaysWhereAndThatItWas) {
  Rig rig;

  rig.log.Found(0x1234, /*corrected=*/true);

  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_STATUS),
            MEMORY_ERROR_LOG_STATUS_PENDING);
  rig.ExpectTheOldestIs(MEMORY_ERROR_LOG_KIND_CORRECTED, 0x1234);
}

TEST(WhenAnErrorIsFoundAndCannotBePutRight, TheLogSaysSo) {
  Rig rig;

  rig.log.Found(0x1234, /*corrected=*/false);

  rig.ExpectTheOldestIs(MEMORY_ERROR_LOG_KIND_UNCORRECTED, 0x1234);
}

TEST(WhenTheCpuTakesTheOldestErrorOfTwo, TheOtherIsTheOldest) {
  Rig rig;
  rig.log.Found(0x10, /*corrected=*/true);
  rig.log.Found(0x20, /*corrected=*/false);

  rig.TakeTheOldest();

  rig.ExpectTheOldestIs(MEMORY_ERROR_LOG_KIND_UNCORRECTED, 0x20);
}

TEST(WhenTheCpuHasTakenEveryError, TheLogIsEmptyAndMoreTakingDoesNothing) {
  Rig rig;
  rig.log.Found(0x10, /*corrected=*/true);

  rig.TakeTheOldest();
  rig.TakeTheOldest();

  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_STATUS), 0U);
}

TEST(WhenTheCpuWritesAZeroToTake, TheOldestErrorStays) {
  Rig rig;
  rig.log.Found(0x10, /*corrected=*/true);

  rig.Write32(MEMORY_ERROR_LOG_TAKE, 0);

  rig.ExpectTheOldestIs(MEMORY_ERROR_LOG_KIND_CORRECTED, 0x10);
}

TEST(WhenErrorsAreFoundWhileTheLogIsFull,
     TheyAreCountedByKindAndTheLogKeepsWhatItHad) {
  Rig rig;
  rig.Fill();
  ASSERT_EQ(rig.Read32(MEMORY_ERROR_LOG_STATUS),
            MEMORY_ERROR_LOG_STATUS_PENDING);

  rig.log.Found(0x1000, /*corrected=*/true);
  rig.log.Found(0x1000, /*corrected=*/false);
  rig.log.Found(0x1000, /*corrected=*/false);

  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_STATUS),
            MEMORY_ERROR_LOG_STATUS_PENDING | MEMORY_ERROR_LOG_STATUS_LOST);
  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_LOST_CORRECTED), 1U);
  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_LOST_UNCORRECTED), 2U);
  for (std::uint32_t each = 0; each < MemoryErrorLogLogic::kDepth; ++each) {
    rig.ExpectTheOldestIs(MEMORY_ERROR_LOG_KIND_CORRECTED, each);
    rig.TakeTheOldest();
  }
  rig.ExpectTheOldestIs(MEMORY_ERROR_LOG_KIND_NONE, 0);
}

TEST(WhenTheCpuAcknowledgesThatErrorsWereLost, TheirCountsStay) {
  Rig rig;
  rig.Fill();
  rig.log.Found(0x1000, /*corrected=*/true);

  rig.Write32(MEMORY_ERROR_LOG_STATUS, MEMORY_ERROR_LOG_STATUS_LOST);

  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_STATUS),
            MEMORY_ERROR_LOG_STATUS_PENDING);
  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_LOST_CORRECTED), 1U);
}

TEST(WhenTheCpuHasAskedToBeToldOfErrors, TheLogInterruptsWhileItHasOne) {
  Rig rig;
  rig.Write32(MEMORY_ERROR_LOG_INTERRUPT_ENABLE,
              MEMORY_ERROR_LOG_INTERRUPT_ENABLE_PENDING);
  ASSERT_FALSE(rig.log.Interrupting());

  rig.log.Found(0x10, /*corrected=*/true);
  EXPECT_TRUE(rig.log.Interrupting());

  rig.TakeTheOldest();
  EXPECT_FALSE(rig.log.Interrupting());
}

TEST(WhenTheCpuHasAskedToBeToldOnlyOfLostErrors, TheLogInterruptsForThose) {
  Rig rig;
  rig.Write32(MEMORY_ERROR_LOG_INTERRUPT_ENABLE,
              MEMORY_ERROR_LOG_INTERRUPT_ENABLE_LOST);
  rig.Fill();
  ASSERT_FALSE(rig.log.Interrupting());

  rig.log.Found(0x1000, /*corrected=*/true);

  EXPECT_TRUE(rig.log.Interrupting());
}

TEST(WhenTheCpuEnablesInterruptsThatThereAreNone,
     ItReadsBackOnlyTheOnesThereAre) {
  Rig rig;

  rig.Write32(MEMORY_ERROR_LOG_INTERRUPT_ENABLE, 0xFFFF'FFFF);

  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_INTERRUPT_ENABLE),
            MEMORY_ERROR_LOG_INTERRUPT_ENABLE_PENDING |
                MEMORY_ERROR_LOG_INTERRUPT_ENABLE_LOST);
}

TEST(WhenTheLogIsReset, ItIsAsAtPowerOn) {
  Rig rig;
  const Rig fresh;
  rig.Write32(MEMORY_ERROR_LOG_INTERRUPT_ENABLE,
              MEMORY_ERROR_LOG_INTERRUPT_ENABLE_PENDING);
  rig.Fill();
  rig.log.Found(0x1000, /*corrected=*/true);
  rig.log.Found(0x1000, /*corrected=*/false);

  rig.log.Reset();

  for (std::uint64_t offset = 0; offset < MEMORY_ERROR_LOG_SIZE; offset += 4) {
    EXPECT_EQ(rig.Read32(offset), fresh.Read32(offset)) << "at " << offset;
  }
  EXPECT_FALSE(rig.log.Interrupting());
}

TEST(WhenTheCpuWritesWhatIsOnlyReadOrIsNotThere, TheAccessIsRefused) {
  Rig rig;

  for (const std::uint64_t offset : {
           MEMORY_ERROR_LOG_KIND,
           MEMORY_ERROR_LOG_ADDRESS,
           MEMORY_ERROR_LOG_LOST_CORRECTED,
           MEMORY_ERROR_LOG_LOST_UNCORRECTED,
           MEMORY_ERROR_LOG_LOST_UNCORRECTED + 4,
       }) {
    EXPECT_FALSE(
        rig.log.WriteRegister(offset, LittleEndianBytes(std::uint32_t{1})))
        << "at " << offset;
  }
  EXPECT_EQ(rig.Read32(MEMORY_ERROR_LOG_LOST_UNCORRECTED + 4), std::nullopt);
}

TEST(WhenAnAccessIsNotOfOneWholeRegister, ItIsRefused) {
  Rig rig;
  std::array<std::uint8_t, 2> half{};

  EXPECT_FALSE(rig.log.ReadRegister(MEMORY_ERROR_LOG_STATUS, half));
  EXPECT_FALSE(rig.log.WriteRegister(MEMORY_ERROR_LOG_INTERRUPT_ENABLE, half));
}

}  // namespace socpuppet
