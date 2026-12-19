#include "socpuppet/core/scale_up_port_logic.h"

#include <array>
#include <cstdint>
#include <optional>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/scale_up_port.h"

namespace socpuppet {

namespace {

// The port as its CPU reaches it.
class Rig {
 public:
  ScaleUpPortLogic port;

  std::uint32_t Read(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> value{};
    EXPECT_TRUE(port.ReadRegister(offset, value)) << "at " << offset;
    return LoadLittleEndian<std::uint32_t>(value);
  }
  // What a read at `offset` gives, if there is a register there.
  std::optional<std::uint32_t> ReadIfAny(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> value{};
    if (!port.ReadRegister(offset, value)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(value);
  }
  bool Write(std::uint64_t offset, std::uint32_t value) {
    return port.WriteRegister(offset, LittleEndianBytes(value));
  }

  // Opens a window of `length` bytes at `base` of the card's memory.
  void OpenWindow(std::uint32_t base, std::uint32_t length) {
    Write(SCALE_UP_PORT_WINDOW_BASE, base);
    Write(SCALE_UP_PORT_WINDOW_LENGTH, length);
    Write(SCALE_UP_PORT_WINDOW_CONTROL, SCALE_UP_PORT_WINDOW_CONTROL_ENABLED);
  }
};

TEST(WhenTheFirmwareAsksToTrainTheLink, ItIsTrainingAndTrainingIsAsked) {
  Rig rig;

  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);

  EXPECT_TRUE(rig.port.TakeTrainingAsked());
  EXPECT_EQ(rig.Read(SCALE_UP_PORT_STATUS), SCALE_UP_PORT_STATUS_TRAINING);
}

TEST(WhenASwitchsPortAnswersTraining, TheLinkIsUpAndSaysWhichPortAndChanged) {
  Rig rig;
  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);

  rig.port.TrainingEnded(3);

  EXPECT_EQ(rig.Read(SCALE_UP_PORT_STATUS),
            SCALE_UP_PORT_STATUS_UP | SCALE_UP_PORT_STATUS_CHANGED);
  EXPECT_EQ(rig.Read(SCALE_UP_PORT_FAR_END), 3U);
}

TEST(WhenNothingAnswersTraining, TheLinkStaysDownAndTrainingHasEnded) {
  Rig rig;
  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);

  rig.port.TrainingEnded(std::nullopt);

  EXPECT_EQ(rig.Read(SCALE_UP_PORT_STATUS), SCALE_UP_PORT_STATUS_CHANGED);
}

TEST(WhenTheFirmwareAsksToTrainALinkThatIsUp, NothingIsAsked) {
  Rig rig;
  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  ASSERT_TRUE(rig.port.TakeTrainingAsked());
  rig.port.TrainingEnded(0);

  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);

  EXPECT_FALSE(rig.port.TakeTrainingAsked());
}

TEST(WhenTheFarEndTakesTheLinkDown,
     ItIsDownWithNoFarEndAndHasChangedAndInterrupts) {
  Rig rig;
  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  ASSERT_TRUE(rig.port.TakeTrainingAsked());
  rig.port.TrainingEnded(1);
  rig.Write(SCALE_UP_PORT_STATUS, SCALE_UP_PORT_STATUS_CHANGED);
  rig.Write(SCALE_UP_PORT_INTERRUPT_ENABLE,
            SCALE_UP_PORT_INTERRUPT_ENABLE_CHANGED);
  ASSERT_FALSE(rig.port.Interrupting());

  rig.port.FarEndTookTheLinkDown();

  EXPECT_EQ(rig.Read(SCALE_UP_PORT_STATUS), SCALE_UP_PORT_STATUS_CHANGED);
  EXPECT_EQ(rig.Read(SCALE_UP_PORT_FAR_END), 0U);
  EXPECT_TRUE(rig.port.Interrupting());
}

TEST(WhenTheFarEndIsReadyAgainAfterItTookTheLinkDown,
     TheLinkIsTrainedAgainAsTheFirmwareOnceAsked) {
  Rig rig;
  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  ASSERT_TRUE(rig.port.TakeTrainingAsked());
  rig.port.TrainingEnded(1);
  rig.port.FarEndTookTheLinkDown();

  rig.port.FarEndIsReady();

  EXPECT_TRUE(rig.port.TakeTrainingAsked());
  EXPECT_EQ(rig.Read(SCALE_UP_PORT_STATUS) & SCALE_UP_PORT_STATUS_TRAINING,
            SCALE_UP_PORT_STATUS_TRAINING);
}

TEST(WhenTheFarEndIsReadyAndTheFirmwareHasNeverAskedToTrain, NothingIsAsked) {
  Rig rig;

  rig.port.FarEndIsReady();

  EXPECT_FALSE(rig.port.TakeTrainingAsked());
}

TEST(WhenThePortIsReset, ItIsAsAtPowerOn) {
  Rig with_the_reset;
  with_the_reset.Write(SCALE_UP_PORT_SERIAL_NUMBER, 7);
  with_the_reset.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  ASSERT_TRUE(with_the_reset.port.TakeTrainingAsked());
  with_the_reset.port.TrainingEnded(1);
  with_the_reset.Write(SCALE_UP_PORT_INTERRUPT_ENABLE,
                       SCALE_UP_PORT_INTERRUPT_ENABLE_CHANGED);
  with_the_reset.Write(SCALE_UP_PORT_ACCELERATOR_ID,
                       0x2B | SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED);
  with_the_reset.OpenWindow(0x100, 0x40);
  Rig at_power_on;

  with_the_reset.port.Reset();

  for (std::uint64_t at = 0; at < SCALE_UP_PORT_SIZE; at += 4) {
    EXPECT_EQ(with_the_reset.ReadIfAny(at), at_power_on.ReadIfAny(at))
        << "the register at " << at;
  }
}

TEST(WhenThePortHasBeenReset, ItDoesNotTrainAgainWhenTheFarEndIsReady) {
  Rig rig;
  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  ASSERT_TRUE(rig.port.TakeTrainingAsked());
  rig.port.TrainingEnded(1);
  rig.port.Reset();

  rig.port.FarEndIsReady();

  EXPECT_FALSE(rig.port.TakeTrainingAsked());
}

TEST(WhenThePortIsResetWhileItsLinkIsBeingTrained, TheTrainingIsOver) {
  Rig rig;
  rig.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  ASSERT_TRUE(rig.port.TakeTrainingAsked());

  rig.port.Reset();

  EXPECT_FALSE(rig.port.Training());
}

TEST(WhenThePortIsResetWhileItsLinkIsBeingTrained,
     TheTrainingsEndLeavesItAsAtPowerOn) {
  Rig with_the_reset;
  with_the_reset.Write(SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  ASSERT_TRUE(with_the_reset.port.TakeTrainingAsked());
  with_the_reset.port.Reset();
  Rig at_power_on;

  with_the_reset.port.TrainingEnded(1);

  EXPECT_FALSE(with_the_reset.port.Up());
  for (std::uint64_t at = 0; at < SCALE_UP_PORT_SIZE; at += 4) {
    EXPECT_EQ(with_the_reset.ReadIfAny(at), at_power_on.ReadIfAny(at))
        << "the register at " << at;
  }
}

TEST(WhenTheFirmwareGivesTheCardItsId, ThePortHasIt) {
  Rig rig;
  ASSERT_EQ(rig.port.AcceleratorId(), std::nullopt);

  rig.Write(SCALE_UP_PORT_ACCELERATOR_ID,
            0x2A5U | SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED);

  EXPECT_EQ(rig.port.AcceleratorId(), 0x2A5U);
}

TEST(WhenAPeersAccessIsInsideTheWindow, ItLandsFromTheWindowsBase) {
  Rig rig;
  rig.OpenWindow(0x4000'1000, 0x100);

  EXPECT_EQ(rig.port.InWindow(0x10, 4), 0x4000'1010U);
  EXPECT_EQ(rig.port.InWindow(0xFC, 4), 0x4000'10FCU);
}

TEST(WhenAPeersAccessReachesPastTheWindow, ItLandsNowhere) {
  Rig rig;
  rig.OpenWindow(0x4000'1000, 0x100);

  EXPECT_EQ(rig.port.InWindow(0xFD, 4), std::nullopt);
  EXPECT_EQ(rig.port.InWindow(0x100, 1), std::nullopt);
  EXPECT_EQ(rig.port.InWindow(~std::uint64_t{0}, 2), std::nullopt);
}

TEST(WhenTheWindowIsClosed, APeersAccessLandsNowhere) {
  Rig rig;
  rig.OpenWindow(0x4000'1000, 0x100);

  rig.Write(SCALE_UP_PORT_WINDOW_CONTROL, 0);

  EXPECT_EQ(rig.port.InWindow(0, 4), std::nullopt);
}

}  // namespace

}  // namespace socpuppet
