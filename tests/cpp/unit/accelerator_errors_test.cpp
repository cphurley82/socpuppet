// The errors of the accelerator card, as its frontend keeps them: counted,
// told to the host, and the end of a card that cannot go on.

#include <array>
#include <cstddef>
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

  // What a host does to enable the event ring, and its firmware to be ready
  // to write in it.
  void BringTheEventRingUp() {
    HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
              ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE);
    CpuWrite(ACCELERATOR_FRONTEND_EVENT_STATUS,
             ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED);
    CpuWrite(ACCELERATOR_FRONTEND_EVENT_CONTROL,
             ACCELERATOR_FRONTEND_EVENT_CONTROL_READY);
  }
  // The firmware hands the host the records before `tail`.
  void FirmwareRecords(std::uint32_t tail) {
    CpuWrite(ACCELERATOR_FRONTEND_EVENT_TAIL, tail);
  }
  // The same, of a record that has a crash dump beside it.
  void FirmwareRecordsWithADump(std::uint32_t tail) {
    CpuWrite(ACCELERATOR_FRONTEND_EVENT_TAIL,
             tail | ACCELERATOR_FRONTEND_EVENT_TAIL_DUMP);
  }
  // The host, whose event ring is enabled, says there is room for a dump.
  void HostGivesRoom() {
    HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
              ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE |
                  ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM);
  }
  // Whether there is room for a dump, as each side reads it.
  bool HostReadsRoom() const {
    return (HostRead(ACCELERATOR_RINGS_EVENT_CONTROL).value_or(0) &
            ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM) != 0;
  }
  bool CpuReadsRoom() const {
    return (CpuRead(ACCELERATOR_FRONTEND_EVENT_STATUS).value_or(0) &
            ACCELERATOR_FRONTEND_EVENT_STATUS_DUMP_ROOM) != 0;
  }
  void HostHasReadRecords(std::uint32_t head) {
    HostWrite(ACCELERATOR_RINGS_EVENT_HEAD, head);
  }
  // What the host's interrupt lines do once a fall has had its chance to be
  // seen.
  void LinesHaveFallen() { frontend.HostInterrupts().Rearm(); }
  bool Interrupted(std::size_t line) {
    return frontend.HostInterrupts().Interrupting(line);
  }

  void FirmwareReports(std::uint32_t source, std::uint32_t severity) {
    CpuWrite(ACCELERATOR_FRONTEND_REPORT, Error(source, severity));
  }
};

// The line of the event ring on a card with no data channels, and what else
// a test looks at on such a card.
constexpr std::size_t kEventLine = 1;
constexpr std::size_t kControlLine = 0;

// A card that is up, with its event ring.
Rig ACardThatIsUp() {
  Rig rig;
  rig.BringTheCardUp();
  rig.BringTheEventRingUp();
  return rig;
}

// The same, whose host has given it room for a crash dump.
Rig ACardWithRoomForADump() {
  Rig rig = ACardThatIsUp();
  rig.HostGivesRoom();
  return rig;
}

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
  rig.BringTheEventRingUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);
  rig.FirmwareReports(kMemory, kFatal);
  rig.FirmwareRecords(/*tail=*/1);
  const Rig as_it_died = rig;

  for (const auto& [offset, value] : {
           std::pair{ACCELERATOR_FRONTEND_CONTROL,
                     ACCELERATOR_FRONTEND_CONTROL_READY},
           std::pair{ACCELERATOR_FRONTEND_REQUEST_HEAD, 1U},
           std::pair{ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1U},
           std::pair{ACCELERATOR_FRONTEND_BOOT_STAGE,
                     ACCELERATOR_RINGS_BOOT_STAGE_ROM},
           std::pair{ACCELERATOR_FRONTEND_IMAGE_ASK,
                     ACCELERATOR_FRONTEND_IMAGE_ASK_READ},
           std::pair{ACCELERATOR_FRONTEND_EVENT_CONTROL,
                     ACCELERATOR_FRONTEND_EVENT_CONTROL_READY},
           std::pair{ACCELERATOR_FRONTEND_EVENT_TAIL, 2U},
           std::pair{ACCELERATOR_FRONTEND_EVENTS_LOST, 1U},
           std::pair{ACCELERATOR_FRONTEND_ERROR_WHERE, 0x5678U},
           std::pair{ACCELERATOR_FRONTEND_REPORT, Error(kFirmware, kFatal)},
           std::pair{ACCELERATOR_FRONTEND_CHANNEL +
                         ACCELERATOR_FRONTEND_CHANNEL_CONTROL,
                     ACCELERATOR_FRONTEND_CHANNEL_CONTROL_READY},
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
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_BASE_LOW, 0x1000);
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_SLOTS, 8);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_ENABLED);
  rig.BringTheEventRingUp();
  rig.HostGivesRoom();
  rig.FirmwareReports(kMemory, kCorrected);
  rig.FirmwareRecords(/*tail=*/1);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENTS_LOST, 1);
  rig.CpuWrite(ACCELERATOR_FRONTEND_ERROR_WHERE, 0x1234);
  rig.FirmwareReports(kMemory, kFatal);

  rig.HostWrite(ACCELERATOR_RINGS_RESET, ACCELERATOR_RINGS_RESET_CARD);

  for (std::uint64_t offset = 0; offset < ACCELERATOR_RINGS_CHANNEL;
       offset += 4) {
    EXPECT_EQ(rig.HostRead(offset), fresh.HostRead(offset)) << "at " << offset;
    EXPECT_EQ(rig.CpuRead(offset), fresh.CpuRead(offset)) << "at " << offset;
  }
  EXPECT_FALSE(rig.Interrupted(kEventLine));
  rig.BringTheCardUp();
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS),
            ACCELERATOR_RINGS_STATUS_READY | ACCELERATOR_RINGS_STATUS_ERRORS);
}

TEST(WhenTheHostHasSetUpItsEventRing, TheCpuReadsWhereItIsAndHowBig) {
  Rig rig;

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_BASE_LOW, 0x1000);
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_BASE_HIGH, 0x2);
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_SLOTS, 8);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_BASE_LOW), 0x1000U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_BASE_HIGH), 0x2U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_SLOTS), 8U);
}

TEST(WhenTheHostEnablesTheEventRing,
     TheCpuIsToldAndTheHostSeesReadyOnceItSaysSo) {
  Rig rig;
  rig.BringTheCardUp();

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
                ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_STATUS),
            ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_STATUS), 0U);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_CONTROL,
               ACCELERATOR_FRONTEND_EVENT_CONTROL_READY);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_STATUS),
            ACCELERATOR_RINGS_EVENT_STATUS_READY);
}

TEST(WhenTheHostEnablesTheEventRingBeforeTheCardIsReady, ItIsNotEnabled) {
  Rig rig;

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
                ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_CONTROL), 0U);
}

TEST(WhenTheCpuHasAskedToBeToldOfTheEventRing, ItIsInterruptedAndToldByWhat) {
  Rig rig;
  rig.BringTheCardUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_ENABLED);
  ASSERT_FALSE(rig.frontend.CpuInterrupting());

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
                ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE);

  EXPECT_TRUE(rig.frontend.CpuInterrupting());
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_INTERRUPTING),
            ACCELERATOR_FRONTEND_INTERRUPTING_EVENTS);
}

TEST(WhenTheCpuEnablesEventInterruptsThatThereAreNone,
     ItReadsBackOnlyTheOnesThereAre) {
  Rig rig;

  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE, 0xFFFF'FFFF);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE),
            ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_ENABLED |
                ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_DISABLED |
                ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_EVENTS_READ);
}

TEST(WhenTheFirmwareWritesARecordIntoTheEmptyRing,
     TheHostIsInterruptedOnTheEventsLineAloneAndReadsTheTail) {
  Rig rig = ACardThatIsUp();

  rig.FirmwareRecords(/*tail=*/1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 1U);
  EXPECT_TRUE(rig.Interrupted(kEventLine));
  EXPECT_FALSE(rig.Interrupted(kControlLine));
}

TEST(WhenTheHostReadsARecord, TheInterruptStops) {
  Rig rig = ACardThatIsUp();
  rig.FirmwareRecords(/*tail=*/1);

  rig.HostHasReadRecords(/*head=*/1);
  rig.LinesHaveFallen();

  EXPECT_FALSE(rig.Interrupted(kEventLine));
}

TEST(WhenTheHostReadsARecord, TheCpuIsToldAndReadsTheHead) {
  Rig rig = ACardThatIsUp();
  rig.FirmwareRecords(/*tail=*/1);

  rig.HostHasReadRecords(/*head=*/1);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_HEAD), 1U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_STATUS),
            ACCELERATOR_FRONTEND_EVENT_STATUS_EVENTS_READ);
}

TEST(WhenTheFirmwareSaysThatRecordsAreLost, TheHostReadsHowManyInAll) {
  Rig rig = ACardThatIsUp();

  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENTS_LOST, 1);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENTS_LOST, 2);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENTS_LOST), 3U);
}

TEST(WhenTheHostDisablesTheEventRing,
     TheCpuIsToldAndItIsReleasingUntilTheFirmwareHasLetGo) {
  Rig rig = ACardThatIsUp();

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL, 0);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_STATUS),
            ACCELERATOR_RINGS_EVENT_STATUS_RELEASING);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_STATUS),
            ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_STATUS,
               ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_STATUS), 0U);
}

TEST(WhenTheFirmwareWritesARecordAfterTheHostDisabledTheEventRing,
     TheHostIsNotTold) {
  Rig rig = ACardThatIsUp();
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL, 0);

  rig.FirmwareRecords(/*tail=*/1);

  EXPECT_FALSE(rig.Interrupted(kEventLine));
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 0U);
}

TEST(WhenTheHostEnablesTheEventRingAgain, ItStartsEmpty) {
  Rig rig = ACardThatIsUp();
  rig.FirmwareRecords(/*tail=*/1);
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL, 0);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_STATUS,
               ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED);

  rig.BringTheEventRingUp();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 0U);
}

TEST(WhenTheHostDisablesTheCard, ItsEventRingGoesWithItAndIsLetGoOfWithIt) {
  Rig rig = ACardThatIsUp();

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_CONTROL), 0U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_STATUS),
            ACCELERATOR_RINGS_EVENT_STATUS_RELEASING);
  rig.CpuWrite(ACCELERATOR_FRONTEND_STATUS,
               ACCELERATOR_FRONTEND_STATUS_DISABLED);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_STATUS), 0U);
}

TEST(WhenTheHostGivesRoomForADump, BothSidesReadThatThereIs) {
  Rig rig = ACardThatIsUp();
  ASSERT_FALSE(rig.HostReadsRoom());
  ASSERT_FALSE(rig.CpuReadsRoom());

  rig.HostGivesRoom();

  EXPECT_TRUE(rig.HostReadsRoom());
  EXPECT_TRUE(rig.CpuReadsRoom());
}

TEST(WhenTheHostGivesRoomForADumpAsItEnablesTheEventRing, ItIsGiven) {
  Rig rig;
  rig.BringTheCardUp();

  rig.HostGivesRoom();

  EXPECT_TRUE(rig.CpuReadsRoom());
}

TEST(WhenTheHostGivesRoomForADumpWithNoEventRing, ThereIsNone) {
  Rig rig;
  rig.BringTheCardUp();

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
                ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM);

  EXPECT_FALSE(rig.HostReadsRoom());
  EXPECT_FALSE(rig.CpuReadsRoom());
}

TEST(WhenTheHostGivesRoomForADump, TheCpuIsNotInterrupted) {
  Rig rig = ACardThatIsUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE, 0xFFFF'FFFF);

  rig.HostGivesRoom();

  EXPECT_FALSE(rig.frontend.CpuInterrupting());
}

TEST(WhenTheFirmwareWritesARecordWithADump, TheHostIsToldOfItAsOfAnyOther) {
  Rig rig = ACardWithRoomForADump();

  rig.FirmwareRecordsWithADump(/*tail=*/1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 1U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_TAIL), 1U);
  EXPECT_TRUE(rig.Interrupted(kEventLine));
}

TEST(WhenTheFirmwareWritesARecordWithADump, TheRoomIsTheHostsAgain) {
  Rig rig = ACardWithRoomForADump();

  rig.FirmwareRecordsWithADump(/*tail=*/1);

  EXPECT_FALSE(rig.HostReadsRoom());
  EXPECT_FALSE(rig.CpuReadsRoom());
}

TEST(WhenTheFirmwareWritesARecordWithNoDump, TheRoomIsStillTheCards) {
  Rig rig = ACardWithRoomForADump();

  rig.FirmwareRecords(/*tail=*/1);

  EXPECT_TRUE(rig.HostReadsRoom());
  EXPECT_TRUE(rig.CpuReadsRoom());
}

TEST(WhenTheHostHasTakenADumpAndGivesItsRoomAgain, TheCpuReadsThatThereIs) {
  Rig rig = ACardWithRoomForADump();
  rig.FirmwareRecordsWithADump(/*tail=*/1);

  rig.HostGivesRoom();

  EXPECT_TRUE(rig.CpuReadsRoom());
}

TEST(WhenTheHostGivesRoomForADumpAgain, TheEventRingGoesOnFromWhereItWas) {
  Rig rig = ACardWithRoomForADump();
  rig.FirmwareRecordsWithADump(/*tail=*/1);

  rig.HostGivesRoom();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 1U);
}

TEST(WhenTheHostGivesRoomForADumpAndDoesNotSayThatTheEventRingIsEnabled,
     TheRingIsDisabledAndThereIsNoRoom) {
  Rig rig = ACardThatIsUp();

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
                ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_CONTROL), 0U);
}

// The card may be writing a dump there. The host takes the room back with the
// ring, and waits for the card to let go of both.
TEST(WhenTheHostWritesThatTheEventRingIsEnabledAndNothingOfRoom,
     TheRoomIsStillTheCards) {
  Rig rig = ACardWithRoomForADump();

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL,
                ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE);

  EXPECT_TRUE(rig.HostReadsRoom());
  EXPECT_TRUE(rig.CpuReadsRoom());
}

TEST(WhenTheFirmwareWritesOnesToAllOfTheEventStatus, TheRoomForADumpStays) {
  Rig rig = ACardWithRoomForADump();

  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_STATUS, 0xFFFF'FFFF);

  EXPECT_TRUE(rig.CpuReadsRoom());
}

TEST(WhenTheHostDisablesTheEventRing, TheRoomForADumpGoesWithIt) {
  Rig rig = ACardWithRoomForADump();

  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL, 0);

  EXPECT_FALSE(rig.HostReadsRoom());
  EXPECT_FALSE(rig.CpuReadsRoom());
}

TEST(WhenTheHostDisablesTheCard, TheRoomForADumpGoesWithItsEventRing) {
  Rig rig = ACardWithRoomForADump();

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  EXPECT_FALSE(rig.HostReadsRoom());
  EXPECT_FALSE(rig.CpuReadsRoom());
}

TEST(WhenTheHostGivesRoomForADumpBeforeTheCardHasLetGoOfTheEventRing,
     ThereIsNone) {
  Rig rig = ACardWithRoomForADump();
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL, 0);

  rig.HostGivesRoom();

  EXPECT_FALSE(rig.HostReadsRoom());
  EXPECT_FALSE(rig.CpuReadsRoom());
}

TEST(WhenTheHostEnablesTheEventRingAgain, ThereIsNoRoomForADumpUntilItGivesIt) {
  Rig rig = ACardWithRoomForADump();
  rig.HostWrite(ACCELERATOR_RINGS_EVENT_CONTROL, 0);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENT_STATUS,
               ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED);

  rig.BringTheEventRingUp();

  EXPECT_FALSE(rig.HostReadsRoom());
  EXPECT_FALSE(rig.CpuReadsRoom());
}

TEST(WhenAHostThatGivesNoRoomForADumpIsHandedARecord,
     NeitherSideReadsABitThatIsNewWithDumps) {
  Rig rig = ACardThatIsUp();

  rig.FirmwareRecords(/*tail=*/1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_CONTROL),
            ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_STATUS),
            ACCELERATOR_RINGS_EVENT_STATUS_READY);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 1U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_EVENT_STATUS), 0U);
}

TEST(WhenTheCardDies, TheHostIsInterruptedThoughItHasNoEventRing) {
  Rig rig;

  rig.frontend.TheWatchdogBit();

  EXPECT_TRUE(rig.Interrupted(kEventLine));
}

TEST(WhenTheHostHasSeenThatTheCardDied, TheInterruptStops) {
  Rig rig = ACardThatIsUp();
  rig.FirmwareReports(kMemory, kFatal);
  ASSERT_TRUE(rig.Interrupted(kEventLine));

  rig.HostHasReadRecords(/*head=*/0);
  rig.LinesHaveFallen();

  EXPECT_FALSE(rig.Interrupted(kEventLine));
}

TEST(WhenTheCardDiesBeforeTheEventsLineHasFallen,
     TheHostIsInterruptedOnceItHas) {
  Rig rig = ACardThatIsUp();
  rig.FirmwareRecords(/*tail=*/1);
  rig.HostHasReadRecords(/*head=*/1);

  rig.FirmwareReports(kMemory, kFatal);

  EXPECT_FALSE(rig.Interrupted(kEventLine));
  ASSERT_TRUE(rig.frontend.HostInterrupts().Quieted());
  rig.LinesHaveFallen();
  EXPECT_TRUE(rig.Interrupted(kEventLine));
}

TEST(WhenTheFirmwareHasSaidTheCardDied, ItCanStillRecordWhatItDiedOf) {
  Rig rig = ACardThatIsUp();
  rig.FirmwareReports(kMemory, kFatal);

  rig.FirmwareRecords(/*tail=*/1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 1U);
}

TEST(WhenTheFirmwareHasSaidTheCardDied, ItCanStillSayOnceThatThereIsNoRecord) {
  Rig rig = ACardThatIsUp();
  rig.FirmwareReports(kMemory, kFatal);

  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENTS_LOST, 1);
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENTS_LOST, 1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENTS_LOST), 1U);
}

TEST(WhenFirmwareStartsAgainAfterItsWatchdogBit, NoRecordOfItsIsHeard) {
  Rig rig = ACardThatIsUp();
  rig.frontend.TheWatchdogBit();

  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENTS_LOST, 1);
  rig.FirmwareRecords(/*tail=*/1);

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENTS_LOST), 1U);
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENT_TAIL), 0U);
}

TEST(WhenTheCardsWatchdogBites, TheErrorIsOneWithNoRecord) {
  Rig rig = ACardThatIsUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_EVENTS_LOST, 3);

  rig.frontend.TheWatchdogBit();

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_EVENTS_LOST), 4U);
}

TEST(WhenACardHasChannelsAndAForwarder, ItsEventsVectorIsAfterAllOfTheirs) {
  const Rig alone;
  const Rig with_both(
      {.forwarder_offset = 0x1000, .channels = 2, .reports_errors = true});

  EXPECT_EQ(alone.HostRead(ACCELERATOR_RINGS_EVENT_VECTOR), 1U);
  EXPECT_EQ(with_both.HostRead(ACCELERATOR_RINGS_EVENT_VECTOR), 4U);
}

TEST(WhenACardHasAnEventRingAndChannels, NeitherIsTakenForTheOther) {
  Rig rig({.channels = 1, .reports_errors = true});
  rig.BringTheCardUp();
  rig.BringAChannelUp();
  rig.BringTheEventRingUp();

  rig.FirmwareRecords(/*tail=*/1);

  EXPECT_FALSE(rig.Interrupted(1));
  EXPECT_TRUE(rig.Interrupted(2));
}

TEST(WhenACardHasAnEventRingAndOneChannel, ItHasNoRegistersOfASecond) {
  const Rig rig({.channels = 1, .reports_errors = true});

  EXPECT_EQ(rig.HostRead(std::uint64_t{2} * ACCELERATOR_RINGS_CHANNEL),
            std::nullopt);
  EXPECT_EQ(rig.CpuRead(std::uint64_t{2} * ACCELERATOR_FRONTEND_CHANNEL),
            std::nullopt);
}

TEST(WhenTheCardWasNotMadeToReportItsErrors,
     ItSaysSoAndNeitherSideHasTheRegisters) {
  Rig rig(AcceleratorFrontendLogic::Straps{});

  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_STATUS), 0U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CONTROL), 0U);
  // It has no telemetry page either, and its host may ask where that is.
  EXPECT_EQ(rig.HostRead(ACCELERATOR_RINGS_TELEMETRY), 0U);
  // Everything between the last of the registers every card has and the
  // first data channel.
  for (std::uint64_t offset = ACCELERATOR_RINGS_EVENT_CONTROL;
       offset < ACCELERATOR_RINGS_CHANNEL; offset += 4) {
    // All but the one that says where the telemetry page is, read above.
    if (offset != ACCELERATOR_RINGS_TELEMETRY) {
      EXPECT_EQ(rig.HostRead(offset), std::nullopt) << "at " << offset;
    }
    EXPECT_EQ(rig.CpuRead(offset), std::nullopt) << "at " << offset;
    EXPECT_FALSE(rig.frontend.WriteHostRegister(
        offset, LittleEndianBytes(Error(kMemory, kCorrected))))
        << "at " << offset;
    EXPECT_FALSE(rig.frontend.WriteCpuRegister(
        offset, LittleEndianBytes(Error(kMemory, kCorrected))))
        << "at " << offset;
  }
}

}  // namespace socpuppet
