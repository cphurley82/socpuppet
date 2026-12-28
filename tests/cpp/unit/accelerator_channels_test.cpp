// The data channels of the accelerator card's frontend: a card with several
// pairs of rings, one for each of several users.

#include <array>
#include <cstdint>
#include <optional>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

#include "socpuppet/core/accelerator_frontend_logic.h"
#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/accelerator_frontend.h"
#include "socpuppet/regs/accelerator_rings.h"

namespace socpuppet {

namespace {

using ::testing::ElementsAre;
using ::testing::IsEmpty;

// Where the data channel `number`'s register is, on each side: `within` is
// one of the names that start ACCELERATOR_RINGS_CHANNEL_ or
// ACCELERATOR_FRONTEND_CHANNEL_.
constexpr std::uint64_t HostsChannel(std::uint32_t number,
                                     std::uint32_t within) {
  return ACCELERATOR_RINGS_CHANNEL +
         (std::uint64_t{number - 1} * ACCELERATOR_RINGS_CHANNEL_STRIDE) +
         within;
}
constexpr std::uint64_t CpusChannel(std::uint32_t number,
                                    std::uint32_t within) {
  return ACCELERATOR_FRONTEND_CHANNEL +
         (std::uint64_t{number - 1} * ACCELERATOR_FRONTEND_CHANNEL_STRIDE) +
         within;
}

// A frontend with data channels, and both its sides: the host's registers
// and its CPU's.
struct Rig {
  explicit Rig(AcceleratorFrontendLogic::Straps straps) : frontend(straps) {}
  explicit Rig(std::uint32_t channels) : Rig({.channels = channels}) {}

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

  // What a host does to enable a data channel.
  void HostEnables(std::uint32_t channel) {
    HostWrite(HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL),
              ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE);
  }
  void HostDisables(std::uint32_t channel) {
    HostWrite(HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL), 0);
  }
  // What the host reads of a data channel: what it asked, and what the card
  // says.
  std::optional<std::uint32_t> HostReadsControl(std::uint32_t channel) const {
    return HostRead(HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_CONTROL));
  }
  std::optional<std::uint32_t> HostReadsStatus(std::uint32_t channel) const {
    return HostRead(HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_STATUS));
  }

  // What the CPU reads that the host has done to a data channel.
  std::optional<std::uint32_t> CpuReadsDone(std::uint32_t channel) const {
    return CpuRead(CpusChannel(channel, ACCELERATOR_FRONTEND_CHANNEL_STATUS));
  }

  void FirmwareIsReadyFor(std::uint32_t channel) {
    CpuWrite(CpusChannel(channel, ACCELERATOR_FRONTEND_CHANNEL_CONTROL),
             ACCELERATOR_FRONTEND_CHANNEL_CONTROL_READY);
  }
  void CpuAcknowledges(std::uint32_t channel, std::uint32_t done) {
    CpuWrite(CpusChannel(channel, ACCELERATOR_FRONTEND_CHANNEL_STATUS), done);
  }

  // The firmware hands a channel's host the responses before `tail`.
  void FirmwareResponds(std::uint32_t channel, std::uint32_t tail) {
    CpuWrite(CpusChannel(channel, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL),
             tail);
  }

  // The host reads a channel's responses before `head`.
  void HostHasRead(std::uint32_t channel, std::uint32_t head) {
    HostWrite(HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_HEAD),
              head);
  }
  // What the host's interrupt lines do once a fall has had its chance to be
  // seen.
  void LinesHaveFallen() { frontend.HostInterrupts().Rearm(); }

  // The vectors the card is interrupting its host on.
  std::vector<std::size_t> Interrupted() {
    std::vector<std::size_t> vectors;
    for (std::size_t vector = 0; vector <= HostsChannelCount(); ++vector) {
      if (frontend.HostInterrupts().Interrupting(vector)) {
        vectors.push_back(vector);
      }
    }
    return vectors;
  }

  std::uint32_t HostsChannelCount() const {
    return (HostRead(ACCELERATOR_RINGS_STATUS).value_or(0) &
            ACCELERATOR_RINGS_STATUS_CHANNELS_MASK) >>
           ACCELERATOR_RINGS_STATUS_CHANNELS_SHIFT;
  }
};

// A card with two data channels, enabled, and its firmware ready.
Rig ACardThatIsUp() {
  Rig rig(2);
  rig.BringTheCardUp();
  return rig;
}

}  // namespace

TEST(WhenTheCardWasMadeWithDataChannels, BothSidesReadHowManyItHas) {
  const Rig rig(3);

  EXPECT_EQ(rig.HostsChannelCount(), 3U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CHANNELS), 3U);
}

TEST(WhenTheHostHasSetUpTheRingsOfTwoChannels,
     TheCpuReadsWhereEachChannelsAreAndHowBig) {
  Rig rig = ACardThatIsUp();

  for (const std::uint32_t channel : {1U, 2U}) {
    const std::uint32_t at = channel << 16U;
    rig.HostWrite(
        HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_REQUEST_BASE_LOW),
        at + 1);
    rig.HostWrite(
        HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_REQUEST_BASE_HIGH),
        at + 2);
    rig.HostWrite(
        HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_REQUEST_SLOTS), at + 3);
    rig.HostWrite(
        HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_BASE_LOW),
        at + 4);
    rig.HostWrite(
        HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_BASE_HIGH),
        at + 5);
    rig.HostWrite(
        HostsChannel(channel, ACCELERATOR_RINGS_CHANNEL_RESPONSE_SLOTS),
        at + 6);
  }

  for (const std::uint32_t channel : {1U, 2U}) {
    const std::uint32_t at = channel << 16U;
    for (const auto& [within, written] : {
             std::pair{ACCELERATOR_FRONTEND_CHANNEL_REQUEST_BASE_LOW, at + 1},
             std::pair{ACCELERATOR_FRONTEND_CHANNEL_REQUEST_BASE_HIGH, at + 2},
             std::pair{ACCELERATOR_FRONTEND_CHANNEL_REQUEST_SLOTS, at + 3},
             std::pair{ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_LOW, at + 4},
             std::pair{ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_HIGH, at + 5},
             std::pair{ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_SLOTS, at + 6},
         }) {
      EXPECT_EQ(rig.CpuRead(CpusChannel(channel, within)), written)
          << "channel " << channel << " at " << within;
    }
  }
}

TEST(WhenTheHostEnablesAChannel, TheCpuIsToldThatThatOneWasEnabled) {
  Rig rig = ACardThatIsUp();

  rig.HostEnables(2);

  EXPECT_EQ(rig.CpuReadsDone(2), ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
  EXPECT_EQ(rig.CpuReadsDone(1), 0U);
}

TEST(WhenTheHostEnablesAChannelBeforeTheCardIsReady,
     TheChannelIsNotEnabledAndTheCpuIsNotTold) {
  Rig rig(2);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, ACCELERATOR_RINGS_CONTROL_ENABLE);

  rig.HostEnables(1);

  EXPECT_EQ(rig.HostReadsControl(1), 0U);
  EXPECT_EQ(rig.CpuReadsDone(1), 0U);
}

TEST(WhenTheFirmwareSaysAChannelIsReady, TheHostSeesThatThatOneIs) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostEnables(2);

  rig.FirmwareIsReadyFor(2);

  EXPECT_EQ(rig.HostReadsStatus(2), ACCELERATOR_RINGS_CHANNEL_STATUS_READY);
  EXPECT_EQ(rig.HostReadsStatus(1), 0U);
}

TEST(WhenTheCpuHasEnabledAChannelsInterruptsAndTheHostRingsItsDoorbell,
     TheFrontendAsksForTheCpusAttention) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(2);
  rig.CpuWrite(CpusChannel(2, ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE),
               ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DOORBELL);
  ASSERT_FALSE(rig.frontend.CpuInterrupting());

  rig.HostWrite(HostsChannel(2, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL), 3);

  EXPECT_TRUE(rig.frontend.CpuInterrupting());
}

TEST(WhenTheCpuEnablesAChannelsInterruptsThatThereAreNone,
     ItReadsBackOnlyTheOnesThereAre) {
  Rig rig = ACardThatIsUp();
  const std::uint64_t enable =
      CpusChannel(1, ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE);

  rig.CpuWrite(enable, 0xFFFF'FFFF);

  EXPECT_EQ(rig.CpuRead(enable),
            ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_ENABLED |
                ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DISABLED |
                ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DOORBELL |
                ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_RESPONSES_READ);
}

TEST(WhenTheHostRingsAChannelsDoorbell,
     TheCpuIsToldOnThatChannelAloneAndReadsTheTail) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostEnables(2);
  for (const std::uint32_t channel : {1U, 2U}) {
    rig.CpuAcknowledges(channel, ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
  }

  rig.HostWrite(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL), 3);

  EXPECT_EQ(rig.CpuReadsDone(1), ACCELERATOR_FRONTEND_CHANNEL_STATUS_DOORBELL);
  EXPECT_EQ(rig.CpuReadsDone(2), 0U);
  EXPECT_EQ(
      rig.CpuRead(CpusChannel(1, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_TAIL)),
      3U);
}

TEST(WhenTheFirmwareHasTakenAChannelsRequests, TheHostReadsTheHeadItWrote) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);

  rig.CpuWrite(CpusChannel(1, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD), 3);

  EXPECT_EQ(
      rig.HostRead(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_REQUEST_HEAD)),
      3U);
}

TEST(WhenEitherSideReachesForAChannelTheCardHasNot, TheAccessIsRefused) {
  Rig rig = ACardThatIsUp();
  const std::uint64_t hosts =
      HostsChannel(3, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL);
  const std::uint64_t cpus =
      CpusChannel(3, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD);

  EXPECT_EQ(rig.HostRead(hosts), std::nullopt);
  EXPECT_EQ(rig.CpuRead(cpus), std::nullopt);
  EXPECT_FALSE(rig.frontend.WriteHostRegister(
      hosts, LittleEndianBytes(std::uint32_t{1})));
  EXPECT_FALSE(
      rig.frontend.WriteCpuRegister(cpus, LittleEndianBytes(std::uint32_t{1})));
}

TEST(WhenTheFirmwareWritesAResponseIntoAChannelsEmptyRing,
     TheHostIsInterruptedOnThatChannelsVectorAlone) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostEnables(2);

  rig.FirmwareResponds(2, /*tail=*/1);

  EXPECT_THAT(rig.Interrupted(), ElementsAre(2));
}

TEST(WhenAChannelsRingIsEmptiedAndAResponseArrivesBeforeItsLineHasFallen,
     TheHostIsInterruptedOnlyOnceItHas) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.FirmwareResponds(1, /*tail=*/1);
  rig.HostHasRead(1, /*head=*/1);

  rig.FirmwareResponds(1, /*tail=*/2);

  EXPECT_THAT(rig.Interrupted(), IsEmpty());
  ASSERT_TRUE(rig.frontend.HostInterrupts().Quieted());
  rig.LinesHaveFallen();
  EXPECT_THAT(rig.Interrupted(), ElementsAre(1));
}

TEST(WhenTheHostReadsAChannelsResponses,
     ItsInterruptStopsAndTheOtherChannelsStay) {
  Rig rig = ACardThatIsUp();
  for (const std::uint32_t channel : {1U, 2U}) {
    rig.HostEnables(channel);
    rig.FirmwareResponds(channel, /*tail=*/1);
  }
  rig.CpuWrite(ACCELERATOR_FRONTEND_RESPONSE_TAIL, 1);

  rig.HostHasRead(1, /*head=*/1);

  EXPECT_THAT(rig.Interrupted(), ElementsAre(0, 2));
}

TEST(WhenTheHostReadsAChannelsResponses, TheCpuIsToldAndReadsTheHead) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.CpuAcknowledges(1, ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
  rig.FirmwareResponds(1, /*tail=*/1);

  rig.HostHasRead(1, /*head=*/1);

  EXPECT_EQ(rig.CpuReadsDone(1),
            ACCELERATOR_FRONTEND_CHANNEL_STATUS_RESPONSES_READ);
  EXPECT_EQ(
      rig.CpuRead(CpusChannel(1, ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_HEAD)),
      1U);
}

TEST(WhenTheFirmwareWritesAChannelsResponseTail, TheHostReadsIt) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);

  rig.FirmwareResponds(1, /*tail=*/2);

  EXPECT_EQ(
      rig.HostRead(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_RESPONSE_TAIL)),
      2U);
}

TEST(WhenTheHostDisablesAChannel, TheCpuIsToldAndTheHostNoLongerSeesReady) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.CpuAcknowledges(1, ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
  rig.FirmwareIsReadyFor(1);

  rig.HostDisables(1);

  EXPECT_EQ(rig.CpuReadsDone(1), ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
  EXPECT_EQ(rig.HostReadsControl(1), 0U);
  EXPECT_EQ(rig.HostReadsStatus(1), ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING);
}

TEST(WhenTheHostDisablesAChannelTheFirmwareHasNotSeenItEnable,
     TheCpuIsToldOnlyThatItWasDisabled) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostWrite(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL), 3);

  rig.HostDisables(1);

  EXPECT_EQ(rig.CpuReadsDone(1), ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
}

TEST(WhenTheHostEnablesAChannelTheFirmwareHasNotLetGoOf, ItStaysDisabled) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostDisables(1);

  rig.HostEnables(1);

  EXPECT_EQ(rig.HostReadsControl(1), 0U);
  EXPECT_EQ(rig.HostReadsStatus(1), ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING);
}

TEST(WhenTheFirmwareHasLetGoOfAChannel, TheHostCanEnableItAgain) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostDisables(1);
  rig.CpuAcknowledges(1, ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
  ASSERT_EQ(rig.HostReadsStatus(1), 0U);

  rig.HostEnables(1);

  EXPECT_EQ(rig.HostReadsControl(1), ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE);
}

TEST(WhenTheHostEnablesAChannelThatIsEnabled, ItsRingsStayAsTheyAre) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostWrite(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL), 3);

  rig.HostEnables(1);

  EXPECT_EQ(
      rig.CpuRead(CpusChannel(1, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_TAIL)),
      3U);
}

TEST(WhenTheHostDisablesAChannelThatIsNotEnabled, NobodyIsAskedToLetGoOfIt) {
  Rig rig = ACardThatIsUp();

  rig.HostDisables(1);

  EXPECT_EQ(rig.CpuReadsDone(1), 0U);
  EXPECT_EQ(rig.HostReadsStatus(1), 0U);
}

TEST(WhenTheFirmwareAnswersOnAChannelTheHostHasDisabled,
     TheHostSeesNoResponseNoInterruptAndNoReady) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostDisables(1);

  rig.FirmwareResponds(1, /*tail=*/1);
  rig.FirmwareIsReadyFor(1);

  EXPECT_THAT(rig.Interrupted(), IsEmpty());
  EXPECT_EQ(
      rig.HostRead(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_RESPONSE_TAIL)),
      0U);
  EXPECT_EQ(rig.HostReadsStatus(1), ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING);
}

TEST(WhenTheHostDisablesOneChannel, AnotherStaysReadyAndStillInterrupts) {
  Rig rig = ACardThatIsUp();
  for (const std::uint32_t channel : {1U, 2U}) {
    rig.HostEnables(channel);
    rig.FirmwareIsReadyFor(channel);
    rig.FirmwareResponds(channel, /*tail=*/1);
  }

  rig.HostDisables(1);
  rig.HostHasRead(2, /*head=*/1);
  rig.LinesHaveFallen();
  rig.FirmwareResponds(2, /*tail=*/2);

  EXPECT_EQ(rig.HostReadsStatus(2), ACCELERATOR_RINGS_CHANNEL_STATUS_READY);
  EXPECT_THAT(rig.Interrupted(), ElementsAre(2));
}

TEST(WhenTheHostDisablesTheCard, EveryChannelItHadEnabledIsDisabledWithIt) {
  Rig rig(3);
  rig.BringTheCardUp();
  rig.HostEnables(1);
  rig.HostEnables(3);

  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);

  EXPECT_EQ(rig.CpuReadsDone(1), ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
  EXPECT_EQ(rig.CpuReadsDone(2), 0U);
  EXPECT_EQ(rig.CpuReadsDone(3), ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
  EXPECT_EQ(rig.HostReadsControl(1), 0U);
}

TEST(WhenTheFirmwareHasLetGoOfADisabledCard, ItHasLetGoOfEveryChannelToo) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostWrite(ACCELERATOR_RINGS_CONTROL, 0);
  ASSERT_EQ(rig.HostReadsStatus(1), ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING);

  rig.CpuWrite(ACCELERATOR_FRONTEND_STATUS,
               ACCELERATOR_FRONTEND_STATUS_DISABLED);

  EXPECT_EQ(rig.HostReadsStatus(1), 0U);
}

TEST(WhenTheFirmwareAcknowledgesWhatElseTheHostDidToTheCard,
     AChannelItHasNotLetGoOfIsStillReleasing) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostDisables(1);

  rig.CpuWrite(ACCELERATOR_FRONTEND_STATUS,
               ACCELERATOR_FRONTEND_STATUS_DOORBELL);

  EXPECT_EQ(rig.HostReadsStatus(1), ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING);
}

TEST(WhenTheHostResetsTheCard, ItsChannelsAreAsTheyWereAtPowerOn) {
  Rig rig = ACardThatIsUp();
  const Rig fresh(2);
  rig.HostEnables(1);
  rig.HostDisables(1);
  rig.HostWrite(HostsChannel(2, ACCELERATOR_RINGS_CHANNEL_REQUEST_BASE_LOW), 1);
  rig.HostWrite(HostsChannel(2, ACCELERATOR_RINGS_CHANNEL_REQUEST_SLOTS), 8);
  rig.HostEnables(2);
  rig.HostWrite(HostsChannel(2, ACCELERATOR_RINGS_CHANNEL_ABORT), 7);
  rig.CpuWrite(CpusChannel(2, ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE),
               ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_ENABLED);
  rig.FirmwareIsReadyFor(2);
  rig.FirmwareResponds(2, /*tail=*/1);

  rig.HostWrite(ACCELERATOR_RINGS_RESET, ACCELERATOR_RINGS_RESET_CARD);

  // Every register of every channel, on both sides: where there is none,
  // nothing is what both read.
  for (std::uint64_t offset = HostsChannel(1, 0); offset < HostsChannel(3, 0);
       offset += 4) {
    EXPECT_EQ(rig.HostRead(offset), fresh.HostRead(offset)) << "at " << offset;
    EXPECT_EQ(rig.CpuRead(offset), fresh.CpuRead(offset)) << "at " << offset;
  }
  EXPECT_EQ(rig.HostsChannelCount(), 2U);
  EXPECT_THAT(rig.Interrupted(), IsEmpty());
}

TEST(WhenTheFirmwareAcknowledgesADisablingOfTheCardThatNeverWas,
     AChannelItHasNotLetGoOfIsStillReleasing) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostDisables(1);

  rig.CpuWrite(ACCELERATOR_FRONTEND_STATUS,
               ACCELERATOR_FRONTEND_STATUS_DISABLED);

  EXPECT_EQ(rig.HostReadsStatus(1), ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING);
}

TEST(WhenTheHostWritesAChannelsAbort, TheCpuReadsItOnThatChannelAlone) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostEnables(2);

  rig.HostWrite(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_ABORT), 7);

  EXPECT_EQ(rig.CpuRead(CpusChannel(1, ACCELERATOR_FRONTEND_CHANNEL_ABORT)),
            7U);
  EXPECT_EQ(rig.CpuRead(CpusChannel(2, ACCELERATOR_FRONTEND_CHANNEL_ABORT)),
            0U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_ABORT), 0U);
}

TEST(WhenTheHostEnablesAChannelAgain, ItStartsWithEmptyRingsAndNoAbort) {
  Rig rig = ACardThatIsUp();
  rig.HostEnables(1);
  rig.HostWrite(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL), 3);
  rig.CpuWrite(CpusChannel(1, ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD), 2);
  rig.FirmwareResponds(1, /*tail=*/2);
  rig.HostHasRead(1, /*head=*/1);
  rig.HostWrite(HostsChannel(1, ACCELERATOR_RINGS_CHANNEL_ABORT), 7);
  rig.HostDisables(1);
  rig.CpuAcknowledges(1, ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);

  rig.HostEnables(1);

  for (const std::uint32_t within : {
           ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD,
           ACCELERATOR_FRONTEND_CHANNEL_REQUEST_TAIL,
           ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_HEAD,
           ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL,
           ACCELERATOR_FRONTEND_CHANNEL_ABORT,
       }) {
    EXPECT_EQ(rig.CpuRead(CpusChannel(1, within)), 0U) << "at " << within;
  }
}

TEST(WhenTheHostHasRungTheDoorbellsOfSomeChannels,
     OneRegisterTellsTheCpuWhichOfThoseItListensTo) {
  Rig rig(3);
  rig.BringTheCardUp();
  rig.CpuWrite(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE,
               ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DOORBELL);
  for (const std::uint32_t channel : {1U, 3U}) {
    rig.CpuWrite(
        CpusChannel(channel, ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE),
        ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DOORBELL);
  }
  ASSERT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_INTERRUPTING), 0U);

  rig.HostWrite(ACCELERATOR_RINGS_REQUEST_TAIL, 1);
  rig.HostWrite(HostsChannel(2, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL), 1);
  rig.HostWrite(HostsChannel(3, ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL), 1);

  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_INTERRUPTING), 0b1001U);
}

TEST(WhenACardWithChannelsHasNewsOfItsBoot,
     TheHostIsInterruptedOnTheControlChannelsVectorAlone) {
  Rig rig({.boots_from_host = true, .channels = 2});
  rig.HostWrite(ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE,
                ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE);

  rig.CpuWrite(ACCELERATOR_FRONTEND_BOOT_STAGE,
               ACCELERATOR_RINGS_BOOT_STAGE_ROM);

  EXPECT_THAT(rig.Interrupted(), ElementsAre(0));
}

}  // namespace socpuppet
