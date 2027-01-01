#include "socpuppet/core/accelerator_frontend_logic.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <utility>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/accelerator_frontend.h"
#include "socpuppet/regs/accelerator_rings.h"
#include "socpuppet/regs/accelerator_telemetry.h"

namespace socpuppet {

namespace {

// The host's interrupt vector for its response ring: the card's one.
constexpr std::size_t kResponses = 0;

// A frontend, and both its sides: the host's registers and its CPU's.
struct Rig {
  Rig() = default;
  explicit Rig(AcceleratorFrontendLogic::Straps straps) : frontend(straps) {}

  AcceleratorFrontendLogic frontend;

  bool HostWrite(std::uint64_t offset, std::uint32_t value) {
    return frontend.WriteHostRegister(offset, LittleEndianBytes(value));
  }
  // The bytes do not start out as zeros, so that a register the frontend
  // leaves untouched is not taken for one that reads as zero.
  std::uint32_t HostRead(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{0xA5, 0xA5, 0xA5, 0xA5};
    EXPECT_TRUE(frontend.ReadHostRegister(offset, bytes));
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  // What a read at `offset` gives each side, if there is a register there.
  std::optional<std::uint32_t> HostReadIfAny(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{};
    if (!frontend.ReadHostRegister(offset, bytes)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  std::optional<std::uint32_t> CpuReadIfAny(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{};
    if (!frontend.ReadCpuRegister(offset, bytes)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  bool CpuWrite(std::uint64_t offset, std::uint32_t value) {
    return frontend.WriteCpuRegister(offset, LittleEndianBytes(value));
  }
  std::uint32_t CpuRead(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{0xA5, 0xA5, 0xA5, 0xA5};
    EXPECT_TRUE(frontend.ReadCpuRegister(offset, bytes));
    return LoadLittleEndian<std::uint32_t>(bytes);
  }

  // What a host does to set the card up: says where its rings are, and
  // how many slots each has, and enables it.
  void HostSetsUp() {
    HostWrite(ACCELERATOR_RINGS_REQUEST_BASE_LOW, 0x8000'1000);
    HostWrite(ACCELERATOR_RINGS_REQUEST_BASE_HIGH, 0x1);
    HostWrite(ACCELERATOR_RINGS_REQUEST_SLOTS, 8);
    HostWrite(ACCELERATOR_RINGS_RESPONSE_BASE_LOW, 0x8000'2000);
    HostWrite(ACCELERATOR_RINGS_RESPONSE_BASE_HIGH, 0x2);
    HostWrite(ACCELERATOR_RINGS_RESPONSE_SLOTS, 4);
    HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);
  }
  // What firmware does once it sees that: acknowledges, and is ready.
  void FirmwareGetsReady() {
    CpuWrite(ACCELERATOR_FRONTEND_STATUS, ACCELERATOR_FRONTEND_STATUS_ENABLED);
    CpuWrite(ACCELERATOR_FRONTEND_CONTROL, ACCELERATOR_FRONTEND_CONTROL_READY);
  }

  bool HostInterrupted() {
    return frontend.HostInterrupts().Interrupting(kResponses);
  }
  // What the host's interrupt lines do once a fall has had its chance to
  // be seen.
  void LineHasFallen() { frontend.HostInterrupts().Rearm(); }
  bool CpuStatusSays(std::uint32_t bit) const {
    return (CpuRead(ACCELERATOR_FRONTEND_STATUS) & bit) != 0;
  }
  // What a host does to offer the card's ROM a loader.
  void HostOffersALoader() {
    HostWrite(ACCELERATOR_RINGS_LOADER_ADDRESS_LOW, 0x8000'3000);
    HostWrite(ACCELERATOR_RINGS_LOADER_ADDRESS_HIGH, 0x3);
    HostWrite(ACCELERATOR_RINGS_LOADER_LENGTH, 0x1248);
  }
  // What a loader does to ask for a piece of the card's firmware, and what
  // a host does to say where it is.
  void LoaderAsksForAPiece() {
    CpuWrite(ACCELERATOR_FRONTEND_IMAGE_NUMBER,
             ACCELERATOR_FRONTEND_IMAGE_NUMBER_FIRMWARE);
    CpuWrite(ACCELERATOR_FRONTEND_IMAGE_OFFSET, 0x48);
    CpuWrite(ACCELERATOR_FRONTEND_IMAGE_LENGTH, 0x2000);
    CpuWrite(ACCELERATOR_FRONTEND_IMAGE_ASK,
             ACCELERATOR_FRONTEND_IMAGE_ASK_READ);
  }
  void HostSaysWhereItIs() {
    HostWrite(ACCELERATOR_RINGS_IMAGE_ADDRESS_LOW, 0x8000'4048);
    HostWrite(ACCELERATOR_RINGS_IMAGE_ADDRESS_HIGH, 0x4);
    HostWrite(ACCELERATOR_RINGS_IMAGE_ANSWER,
              ACCELERATOR_RINGS_IMAGE_ANSWER_OK);
  }
  // What a host does to have the card's boot log.
  void HostMakesRoomForTheLog() {
    HostWrite(ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_LOW, 0x8000'5000);
    HostWrite(ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_HIGH, 0x5);
    HostWrite(ACCELERATOR_RINGS_BOOT_LOG_SIZE, 0x400);
  }
  bool HostBootStatusSays(std::uint32_t bit) const {
    return (HostRead(ACCELERATOR_RINGS_BOOT_STATUS) & bit) != 0;
  }
};

// Every register reads the same on both sides of both frontends.
void ExpectTheSameRegisters(const Rig& one, const Rig& other) {
  for (std::uint64_t at = 0; at < ACCELERATOR_RINGS_SIZE; at += 4) {
    EXPECT_EQ(one.HostReadIfAny(at), other.HostReadIfAny(at))
        << "the host's register at " << at;
  }
  for (std::uint64_t at = 0; at < ACCELERATOR_FRONTEND_SIZE; at += 4) {
    EXPECT_EQ(one.CpuReadIfAny(at), other.CpuReadIfAny(at))
        << "the CPU's register at " << at;
  }
}

// A card that boots from its host, just powered on.
Rig ACardThatBootsFromItsHost() { return Rig({.boots_from_host = true}); }
// And one whose ROM waits for a loader.
Rig ACardInItsRom() {
  Rig rig = ACardThatBootsFromItsHost();
  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_FRONTEND_BOOT_STAGE_ROM);
  return rig;
}

}  // namespace

TEST(WhenTheCardWasMadeWithAForwarder, TheHostReadsWhereItsRegistersAre) {
  const AcceleratorFrontendLogic frontend({.forwarder_offset = 0x1000});
  std::array<std::uint8_t, 4> offset{};

  ASSERT_TRUE(frontend.ReadHostRegister(ACCELERATOR_RINGS_FORWARDER, offset));

  EXPECT_EQ(LoadLittleEndian<std::uint32_t>(offset), 0x1000U);
}

TEST(WhenTheCardWasMadeWithItsStraps, TheCpuReadsTheCardsSerialAndMemory) {
  const AcceleratorFrontendLogic frontend(
      {.serial_number = 3, .memory_size = 0x4000'0000});
  std::array<std::uint8_t, 4> serial{};
  std::array<std::uint8_t, 4> memory{};

  ASSERT_TRUE(
      frontend.ReadCpuRegister(ACCELERATOR_FRONTEND_SERIAL_NUMBER, serial));
  ASSERT_TRUE(
      frontend.ReadCpuRegister(ACCELERATOR_FRONTEND_MEMORY_SIZE, memory));

  EXPECT_EQ(LoadLittleEndian<std::uint32_t>(serial), 3U);
  EXPECT_EQ(LoadLittleEndian<std::uint32_t>(memory), 0x4000'0000U);
}

TEST(WhenTheCardWasMadeWithEngines, TheCpuReadsHowManyBesideWhetherItIsReady) {
  for (const std::uint32_t engines : {1U, 2U, 16U}) {
    SCOPED_TRACE(engines);
    Rig rig({.engines = engines});
    const std::uint32_t strap = engines
                                << ACCELERATOR_FRONTEND_CONTROL_ENGINES_SHIFT;

    EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL), strap);

    rig.HostSetsUp();
    rig.FirmwareGetsReady();

    EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL),
              strap | ACCELERATOR_FRONTEND_CONTROL_READY);
  }
}

TEST(WhenTheCpuWritesAnotherNumberOfEngines, TheStrapKeepsItsValue) {
  Rig rig({.engines = 2});

  rig.CpuWrite(ACCELERATOR_FRONTEND_CONTROL,
               16U << ACCELERATOR_FRONTEND_CONTROL_ENGINES_SHIFT);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL),
            2U << ACCELERATOR_FRONTEND_CONTROL_ENGINES_SHIFT);
}

TEST(WhenTheCpuWritesAStrap, TheWriteIsRefusedAndTheStrapKeepsItsValue) {
  AcceleratorFrontendLogic frontend({.serial_number = 3, .memory_size = 64});

  for (const auto& [offset, made_with] : {
           std::pair{ACCELERATOR_FRONTEND_SERIAL_NUMBER, 3U},
           std::pair{ACCELERATOR_FRONTEND_MEMORY_SIZE, 64U},
       }) {
    std::array<std::uint8_t, 4> value{};

    EXPECT_FALSE(
        frontend.WriteCpuRegister(offset, LittleEndianBytes(std::uint32_t{9})))
        << "at " << offset;

    ASSERT_TRUE(frontend.ReadCpuRegister(offset, value));
    EXPECT_EQ(LoadLittleEndian<std::uint32_t>(value), made_with)
        << "at " << offset;
  }
}

TEST(WhenTheHostHasSetUpItsRings, TheCpuReadsWhereTheyAreAndHowBig) {
  Rig rig;

  rig.HostSetsUp();

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_REQUEST_BASE_LOW), 0x8000'1000U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_REQUEST_BASE_HIGH), 0x1U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_REQUEST_SLOTS), 8U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_RESPONSE_BASE_LOW), 0x8000'2000U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_RESPONSE_BASE_HIGH), 0x2U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_RESPONSE_SLOTS), 4U);
}

TEST(WhenTheHostEnablesTheCard, TheCpuIsToldItWasEnabled) {
  Rig rig;

  rig.HostSetsUp();

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_STATUS),
            ACCELERATOR_FRONTEND_STATUS_ENABLED);
}

TEST(WhenTheCpuHasEnabledTheEnabledInterruptAndTheHostEnablesTheCard,
     TheFrontendAsksForTheCpusAttention) {
  Rig rig;
  rig.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_ENABLED);

  rig.HostSetsUp();

  EXPECT_TRUE(rig.frontend.CpuInterrupting());
}

TEST(WhenTheFirmwareSaysItIsReady, TheHostSeesReady) {
  Rig rig;
  rig.HostSetsUp();

  rig.FirmwareGetsReady();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_READY);
}

TEST(WhenTheFirmwareSaysItIsReadyBeforeTheHostHasEnabledTheCard,
     TheHostDoesNotSeeReady) {
  Rig rig;

  rig.CpuWrite(ACCELERATOR_FRONTEND_CONTROL,
               ACCELERATOR_FRONTEND_CONTROL_READY);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS), 0U);
}

TEST(WhenTheHostDisablesTheCard, TheCpuIsToldAndTheHostNoLongerSeesReady) {
  Rig rig;
  rig.HostSetsUp();
  rig.FirmwareGetsReady();

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  EXPECT_TRUE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_DISABLED));
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS), 0U);
}

TEST(WhenTheFirmwareSaysItIsReadyBeforeItAcknowledgesADisable,
     TheHostDoesNotSeeReadyWhenItEnablesTheCardAgain) {
  Rig rig;
  rig.HostSetsUp();
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  rig.CpuWrite(ACCELERATOR_FRONTEND_CONTROL,
               ACCELERATOR_FRONTEND_CONTROL_READY);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS), 0U);
}

TEST(WhenTheHostEnablesTheCardAgainBeforeTheFirmwareAcknowledgesADisable,
     ItSeesReadyOnlyOnceTheFirmwareSaysSoAfterThat) {
  Rig rig;
  rig.HostSetsUp();
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  // Said of the card as it was before the host disabled it.
  rig.CpuWrite(ACCELERATOR_FRONTEND_CONTROL,
               ACCELERATOR_FRONTEND_CONTROL_READY);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS), 0U);

  rig.CpuWrite(ACCELERATOR_FRONTEND_STATUS,
               ACCELERATOR_FRONTEND_STATUS_DISABLED);
  rig.FirmwareGetsReady();
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_READY);
}

TEST(WhenTheHostAsksForRunsToBeStopped, TheCpuReadsWhichAndTheHostToo) {
  Rig rig;
  rig.HostSetsUp();

  rig.HostWrite(ACCELERATOR_RINGS_ABORT, 41);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_ABORT), 41U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_ABORT), 41U);
}

TEST(WhenTheHostEnablesTheCardAgain, NoRunIsToBeStopped) {
  Rig rig;
  rig.HostSetsUp();
  rig.HostWrite(ACCELERATOR_RINGS_ABORT, 41);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_ABORT), 0U);
}

TEST(WhenTheHostResetsTheCard, TheCardsResetIsAskedOnce) {
  Rig rig;

  rig.HostWrite(ACCELERATOR_RINGS_RESET, ACCELERATOR_RINGS_RESET_CARD);

  EXPECT_TRUE(rig.frontend.TakeResetAsked());
  EXPECT_FALSE(rig.frontend.TakeResetAsked());
}

TEST(WhenTheHostResetsTheCard, TheFrontendIsAsAtPowerOnButForItsStraps) {
  Rig with_the_reset(
      {.serial_number = 7, .memory_size = 0x10'0000, .engines = 2});
  with_the_reset.HostSetsUp();
  with_the_reset.FirmwareGetsReady();
  with_the_reset.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
                          ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DOORBELL);
  with_the_reset.HostWrite(ACCELERATOR_RINGS_REQUEST_TAIL, 1);
  with_the_reset.HostWrite(ACCELERATOR_RINGS_ABORT, 41);
  Rig at_power_on({.serial_number = 7, .memory_size = 0x10'0000, .engines = 2});

  with_the_reset.HostWrite(ACCELERATOR_RINGS_RESET,
                           ACCELERATOR_RINGS_RESET_CARD);

  ExpectTheSameRegisters(with_the_reset, at_power_on);
}

TEST(WhenTheBoardDoesNotSayTheCardBootsFromItsHost,
     BothSidesReadThatItBootsItself) {
  Rig rig;

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_BOOT_STAGE),
            ACCELERATOR_RINGS_BOOT_STAGE_BOOTS_ITSELF);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_BOOT_STAGE),
            ACCELERATOR_FRONTEND_BOOT_STAGE_BOOTS_ITSELF);
}

TEST(WhenACardThatBootsFromItsHostIsPoweredOn, BothSidesReadThatItIsStarting) {
  const Rig rig = ACardThatBootsFromItsHost();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_BOOT_STAGE),
            ACCELERATOR_RINGS_BOOT_STAGE_STARTING);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_BOOT_STAGE),
            ACCELERATOR_FRONTEND_BOOT_STAGE_STARTING);
}

TEST(WhenTheCpuWritesItsBootStage, TheHostReadsItAndThatItWasWritten) {
  Rig rig = ACardThatBootsFromItsHost();

  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_FRONTEND_BOOT_STAGE_ROM);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_BOOT_STAGE),
            ACCELERATOR_RINGS_BOOT_STAGE_ROM);
  EXPECT_TRUE(rig.HostBootStatusSays(ACCELERATOR_RINGS_BOOT_STATUS_STAGE));
}

TEST(WhenTheCpuOfACardThatBootsItselfWritesABootStage,
     TheWriteIsDroppedAndTheHostIsNotTold) {
  Rig rig;

  EXPECT_TRUE(rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
                           ACCELERATOR_FRONTEND_BOOT_STAGE_FIRMWARE));

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_BOOT_STAGE),
            ACCELERATOR_RINGS_BOOT_STAGE_BOOTS_ITSELF);
  EXPECT_FALSE(rig.HostBootStatusSays(ACCELERATOR_RINGS_BOOT_STATUS_STAGE));
}

TEST(WhenTheHostHasEnabledTheStageInterruptAndTheCpuWritesItsBootStage,
     TheHostIsInterrupted) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE);

  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_FRONTEND_BOOT_STAGE_ROM);

  EXPECT_TRUE(rig.HostInterrupted());
}

TEST(WhenTheHostHasEnabledNoBootInterruptAndTheCpuWritesItsBootStage,
     TheHostIsNotInterrupted) {
  Rig rig = ACardThatBootsFromItsHost();

  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_FRONTEND_BOOT_STAGE_ROM);

  EXPECT_FALSE(rig.HostInterrupted());
}

TEST(WhenTheHostEnablesBootInterruptsThatThereAreNone,
     ItReadsBackOnlyTheOnesThereAre) {
  Rig rig = ACardThatBootsFromItsHost();

  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE, 0xFFFF'FFFF);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE),
            ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE |
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOADER_RESULT |
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_IMAGE_ASK |
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOG);
}

TEST(WhenTheHostAcknowledgesTheBootStage, ItsInterruptStops) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE);
  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_FRONTEND_BOOT_STAGE_ROM);

  rig.HostWrite(ACCELERATOR_RINGS_BOOT_STATUS,
                ACCELERATOR_RINGS_BOOT_STATUS_STAGE);
  rig.LineHasFallen();

  EXPECT_FALSE(rig.HostBootStatusSays(ACCELERATOR_RINGS_BOOT_STATUS_STAGE));
  EXPECT_FALSE(rig.HostInterrupted());
}

TEST(WhenTheHostAcknowledgesTheBootStageWhileAResponseWaits,
     ItsInterruptFallsAndThenRisesForTheResponse) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE);
  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_FRONTEND_BOOT_STAGE_FIRMWARE);
  rig.HostSetsUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);

  rig.HostWrite(ACCELERATOR_RINGS_BOOT_STATUS,
                ACCELERATOR_RINGS_BOOT_STATUS_STAGE);

  EXPECT_FALSE(rig.HostInterrupted());
  rig.LineHasFallen();
  EXPECT_TRUE(rig.HostInterrupted());
}

TEST(WhenTheHostOffersTheRomALoader, TheCpuIsToldAndReadsWhereItIsAndHowLong) {
  Rig rig = ACardInItsRom();

  rig.HostOffersALoader();

  EXPECT_TRUE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED));
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_LOADER_ADDRESS_LOW), 0x8000'3000U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_LOADER_ADDRESS_HIGH), 0x3U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_LOADER_LENGTH), 0x1248U);
}

TEST(WhenTheCpuHasEnabledTheLoaderOfferedInterruptAndTheHostOffersALoader,
     TheFrontendAsksForTheCpusAttention) {
  Rig rig = ACardInItsRom();
  rig.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_LOADER_OFFERED);

  rig.HostOffersALoader();

  EXPECT_TRUE(rig.frontend.CpuInterrupting());
}

TEST(WhenTheHostOffersALoaderBeforeTheRomHasSpoken,
     TheOfferIsDroppedAndTheCpuIsNotTold) {
  Rig rig = ACardThatBootsFromItsHost();

  rig.HostOffersALoader();

  EXPECT_FALSE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED));
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_LOADER_LENGTH), 0U);
}

TEST(WhenTheHostOffersALoaderToACardThatBootsItself,
     TheOfferIsDroppedAndTheCpuIsNotTold) {
  Rig rig;

  rig.HostOffersALoader();

  EXPECT_FALSE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED));
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_LOADER_LENGTH), 0U);
}

TEST(WhenTheRomSaysWhatItMadeOfTheLoader, TheHostIsInterruptedAndReadsIt) {
  Rig rig = ACardInItsRom();
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOADER_RESULT);
  rig.HostOffersALoader();

  rig.CpuWrite(ACCELERATOR_FRONTEND_LOADER_RESULT,
               ACCELERATOR_FRONTEND_LOADER_RESULT_BAD_CRC);

  EXPECT_TRUE(rig.HostInterrupted());
  EXPECT_TRUE(
      rig.HostBootStatusSays(ACCELERATOR_RINGS_BOOT_STATUS_LOADER_RESULT));
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_LOADER_RESULT),
            ACCELERATOR_RINGS_LOADER_RESULT_BAD_CRC);
}

TEST(WhenTheHostOffersAnotherLoaderAfterARefusal,
     TheRefusalOfTheFirstIsForgotten) {
  Rig rig = ACardInItsRom();
  rig.HostOffersALoader();
  rig.CpuWrite(ACCELERATOR_FRONTEND_LOADER_RESULT,
               ACCELERATOR_FRONTEND_LOADER_RESULT_BAD_CRC);

  rig.HostOffersALoader();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_LOADER_RESULT),
            ACCELERATOR_RINGS_LOADER_RESULT_NONE);
}

TEST(WhenTheLoaderAsksForAPieceOfAnImage,
     TheHostIsInterruptedAndReadsWhichPiece) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_IMAGE_ASK);

  rig.LoaderAsksForAPiece();

  EXPECT_TRUE(rig.HostInterrupted());
  EXPECT_TRUE(rig.HostBootStatusSays(ACCELERATOR_RINGS_BOOT_STATUS_IMAGE_ASK));
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_ASK),
            ACCELERATOR_RINGS_IMAGE_ASK_READ);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_NUMBER),
            ACCELERATOR_RINGS_IMAGE_NUMBER_FIRMWARE);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_OFFSET), 0x48U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_LENGTH), 0x2000U);
}

TEST(WhenTheHostAnswersTheLoader, TheCpuIsToldAndReadsTheAnswerAndTheAddress) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_IMAGE_ANSWERED);
  rig.LoaderAsksForAPiece();

  rig.HostSaysWhereItIs();

  EXPECT_TRUE(rig.frontend.CpuInterrupting());
  EXPECT_TRUE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED));
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_IMAGE_ANSWER),
            ACCELERATOR_FRONTEND_IMAGE_ANSWER_OK);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_IMAGE_ADDRESS_LOW), 0x8000'4048U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_IMAGE_ADDRESS_HIGH), 0x4U);
}

TEST(WhenTheHostHasAnsweredTheLoader, ItReadsThatNothingIsAsked) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.LoaderAsksForAPiece();

  rig.HostSaysWhereItIs();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_ASK),
            ACCELERATOR_RINGS_IMAGE_ASK_NOTHING);
}

TEST(WhenTheLoaderAsksAgain, TheAnswerToWhatItAskedBeforeIsForgotten) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.LoaderAsksForAPiece();
  rig.HostSaysWhereItIs();

  rig.LoaderAsksForAPiece();

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_IMAGE_ANSWER),
            ACCELERATOR_FRONTEND_IMAGE_ANSWER_NONE);
}

// As a loader does whose CPU a watchdog has started again.
TEST(WhenTheLoaderAsksAgainWithoutAcknowledgingTheLastAnswer,
     TheCpuIsNotToldOfAnAnswerUntilTheHostGivesOne) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.LoaderAsksForAPiece();
  rig.HostSaysWhereItIs();

  rig.LoaderAsksForAPiece();

  EXPECT_FALSE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED));
}

TEST(WhenTheHostAnswersALoaderThatHasAskedNothing,
     TheAnswerIsDroppedAndTheCpuIsNotTold) {
  Rig rig = ACardThatBootsFromItsHost();

  rig.HostSaysWhereItIs();

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_IMAGE_ANSWER),
            ACCELERATOR_FRONTEND_IMAGE_ANSWER_NONE);
  EXPECT_FALSE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED));
}

// `NONE` is what the register reads as before the host has answered, so a
// host that writes it has said nothing.
TEST(WhenTheHostWritesAnAnswerOfNoneToALoaderThatAsked,
     TheLoaderIsStillAskingAndTheCpuIsNotTold) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.LoaderAsksForAPiece();

  rig.HostWrite(ACCELERATOR_RINGS_IMAGE_ANSWER,
                ACCELERATOR_RINGS_IMAGE_ANSWER_NONE);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_ASK),
            ACCELERATOR_RINGS_IMAGE_ASK_READ);
  EXPECT_FALSE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED));
}

TEST(WhenTheLoaderSaysWhatBecameOfAnImage, TheHostReadsWhichImageAndWhat) {
  Rig rig = ACardThatBootsFromItsHost();

  rig.CpuWrite(ACCELERATOR_FRONTEND_IMAGE_NUMBER,
               ACCELERATOR_FRONTEND_IMAGE_NUMBER_FIRMWARE);
  rig.CpuWrite(ACCELERATOR_FRONTEND_IMAGE_RESULT,
               ACCELERATOR_FRONTEND_IMAGE_RESULT_BAD_CRC);
  rig.CpuWrite(ACCELERATOR_FRONTEND_IMAGE_ASK,
               ACCELERATOR_FRONTEND_IMAGE_ASK_END);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_ASK),
            ACCELERATOR_RINGS_IMAGE_ASK_END);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_NUMBER),
            ACCELERATOR_RINGS_IMAGE_NUMBER_FIRMWARE);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_IMAGE_RESULT),
            ACCELERATOR_RINGS_IMAGE_RESULT_BAD_CRC);
}

TEST(WhenTheHostHasMadeRoomForTheBootLog, TheCpuReadsWhereAndHowMuch) {
  Rig rig = ACardThatBootsFromItsHost();

  rig.HostMakesRoomForTheLog();

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_BOOT_LOG_ADDRESS_LOW),
            0x8000'5000U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_BOOT_LOG_ADDRESS_HIGH), 0x5U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_BOOT_LOG_SIZE), 0x400U);
}

TEST(WhenTheCpuHasWrittenSomeOfTheBootLog,
     TheHostIsInterruptedAndReadsHowMuch) {
  Rig rig = ACardThatBootsFromItsHost();
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOG);
  rig.HostMakesRoomForTheLog();

  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH, 42);

  EXPECT_TRUE(rig.HostInterrupted());
  EXPECT_TRUE(rig.HostBootStatusSays(ACCELERATOR_RINGS_BOOT_STATUS_LOG));
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_BOOT_LOG_LENGTH), 42U);
}

TEST(WhenTheHostResetsACardInTheMiddleOfItsBoot,
     EveryRegisterReadsAsAtPowerOn) {
  Rig rig = ACardInItsRom();
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE);
  rig.HostOffersALoader();
  rig.CpuWrite(ACCELERATOR_FRONTEND_LOADER_RESULT,
               ACCELERATOR_FRONTEND_LOADER_RESULT_ACCEPTED);
  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_FRONTEND_BOOT_STAGE_LOADER);
  rig.LoaderAsksForAPiece();
  rig.HostSaysWhereItIs();
  rig.CpuWrite(ACCELERATOR_FRONTEND_IMAGE_RESULT,
               ACCELERATOR_FRONTEND_IMAGE_RESULT_ACCEPTED);
  rig.CpuWrite(ACCELERATOR_FRONTEND_IMAGE_ASK,
               ACCELERATOR_FRONTEND_IMAGE_ASK_END);
  rig.HostMakesRoomForTheLog();
  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH, 42);

  rig.HostWrite(ACCELERATOR_RINGS_RESET, ACCELERATOR_RINGS_RESET_CARD);

  ExpectTheSameRegisters(rig, ACardThatBootsFromItsHost());
  EXPECT_FALSE(rig.HostInterrupted());
}

TEST(WhenTheHostRingsTheDoorbell, TheCpuIsToldAndReadsTheTail) {
  Rig rig;
  rig.HostSetsUp();
  rig.FirmwareGetsReady();

  rig.HostWrite(ACCELERATOR_RINGS_REQUEST_TAIL, 3);

  EXPECT_TRUE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_DOORBELL));
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_REQUEST_TAIL), 3U);
}

TEST(WhenTheFirmwareHasTakenRequests, TheHostReadsTheHeadItWrote) {
  Rig rig;
  rig.HostSetsUp();

  rig.CpuWrite(ACCELERATOR_FRONTEND_REQUEST_HEAD, 3);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_REQUEST_HEAD), 3U);
}

TEST(WhenTheFirmwareWritesTheResponseTail, TheHostReadsIt) {
  Rig rig;
  rig.HostSetsUp();

  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_RESPONSE_TAIL), 1U);
}

TEST(WhenTheFirmwareWritesAResponseIntoAnEmptyRing, TheHostIsInterrupted) {
  Rig rig;
  rig.HostSetsUp();

  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);

  EXPECT_TRUE(rig.HostInterrupted());
}

TEST(WhenTheFirmwareWritesAResponseTailWhileTheCardIsDisabled,
     TheWriteIsDroppedAndTheHostIsNotInterrupted) {
  Rig rig;
  rig.HostSetsUp();
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_RESPONSE_TAIL), 0U);
  EXPECT_FALSE(rig.HostInterrupted());
}

TEST(WhenTheFirmwareMovesARingBeforeItAcknowledgesADisable,
     TheRingsTheHostEnabledAgainAreUntouched) {
  Rig rig;
  rig.HostSetsUp();
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  rig.CpuWrite(ACCELERATOR_FRONTEND_REQUEST_HEAD, 1);
  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_REQUEST_HEAD), 0U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_RESPONSE_TAIL), 0U);
  EXPECT_FALSE(rig.HostInterrupted());
}

TEST(WhenTheFirmwareWritesAResponseIntoARingTheHostHasNotEmptied,
     TheHostIsNotInterruptedAgain) {
  Rig rig;
  rig.HostSetsUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);
  // The host takes its interrupt, and reads nothing yet.
  rig.HostWrite(ACCELERATOR_RINGS_RESPONSE_HEAD, 0);
  rig.LineHasFallen();

  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 2);

  EXPECT_FALSE(rig.HostInterrupted());
}

TEST(WhenTheHostReadsResponses, ItsInterruptStopsAndTheCpuIsTold) {
  Rig rig;
  rig.HostSetsUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);

  rig.HostWrite(ACCELERATOR_RINGS_RESPONSE_HEAD, 1);

  EXPECT_FALSE(rig.HostInterrupted());
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_RESPONSE_HEAD), 1U);
  EXPECT_TRUE(rig.CpuStatusSays(ACCELERATOR_FRONTEND_STATUS_RESPONSES_READ));
}

TEST(WhenTheRingIsEmptiedAndAResponseArrivesBeforeTheLineHasFallen,
     TheHostIsInterruptedOnlyOnceItHas) {
  Rig rig;
  rig.HostSetsUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);
  rig.HostWrite(ACCELERATOR_RINGS_RESPONSE_HEAD, 1);

  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 2);

  EXPECT_FALSE(rig.HostInterrupted());
  ASSERT_TRUE(rig.frontend.HostInterrupts().Quieted());
  rig.LineHasFallen();
  EXPECT_TRUE(rig.HostInterrupted());
}

TEST(WhenTheHostEnablesTheCardAgain, BothRingsAreEmptyFromTheirFirstSlot) {
  Rig rig;
  rig.HostSetsUp();
  rig.HostWrite(ACCELERATOR_RINGS_REQUEST_TAIL, 3);
  rig.CpuWrite(ACCELERATOR_FRONTEND_REQUEST_HEAD, 3);
  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 2);
  rig.HostWrite(ACCELERATOR_RINGS_RESPONSE_HEAD, 2);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  for (const auto index : {
           ACCELERATOR_FRONTEND_REQUEST_HEAD,
           ACCELERATOR_FRONTEND_REQUEST_TAIL,
           ACCELERATOR_FRONTEND_RESPONSE_HEAD,
           ACCELERATOR_FRONTEND_RESPONSE_TAIL,
       }) {
    EXPECT_EQ(rig.CpuRead(index), 0U) << "at " << index;
  }
}

// A card with sensors, and so with a telemetry page, which reports its errors
// as every such card does.
constexpr AcceleratorFrontendLogic::Straps kWithTelemetry = {
    .reports_errors = true,
    .has_telemetry = true,
};

// Where each side has the word at `within` of sensor `number`.
std::uint64_t HostsSensor(std::uint32_t number, std::uint64_t within) {
  return ACCELERATOR_RINGS_SIZE + ACCELERATOR_TELEMETRY_SENSOR +
         (number * ACCELERATOR_TELEMETRY_SENSOR_STRIDE) + within;
}
std::uint64_t CpusSensor(std::uint32_t number, std::uint64_t within) {
  return ACCELERATOR_FRONTEND_SIZE + ACCELERATOR_TELEMETRY_SENSOR +
         (number * ACCELERATOR_TELEMETRY_SENSOR_STRIDE) + within;
}

// The last sensor there is room for.
constexpr std::uint32_t kLastSensor = ACCELERATOR_TELEMETRY_SENSOR_COUNT - 1;

// What the card says of each sensor, which the host only reads.
constexpr std::array kTheCardsWords = {
    ACCELERATOR_TELEMETRY_SENSOR_KIND,
    ACCELERATOR_TELEMETRY_SENSOR_STATE,
    ACCELERATOR_TELEMETRY_SENSOR_READING,
    ACCELERATOR_TELEMETRY_SENSOR_WARNING,
    ACCELERATOR_TELEMETRY_SENSOR_WARNING_HIGHEST,
    ACCELERATOR_TELEMETRY_SENSOR_CRITICAL,
    ACCELERATOR_TELEMETRY_SENSOR_HYSTERESIS,
};

TEST(WhenACardHasATelemetryPage, BothSidesAreToldSo) {
  const Rig rig(kWithTelemetry);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_TELEMETRY), ACCELERATOR_RINGS_SIZE);
  EXPECT_TRUE(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL) &
              ACCELERATOR_FRONTEND_CONTROL_TELEMETRY);
}

TEST(WhenACardHasNoTelemetryPage, BothSidesAreToldSo) {
  const Rig rig({.reports_errors = true});

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_TELEMETRY), 0U);
  EXPECT_FALSE(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL) &
               ACCELERATOR_FRONTEND_CONTROL_TELEMETRY);
}

TEST(WhenACardHasNoTelemetryPage, AnAccessToWhereItWouldBeIsRefused) {
  // With every channel, the CPU's registers end where the page would start.
  Rig rig({
      .channels = AcceleratorFrontendLogic::kMostChannels,
      .reports_errors = true,
  });

  EXPECT_EQ(rig.HostReadIfAny(
                HostsSensor(0, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED)),
            std::nullopt);
  EXPECT_FALSE(rig.HostWrite(
      HostsSensor(0, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED), 1));
  EXPECT_EQ(
      rig.CpuReadIfAny(CpusSensor(0, ACCELERATOR_TELEMETRY_SENSOR_READING)),
      std::nullopt);
  EXPECT_FALSE(
      rig.CpuWrite(CpusSensor(0, ACCELERATOR_TELEMETRY_SENSOR_READING), 1));
}

TEST(WhenTheCpuWritesHowOftenItLooks, TheHostReadsIt) {
  Rig rig(kWithTelemetry);

  rig.CpuWrite(ACCELERATOR_FRONTEND_SIZE + ACCELERATOR_TELEMETRY_LOOKS, 3);
  rig.CpuWrite(ACCELERATOR_FRONTEND_SIZE + ACCELERATOR_TELEMETRY_LOOK_EVERY,
               100);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_SIZE + ACCELERATOR_TELEMETRY_LOOKS),
            3U);
  EXPECT_EQ(
      rig.HostRead(ACCELERATOR_RINGS_SIZE + ACCELERATOR_TELEMETRY_LOOK_EVERY),
      100U);
}

TEST(WhenTheCpuWritesWhatItsSensorsSay, TheHostReadsIt) {
  Rig rig(kWithTelemetry);
  // A different value for every word of every sensor.
  const auto value = [](std::uint32_t sensor, std::uint32_t word) {
    return (1000 * (1 + sensor)) + word;
  };

  for (const auto sensor : {0U, kLastSensor}) {
    for (const auto word : kTheCardsWords) {
      rig.CpuWrite(CpusSensor(sensor, word), value(sensor, word));
    }
  }

  for (const auto sensor : {0U, kLastSensor}) {
    for (const auto word : kTheCardsWords) {
      EXPECT_EQ(rig.HostRead(HostsSensor(sensor, word)), value(sensor, word))
          << "at " << word << " of sensor " << sensor;
    }
  }
}

TEST(WhenTheHostAsksForAWarningLimit, TheCpuIsInterruptedAndReadsIt) {
  Rig rig(kWithTelemetry);
  rig.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_WARNING_ASKED);

  rig.HostWrite(
      HostsSensor(kLastSensor, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED),
      80'000);

  EXPECT_TRUE(rig.frontend.CpuInterrupting());
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_STATUS),
            ACCELERATOR_FRONTEND_STATUS_WARNING_ASKED);
  EXPECT_EQ(rig.CpuRead(CpusSensor(kLastSensor,
                                   ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED)),
            80'000U);
}

TEST(WhenTheCpuAcknowledgesTheWarningLimitAskedFor, ItsInterruptStops) {
  Rig rig(kWithTelemetry);
  rig.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_WARNING_ASKED);
  rig.HostWrite(HostsSensor(0, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED),
                80'000);

  rig.CpuWrite(ACCELERATOR_FRONTEND_STATUS,
               ACCELERATOR_FRONTEND_STATUS_WARNING_ASKED);

  EXPECT_FALSE(rig.frontend.CpuInterrupting());
}

// Where the page has the count of a sensor's errors of each severity.
constexpr std::array kSensorErrors = {
    ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CORRECTED,
    ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CONTAINED,
    ACCELERATOR_TELEMETRY_SENSOR_ERRORS_FATAL,
};

// What the firmware writes to `REPORT` for an error of a sensor.
constexpr std::uint32_t SensorError(std::uint32_t severity) {
  return (ACCELERATOR_FRONTEND_REPORT_SOURCE_SENSOR
          << ACCELERATOR_FRONTEND_REPORT_SOURCE_SHIFT) |
         (severity << ACCELERATOR_FRONTEND_REPORT_SEVERITY_SHIFT);
}

TEST(WhenTheFirmwareReportsErrorsOfASensor, TheTelemetryPageCountsThem) {
  Rig rig(kWithTelemetry);

  for (const std::uint32_t severity : {
           ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED,
           ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED,
           ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED,
           ACCELERATOR_FRONTEND_REPORT_SEVERITY_CONTAINED,
           ACCELERATOR_FRONTEND_REPORT_SEVERITY_CONTAINED,
           ACCELERATOR_FRONTEND_REPORT_SEVERITY_FATAL,
       }) {
    rig.CpuWrite(ACCELERATOR_FRONTEND_REPORT, SensorError(severity));
  }

  std::array<std::uint32_t, kSensorErrors.size()> counts{};
  for (std::size_t index = 0; index < kSensorErrors.size(); ++index) {
    counts[index] = rig.HostRead(ACCELERATOR_RINGS_SIZE + kSensorErrors[index]);
  }
  EXPECT_EQ(counts, (std::array{3U, 2U, 1U}));
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_ERROR_SEQUENCE), 6U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL),
            ACCELERATOR_RINGS_FATAL_SENSOR);
}

TEST(WhenTheFirmwareReportsAnErrorOfASensorOnACardWithNoTelemetryPage,
     TheWriteIsRefused) {
  Rig rig({.reports_errors = true});

  EXPECT_FALSE(rig.CpuWrite(
      ACCELERATOR_FRONTEND_REPORT,
      SensorError(ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED)));

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_ERROR_SEQUENCE), 0U);
}

TEST(WhenOneSideWritesAWordOfTheTelemetryPageThatTheOtherDoes,
     TheWriteIsRefused) {
  Rig rig(kWithTelemetry);

  EXPECT_FALSE(
      rig.HostWrite(ACCELERATOR_RINGS_SIZE + ACCELERATOR_TELEMETRY_LOOKS, 1));
  EXPECT_FALSE(rig.HostWrite(
      ACCELERATOR_RINGS_SIZE + ACCELERATOR_TELEMETRY_LOOK_EVERY, 1));
  for (const auto word : kTheCardsWords) {
    EXPECT_FALSE(rig.HostWrite(HostsSensor(0, word), 1)) << "at " << word;
  }
  EXPECT_FALSE(rig.CpuWrite(
      CpusSensor(0, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED), 1));
}

TEST(WhenEitherSideWritesACountOfASensorsErrors, TheWriteIsRefused) {
  Rig rig(kWithTelemetry);

  for (const auto count : kSensorErrors) {
    EXPECT_FALSE(rig.HostWrite(ACCELERATOR_RINGS_SIZE + count, 1))
        << "at " << count;
    EXPECT_FALSE(rig.CpuWrite(ACCELERATOR_FRONTEND_SIZE + count, 1))
        << "at " << count;
  }
}

TEST(WhenThereIsNoWordAtAPlaceInTheTelemetryPage, AnAccessIsRefused) {
  Rig rig(kWithTelemetry);

  for (const std::uint64_t within : {
           // Between the page's own words and the first sensor's.
           std::uint64_t{ACCELERATOR_TELEMETRY_LOOK_EVERY} + 4,
           std::uint64_t{ACCELERATOR_TELEMETRY_SENSOR_ERRORS_FATAL} + 4,
           std::uint64_t{ACCELERATOR_TELEMETRY_SENSOR} - 4,
           // In the middle of a word.
           std::uint64_t{ACCELERATOR_TELEMETRY_SENSOR} + 1,
           // After the last sensor.
           std::uint64_t{ACCELERATOR_TELEMETRY_SENSOR} +
               (std::uint64_t{ACCELERATOR_TELEMETRY_SENSOR_COUNT} *
                ACCELERATOR_TELEMETRY_SENSOR_STRIDE),
           // After the page.
           std::uint64_t{ACCELERATOR_TELEMETRY_SIZE},
       }) {
    const std::uint64_t hosts = ACCELERATOR_RINGS_SIZE + within;
    const std::uint64_t cpus = ACCELERATOR_FRONTEND_SIZE + within;
    EXPECT_EQ(rig.HostReadIfAny(hosts), std::nullopt) << "at " << within;
    EXPECT_FALSE(rig.HostWrite(hosts, 1)) << "at " << within;
    EXPECT_EQ(rig.CpuReadIfAny(cpus), std::nullopt) << "at " << within;
    EXPECT_FALSE(rig.CpuWrite(cpus, 1)) << "at " << within;
  }
}

// A page with a reading in it, and a limit the host has asked for.
Rig ACardInUse() {
  Rig rig(kWithTelemetry);
  rig.HostSetsUp();
  rig.FirmwareGetsReady();
  rig.CpuWrite(CpusSensor(1, ACCELERATOR_TELEMETRY_SENSOR_READING), 91'500);
  rig.HostWrite(HostsSensor(1, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED),
                80'000);
  return rig;
}

TEST(WhenTheHostResetsACardWithTelemetry, ItsPageIsClearedAndStillThere) {
  Rig rig = ACardInUse();

  rig.HostWrite(ACCELERATOR_RINGS_RESET, ACCELERATOR_RINGS_RESET_CARD);

  EXPECT_EQ(rig.HostRead(HostsSensor(1, ACCELERATOR_TELEMETRY_SENSOR_READING)),
            0U);
  EXPECT_EQ(
      rig.HostRead(HostsSensor(1, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED)),
      0U);
}

TEST(WhenTheHostDisablesACardWithTelemetry, ItsPageStaysAsItWas) {
  Rig rig = ACardInUse();

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  EXPECT_EQ(rig.HostRead(HostsSensor(1, ACCELERATOR_TELEMETRY_SENSOR_READING)),
            91'500U);
  EXPECT_EQ(
      rig.HostRead(HostsSensor(1, ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED)),
      80'000U);
}

TEST(WhenACardWithTelemetryHasDied, ItsPageKeepsTheLastReading) {
  Rig rig = ACardInUse();
  rig.frontend.TheWatchdogBit();

  rig.CpuWrite(CpusSensor(1, ACCELERATOR_TELEMETRY_SENSOR_READING), 20'000);

  EXPECT_EQ(rig.HostRead(HostsSensor(1, ACCELERATOR_TELEMETRY_SENSOR_READING)),
            91'500U);
}

TEST(WhenTheHostWritesARegisterOnlyTheCardWrites, TheWriteIsRefused) {
  Rig rig;

  for (const auto offset : {
           ACCELERATOR_RINGS_STATUS,
           ACCELERATOR_RINGS_REQUEST_HEAD,
           ACCELERATOR_RINGS_RESPONSE_TAIL,
           ACCELERATOR_RINGS_BOOT_STAGE,
           ACCELERATOR_RINGS_LOADER_RESULT,
           ACCELERATOR_RINGS_IMAGE_ASK,
           ACCELERATOR_RINGS_IMAGE_NUMBER,
           ACCELERATOR_RINGS_IMAGE_OFFSET,
           ACCELERATOR_RINGS_IMAGE_LENGTH,
           ACCELERATOR_RINGS_IMAGE_RESULT,
           ACCELERATOR_RINGS_BOOT_LOG_LENGTH,
       }) {
    EXPECT_FALSE(rig.HostWrite(offset, 1)) << "at " << offset;
  }
}

TEST(WhenTheCpuWritesARegisterOnlyTheHostWrites, TheWriteIsRefused) {
  Rig rig;

  for (const auto offset : {
           ACCELERATOR_FRONTEND_REQUEST_BASE_LOW,
           ACCELERATOR_FRONTEND_REQUEST_TAIL,
           ACCELERATOR_FRONTEND_RESPONSE_HEAD,
           ACCELERATOR_FRONTEND_LOADER_ADDRESS_LOW,
           ACCELERATOR_FRONTEND_LOADER_LENGTH,
           ACCELERATOR_FRONTEND_IMAGE_ADDRESS_LOW,
           ACCELERATOR_FRONTEND_IMAGE_ANSWER,
           ACCELERATOR_FRONTEND_BOOT_LOG_SIZE,
       }) {
    EXPECT_FALSE(rig.CpuWrite(offset, 1)) << "at " << offset;
  }
}

}  // namespace socpuppet
