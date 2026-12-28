// The errors of the accelerator card, as its frontend keeps them: counted,
// told to the host, and the end of a card that cannot go on.

#include <array>
#include <cstdint>
#include <optional>
#include <tuple>
#include <utility>

#include <gtest/gtest.h>

#include "socpuppet/core/accelerator_frontend_logic.h"
#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/accelerator_frontend.h"
#include "socpuppet/regs/accelerator_rings.h"

namespace socpuppet {

namespace {

// What REPORT takes, for an error of each source or severity a test has.
constexpr std::uint32_t Error(std::uint32_t source, std::uint32_t severity) {
  return source << ACCELERATOR_FRONTEND_REPORT_SOURCE_SHIFT |
         severity << ACCELERATOR_FRONTEND_REPORT_SEVERITY_SHIFT;
}
constexpr std::uint32_t kMemory = ACCELERATOR_FRONTEND_REPORT_SOURCE_MEMORY;
constexpr std::uint32_t kLink = ACCELERATOR_FRONTEND_REPORT_SOURCE_LINK;
constexpr std::uint32_t kEngine = ACCELERATOR_FRONTEND_REPORT_SOURCE_ENGINE;
constexpr std::uint32_t kFirmware = ACCELERATOR_FRONTEND_REPORT_SOURCE_FIRMWARE;
constexpr std::uint32_t kCorrected =
    ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED;
constexpr std::uint32_t kContained =
    ACCELERATOR_FRONTEND_REPORT_SEVERITY_CONTAINED;
constexpr std::uint32_t kFatal = ACCELERATOR_FRONTEND_REPORT_SEVERITY_FATAL;

// Where the count of a source's errors of one severity is, on either side:
// `within` is one of the names that start ACCELERATOR_RINGS_ERRORS_.
constexpr std::uint64_t CountOf(std::uint32_t source, std::uint32_t within) {
  return ACCELERATOR_RINGS_ERRORS +
         (std::uint64_t{source - 1} * ACCELERATOR_RINGS_ERRORS_STRIDE) + within;
}

// The frontend of a card that reports its errors, and both its sides: the
// host's registers and its CPU's.
struct Rig {
  explicit Rig(
      AcceleratorFrontendLogic::Straps straps = {.reports_errors = true})
      : frontend(straps) {}

  AcceleratorFrontendLogic frontend;

  std::optional<std::uint32_t> HostRead(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{};
    if (!frontend.ReadHostRegister(offset, bytes)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  std::optional<std::uint32_t> CpuRead(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{};
    if (!frontend.ReadCpuRegister(offset, bytes)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(bytes);
  }

  // Writes, which are taken whether or not they do anything.
  void HostWrite(std::uint64_t offset, std::uint32_t value) {
    EXPECT_TRUE(frontend.WriteHostRegister(offset, LittleEndianBytes(value)));
  }
  void CpuWrite(std::uint64_t offset, std::uint32_t value) {
    EXPECT_TRUE(frontend.WriteCpuRegister(offset, LittleEndianBytes(value)));
  }

  // What a host does to enable the card, and its firmware to be ready.
  void BringTheCardUp() {
    HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);
    CpuWrite(ACCELERATOR_FRONTEND_STATUS, ACCELERATOR_FRONTEND_STATUS_ENABLED);
    CpuWrite(ACCELERATOR_FRONTEND_CONTROL, ACCELERATOR_FRONTEND_CONTROL_READY);
  }

  // The same for its first data channel, on a card that has one.
  void BringAChannelUp() {
    HostWrite(ACCELERATOR_RINGS_CHANNEL + ACCELERATOR_RINGS_CHANNEL_CONTROL,
              ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE);
    CpuWrite(
        ACCELERATOR_FRONTEND_CHANNEL + ACCELERATOR_FRONTEND_CHANNEL_CONTROL,
        ACCELERATOR_FRONTEND_CHANNEL_CONTROL_READY);
  }

  void FirmwareReports(std::uint32_t source, std::uint32_t severity) {
    CpuWrite(ACCELERATOR_FRONTEND_REPORT, Error(source, severity));
  }
};

}  // namespace

TEST(WhenTheCardWasMadeToReportItsErrors, BothSidesReadThatItDoes) {
  const Rig rig;

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_ERRORS);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL),
            ACCELERATOR_FRONTEND_CONTROL_ERRORS);
}

TEST(WhenTheFirmwareReportsErrors, BothSidesReadHowManyOfEachKind) {
  Rig rig;

  rig.FirmwareReports(kMemory, kCorrected);
  rig.FirmwareReports(kMemory, kCorrected);
  rig.FirmwareReports(kMemory, kContained);
  rig.FirmwareReports(kLink, kContained);
  rig.FirmwareReports(kEngine, kContained);
  rig.FirmwareReports(kFirmware, kCorrected);

  for (const auto& [source, within, count] : {
           std::tuple{kMemory, ACCELERATOR_RINGS_ERRORS_CORRECTED, 2U},
           std::tuple{kMemory, ACCELERATOR_RINGS_ERRORS_CONTAINED, 1U},
           std::tuple{kMemory, ACCELERATOR_RINGS_ERRORS_FATAL, 0U},
           std::tuple{kLink, ACCELERATOR_RINGS_ERRORS_CORRECTED, 0U},
           std::tuple{kLink, ACCELERATOR_RINGS_ERRORS_CONTAINED, 1U},
           std::tuple{kEngine, ACCELERATOR_RINGS_ERRORS_CONTAINED, 1U},
           std::tuple{kFirmware, ACCELERATOR_RINGS_ERRORS_CORRECTED, 1U},
           std::tuple{kFirmware, ACCELERATOR_RINGS_ERRORS_CONTAINED, 0U},
       }) {
    EXPECT_EQ(rig.HostRead(CountOf(source, within)), count)
        << "source " << source << " at " << within;
    EXPECT_EQ(rig.CpuRead(CountOf(source, within)), count)
        << "source " << source << " at " << within;
  }
}

TEST(WhenTheFirmwareReportsAnError, BothSidesReadItsNumber) {
  Rig rig;
  ASSERT_EQ(rig.HostRead(ACCELERATOR_RINGS_ERROR_SEQUENCE), 0U);

  rig.FirmwareReports(kMemory, kCorrected);
  rig.FirmwareReports(kEngine, kContained);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_ERROR_SEQUENCE), 2U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_ERROR_SEQUENCE), 2U);
}

TEST(WhenTheFirmwareReportsAnErrorOfNoKindThereIs,
     TheWriteIsRefusedAndNothingIsCounted) {
  Rig rig;

  for (const std::uint32_t report : {
           Error(ACCELERATOR_FRONTEND_REPORT_SOURCE_NONE, kCorrected),
           Error(kFirmware + 1, kCorrected),
           Error(kMemory, 0),
           Error(kMemory, kFatal + 1),
       }) {
    EXPECT_FALSE(rig.frontend.WriteCpuRegister(ACCELERATOR_FRONTEND_REPORT,
                                               LittleEndianBytes(report)))
        << "report " << report;
  }

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_ERROR_SEQUENCE), 0U);
}

TEST(WhenTheHostDisablesTheCard, ItsErrorsStayCounted) {
  Rig rig;
  rig.BringTheCardUp();
  rig.FirmwareReports(kMemory, kCorrected);

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  EXPECT_EQ(rig.HostRead(CountOf(kMemory, ACCELERATOR_RINGS_ERRORS_CORRECTED)),
            1U);
}

TEST(WhenTheFirmwareReportsAnErrorItCanGoOnFrom, NothingIsFatal) {
  Rig rig;
  rig.BringTheCardUp();

  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);
  rig.FirmwareReports(kMemory, kContained);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL),
            ACCELERATOR_RINGS_FATAL_NONE);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL_WHERE), 0U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_READY | ACCELERATOR_RINGS_STATUS_ERRORS);
}

TEST(WhenTheFirmwareReportsAnErrorItCannotGoOnFrom,
     TheHostReadsWhatAndWhereItWasAndThatTheCardIsNotReady) {
  Rig rig({.channels = 1, .reports_errors = true});
  rig.BringTheCardUp();
  rig.BringAChannelUp();

  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);
  rig.FirmwareReports(kMemory, kFatal);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL),
            ACCELERATOR_RINGS_FATAL_MEMORY);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL_WHERE), 0x1234U);
  EXPECT_EQ(rig.HostRead(CountOf(kMemory, ACCELERATOR_RINGS_ERRORS_FATAL)), 1U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            1U << ACCELERATOR_RINGS_STATUS_CHANNELS_SHIFT |
                ACCELERATOR_RINGS_STATUS_ERRORS);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_CHANNEL +
                         ACCELERATOR_RINGS_CHANNEL_STATUS),
            0U);
}

TEST(WhenTheCardHasDied, NothingItsCpuSaysIsHeard) {
  Rig rig({.boots_from_host = true, .channels = 1, .reports_errors = true});
  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_RINGS_BOOT_STAGE_FIRMWARE);
  rig.BringTheCardUp();
  rig.BringAChannelUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);
  rig.FirmwareReports(kMemory, kFatal);
  const Rig as_it_died = rig;

  for (const auto& [offset, value] : {
           std::pair{ACCELERATOR_FRONTEND_CONTROL, 1U},
           std::pair{ACCELERATOR_FRONTEND_REQUEST_HEAD, 1U},
           std::pair{ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1U},
           std::pair{ACCELERATOR_FRONTEND_BOOT_STAGE,
                     ACCELERATOR_RINGS_BOOT_STAGE_ROM},
           std::pair{ACCELERATOR_FRONTEND_IMAGE_ASK, 1U},
           std::pair{ACCELERATOR_FRONTEND_ERROR_WHERE, 0x5678U},
           std::pair{ACCELERATOR_FRONTEND_REPORT, Error(kFirmware, kFatal)},
           std::pair{ACCELERATOR_FRONTEND_CHANNEL +
                         ACCELERATOR_FRONTEND_CHANNEL_CONTROL,
                     1U},
           std::pair{ACCELERATOR_FRONTEND_CHANNEL +
                         ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL,
                     1U},
       }) {
    rig.CpuWrite(offset, value);
  }

  for (std::uint64_t offset = 0;
       offset < std::uint64_t{2} * ACCELERATOR_RINGS_CHANNEL; offset += 4) {
    EXPECT_EQ(rig.HostRead(offset), as_it_died.HostRead(offset))
        << "at " << offset;
  }
}

TEST(WhenTheCardHasDied, ItsCpuIsInterruptedNoMore) {
  Rig rig;
  rig.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DOORBELL);
  rig.HostWrite(ACCELERATOR_RINGS_REQUEST_TAIL, 1);
  ASSERT_TRUE(rig.frontend.CpuInterrupting());

  rig.FirmwareReports(kFirmware, kFatal);

  EXPECT_FALSE(rig.frontend.CpuInterrupting());
}

TEST(WhenTheHostEnablesACardThatHasDied, ItStaysDisabled) {
  Rig rig;
  rig.FirmwareReports(kFirmware, kFatal);

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_CONTROL), 0U);
}

TEST(WhenTheCardsWatchdogBites, TheCardHasDiedWithNoWordFromItsFirmware) {
  Rig rig;
  rig.BringTheCardUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);

  rig.frontend.TheWatchdogBit();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL),
            ACCELERATOR_RINGS_FATAL_FIRMWARE);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL_WHERE), 0U);
  EXPECT_EQ(rig.HostRead(CountOf(kFirmware, ACCELERATOR_RINGS_ERRORS_FATAL)),
            1U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_ERRORS);
}

TEST(WhenTheWatchdogOfACardThatHasDiedBites, WhatItDiedOfStays) {
  Rig rig;
  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);
  rig.FirmwareReports(kMemory, kFatal);

  rig.frontend.TheWatchdogBit();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL),
            ACCELERATOR_RINGS_FATAL_MEMORY);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_FATAL_WHERE), 0x1234U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_ERROR_SEQUENCE), 1U);
}

TEST(WhenTheWatchdogOfACardThatReportsNoErrorsBites, TheCardGoesOnAsBefore) {
  Rig rig(AcceleratorFrontendLogic::Straps{});
  rig.BringTheCardUp();

  rig.frontend.TheWatchdogBit();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_READY);
}

TEST(WhenTheHostResetsACardThatHasDied, ItIsAsAtPowerOnAndTakesRequestsAgain) {
  Rig rig;
  const Rig fresh;
  rig.BringTheCardUp();
  rig.FirmwareReports(kMemory, kCorrected);
  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);
  rig.FirmwareReports(kMemory, kFatal);

  rig.HostWrite(ACCELERATOR_RINGS_RESET, ACCELERATOR_RINGS_RESET_CARD);

  for (std::uint64_t offset = 0; offset < ACCELERATOR_RINGS_CHANNEL;
       offset += 4) {
    EXPECT_EQ(rig.HostRead(offset), fresh.HostRead(offset)) << "at " << offset;
    EXPECT_EQ(rig.CpuRead(offset), fresh.CpuRead(offset)) << "at " << offset;
  }
  rig.BringTheCardUp();
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_READY | ACCELERATOR_RINGS_STATUS_ERRORS);
}

TEST(WhenTheCardWasNotMadeToReportItsErrors,
     ItSaysSoAndNeitherSideHasTheRegisters) {
  Rig rig(AcceleratorFrontendLogic::Straps{});

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS), 0U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL), 0U);
  // Everything between the last of the registers every card has and the
  // first data channel.
  for (std::uint64_t offset = 0x8C; offset < ACCELERATOR_RINGS_CHANNEL;
       offset += 4) {
    EXPECT_EQ(rig.HostRead(offset), std::nullopt) << "at " << offset;
    EXPECT_EQ(rig.CpuRead(offset), std::nullopt) << "at " << offset;
    EXPECT_FALSE(rig.frontend.WriteHostRegister(
        offset, LittleEndianBytes(std::uint32_t{0x101})))
        << "at " << offset;
    EXPECT_FALSE(rig.frontend.WriteCpuRegister(
        offset, LittleEndianBytes(std::uint32_t{0x101})))
        << "at " << offset;
  }
}

}  // namespace socpuppet
