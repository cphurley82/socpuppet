#include "socpuppet/core/dsp_engine_mailbox.h"

#include <array>
#include <cstdint>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/dsp_engine_mailbox.h"
#include "socpuppet/regs/tensor_engine.h"

namespace socpuppet {

namespace {

class RecordedCore : public DspEngineCore {
 public:
  void Ring() override { ++rings; }
  void Reset() override { ++resets; }
  void LetGo() override { ++times_let_go; }
  int rings = 0;
  int resets = 0;
  int times_let_go = 0;
};

class SetClock : public MillisecondClock {
 public:
  std::uint64_t Milliseconds() const override { return milliseconds; }
  std::uint64_t milliseconds = 0;
};

// The mailbox, with the card's CPU on one side and the engine's firmware on
// the other. What the CPU is promised of its registers whichever engine is
// behind them is the engine's contract
// (tests/python/test_tensor_engine_contract.py), and here is what is
// between the two sides.
class ADspEnginesMailbox : public ::testing::Test {
 protected:
  static constexpr DspEngineMemory kMemory{
      .address = 0x4000'0000,
      .length = 0x10'0000,
  };
  static constexpr std::uint32_t kSpam = 0x5A5A'1975;
  static constexpr std::uint32_t kEggs = 0x0BAD'C0DE;

  bool CpuWrites(std::uint64_t offset, std::uint32_t value) {
    return mailbox_.WriteRegister(offset, LittleEndianBytes(value));
  }
  std::uint32_t CpuReads(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{0xA5, 0xA5, 0xA5, 0xA5};
    EXPECT_TRUE(mailbox_.ReadRegister(offset, bytes));
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  bool FirmwareWrites(std::uint64_t offset, std::uint32_t value) {
    return mailbox_.WriteFirmwareRegister(offset, LittleEndianBytes(value));
  }
  std::uint32_t FirmwareReads(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{0xA5, 0xA5, 0xA5, 0xA5};
    EXPECT_TRUE(mailbox_.ReadFirmwareRegister(offset, bytes));
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  bool TheCpuGivesAList() {
    return CpuWrites(TENSOR_ENGINE_LIST_ADDRESS, kSpam) &&
           CpuWrites(TENSOR_ENGINE_LIST_LENGTH, kEggs) &&
           CpuWrites(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN);
  }

  // For after a reset: every register that either side reads.
  void ExpectBothSidesAreAsAtPowerOn() const {
    for (const std::uint32_t offset : {
             TENSOR_ENGINE_STATUS,
             TENSOR_ENGINE_INTERRUPT_ENABLE,
             TENSOR_ENGINE_LIST_ADDRESS,
             TENSOR_ENGINE_LIST_LENGTH,
             TENSOR_ENGINE_FAILED_AT,
             TENSOR_ENGINE_FAULT,
             TENSOR_ENGINE_PROGRESS,
             TENSOR_ENGINE_RESET,
         }) {
      EXPECT_EQ(CpuReads(offset), 0) << "the CPU's register at " << offset;
    }
    for (const std::uint32_t offset : {
             DSP_ENGINE_MAILBOX_ASKED,
             DSP_ENGINE_MAILBOX_LIST_ADDRESS,
             DSP_ENGINE_MAILBOX_LIST_LENGTH,
             DSP_ENGINE_MAILBOX_STEP,
         }) {
      EXPECT_EQ(FirmwareReads(offset), 0)
          << "the firmware's register at " << offset;
    }
  }

  RecordedCore core_;
  SetClock clock_;
  DspEngineMailbox mailbox_{kMemory, core_, clock_};
};

TEST_F(ADspEnginesMailbox, TellsTheFirmwareWhichMemoryItIsGiven) {
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_MEMORY_ADDRESS), kMemory.address);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_MEMORY_LENGTH), kMemory.length);
}

TEST_F(ADspEnginesMailbox, AtPowerOnAsksNothingOfTheFirmware) {
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_ASKED), 0);
  EXPECT_EQ(core_.rings, 0);
}

TEST_F(ADspEnginesMailbox, ARunRingsTheDoorbellAndSaysWhichList) {
  ASSERT_TRUE(TheCpuGivesAList());

  EXPECT_EQ(core_.rings, 1);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_ASKED),
            DSP_ENGINE_MAILBOX_ASKED_LIST);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_LIST_ADDRESS), kSpam);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_LIST_LENGTH), kEggs);
}

// The CPU may write the next list's place while this one is carried out.
TEST_F(ADspEnginesMailbox, WhatTheCpuWritesMeanwhileIsNotThisListsPlace) {
  ASSERT_TRUE(TheCpuGivesAList());

  CpuWrites(TENSOR_ENGINE_LIST_ADDRESS, 0);
  CpuWrites(TENSOR_ENGINE_LIST_LENGTH, 0);

  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_LIST_ADDRESS), kSpam);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_LIST_LENGTH), kEggs);
}

TEST_F(ADspEnginesMailbox, ARunWhileThereIsAListIsRefusedAndRingsNothing) {
  ASSERT_TRUE(TheCpuGivesAList());

  EXPECT_FALSE(CpuWrites(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN));

  EXPECT_EQ(core_.rings, 1);
}

TEST_F(ADspEnginesMailbox, AListTheFirmwareSaysHasEndedIsDone) {
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);

  EXPECT_TRUE(
      FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_NONE));

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_FAILED_AT), 0);
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_NONE);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_ASKED), 0);
}

TEST_F(ADspEnginesMailbox, AListThatEndedInAFaultFailedAtTheStepItWasAt) {
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);

  EXPECT_TRUE(FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED,
                             TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW));

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_FAILED_AT), 7);
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW);
}

TEST_F(ADspEnginesMailbox, FirmwareThatSaysItCrashedIsGivenNoListUntilAReset) {
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_TRAPPED);
  CpuWrites(TENSOR_ENGINE_STATUS, TENSOR_ENGINE_STATUS_ERROR);

  EXPECT_FALSE(CpuWrites(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN));
  EXPECT_EQ(core_.rings, 1);

  mailbox_.Reset();
  EXPECT_TRUE(TheCpuGivesAList());
}

TEST_F(ADspEnginesMailbox, TheNextListStartsAtStep0WithNoFault) {
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);
  FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_STEP);

  ASSERT_TRUE(TheCpuGivesAList());

  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_STEP), 0);
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_FAILED_AT), 0);
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_NONE);
}

TEST_F(ADspEnginesMailbox, TheProgressOfAListBeginsAtZero) {
  clock_.milliseconds = 3;

  ASSERT_TRUE(TheCpuGivesAList());

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_PROGRESS), 0);
}

TEST_F(ADspEnginesMailbox, TheProgressSaysTheStepAndWhenTheFirmwareWasAlive) {
  clock_.milliseconds = 3;
  ASSERT_TRUE(TheCpuGivesAList());

  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);
  clock_.milliseconds = 8;
  FirmwareWrites(DSP_ENGINE_MAILBOX_ALIVE, 0);

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_PROGRESS),
            (5U << TENSOR_ENGINE_PROGRESS_BEAT_SHIFT) | 7U);
}

// Time alone is no sign of life.
TEST_F(ADspEnginesMailbox, TheProgressOfFirmwareThatSaysNothingStandsStill) {
  ASSERT_TRUE(TheCpuGivesAList());

  clock_.milliseconds = 100;

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_PROGRESS), 0);
}

TEST_F(ADspEnginesMailbox, AStepOrABeatTooBigForTheProgressGoesRoundIn) {
  ASSERT_TRUE(TheCpuGivesAList());

  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP,
                 TENSOR_ENGINE_PROGRESS_STEP_MASK + 1 + 3);
  clock_.milliseconds =
      (TENSOR_ENGINE_PROGRESS_BEAT_MASK >> TENSOR_ENGINE_PROGRESS_BEAT_SHIFT) +
      1 + 5;
  FirmwareWrites(DSP_ENGINE_MAILBOX_ALIVE, 0);

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_PROGRESS),
            (5U << TENSOR_ENGINE_PROGRESS_BEAT_SHIFT) | 3U);
}

TEST_F(ADspEnginesMailbox, WithNoListThereIsNoProgress) {
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);
  clock_.milliseconds = 5;
  FirmwareWrites(DSP_ENGINE_MAILBOX_ALIVE, 0);
  FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_NONE);

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_PROGRESS), 0);

  ASSERT_TRUE(TheCpuGivesAList());
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_PROGRESS), 0) << "of the next list";
}

// Firmware that starts again after a crash may have no list to end.
TEST_F(ADspEnginesMailbox, WithNoListNothingCanEnd) {
  EXPECT_FALSE(
      FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_STEP));

  EXPECT_EQ(CpuReads(TENSOR_ENGINE_STATUS), 0);
}

TEST_F(ADspEnginesMailbox, AnAbortIsAskedOfTheFirmwareUntilTheListEnds) {
  ASSERT_TRUE(TheCpuGivesAList());

  CpuWrites(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_ABORT);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_ASKED),
            DSP_ENGINE_MAILBOX_ASKED_LIST | DSP_ENGINE_MAILBOX_ASKED_ABORT);

  FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_ABORTED);
  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_ASKED), 0);
}

TEST_F(ADspEnginesMailbox, AnAbortWithNoListIsNotKeptForTheNext) {
  CpuWrites(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_ABORT);

  ASSERT_TRUE(TheCpuGivesAList());

  EXPECT_EQ(FirmwareReads(DSP_ENGINE_MAILBOX_ASKED),
            DSP_ENGINE_MAILBOX_ASKED_LIST);
}

TEST_F(ADspEnginesMailbox, AResetForgetsHowTheLastListEnded) {
  CpuWrites(TENSOR_ENGINE_INTERRUPT_ENABLE,
            TENSOR_ENGINE_INTERRUPT_ENABLE_ERROR);
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);
  FirmwareWrites(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_STEP);

  mailbox_.Reset();

  ExpectBothSidesAreAsAtPowerOn();
}

TEST_F(ADspEnginesMailbox, AResetForgetsAListThatIsBeingCarriedOut) {
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);
  CpuWrites(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_ABORT);

  mailbox_.Reset();

  ExpectBothSidesAreAsAtPowerOn();
}

TEST_F(ADspEnginesMailbox, TheCpuHoldsTheCoreInResetAndLetsItGo) {
  EXPECT_TRUE(CpuWrites(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD));
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_RESET), TENSOR_ENGINE_RESET_HELD);
  EXPECT_EQ(core_.resets, 1);
  EXPECT_EQ(core_.times_let_go, 0);

  EXPECT_TRUE(CpuWrites(TENSOR_ENGINE_RESET, 0));
  EXPECT_EQ(CpuReads(TENSOR_ENGINE_RESET), 0);
  EXPECT_EQ(core_.resets, 1);
  EXPECT_EQ(core_.times_let_go, 1);
}

TEST_F(ADspEnginesMailbox, AResetOfTheEnginesOwnForgetsTheList) {
  ASSERT_TRUE(TheCpuGivesAList());
  FirmwareWrites(DSP_ENGINE_MAILBOX_STEP, 7);

  CpuWrites(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);
  CpuWrites(TENSOR_ENGINE_RESET, 0);

  ExpectBothSidesAreAsAtPowerOn();
}

TEST_F(ADspEnginesMailbox, ARunIsRefusedAndRingsNothingWhileTheCoreIsHeld) {
  CpuWrites(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);

  EXPECT_FALSE(CpuWrites(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN));

  EXPECT_EQ(core_.rings, 0);
}

TEST_F(ADspEnginesMailbox, TheCardsResetEndsTheEnginesOwn) {
  CpuWrites(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);

  mailbox_.Reset();

  ExpectBothSidesAreAsAtPowerOn();
}

TEST_F(ADspEnginesMailbox, TheFirmwareCannotWriteWhatItOnlyReads) {
  EXPECT_FALSE(FirmwareWrites(DSP_ENGINE_MAILBOX_ASKED, 0));
  EXPECT_FALSE(FirmwareWrites(DSP_ENGINE_MAILBOX_LIST_ADDRESS, 0));
}

TEST_F(ADspEnginesMailbox, AnAccessOfTheFirmwaresPastItsEndIsRefused) {
  std::array<std::uint8_t, 4> word{};
  EXPECT_FALSE(FirmwareWrites(DSP_ENGINE_MAILBOX_SIZE, 0));
  EXPECT_FALSE(mailbox_.ReadFirmwareRegister(DSP_ENGINE_MAILBOX_SIZE, word));
}

TEST_F(ADspEnginesMailbox, AnAccessOfTheFirmwaresThatIsNotAWordIsRefused) {
  std::array<std::uint8_t, 2> half{};
  EXPECT_FALSE(mailbox_.ReadFirmwareRegister(DSP_ENGINE_MAILBOX_STEP, half));
  EXPECT_FALSE(mailbox_.WriteFirmwareRegister(DSP_ENGINE_MAILBOX_STEP, half));
}

}  // namespace

}  // namespace socpuppet
