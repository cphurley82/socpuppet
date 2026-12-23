#include "socpuppet/core/scale_up_forwarder_logic.h"

#include <array>
#include <cstdint>
#include <vector>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/regs/scale_up_forwarder.h"

// What a forwarder's logic does when things happen in an order that the
// contract (contracts/scale_up_forwarder_contract.h) cannot bring about at
// will: while a far end is being asked to bring a link up.

namespace {

using socpuppet::ScaleUpForwarderLogic;
using socpuppet::ScaleUpOutcome;

constexpr std::uint32_t kPorts = 3;
constexpr std::uint32_t kNeighbour = 1;
constexpr std::uint32_t kOtherNeighbour = 2;
constexpr std::uint32_t kOwnSerial = 0x5E1A;
constexpr std::uint32_t kNeighboursSerial = 0x5E1B;
constexpr std::uint32_t kFarId = 0x3C;

void Write(ScaleUpForwarderLogic& forwarder, std::uint64_t offset,
           std::uint32_t value) {
  std::array<std::uint8_t, 4> bytes{};
  socpuppet::StoreLittleEndian(value, bytes);
  ASSERT_TRUE(forwarder.WriteRegister(offset, bytes));
}

void HoldDown(ScaleUpForwarderLogic& forwarder, std::uint32_t port) {
  Write(forwarder, SCALE_UP_FORWARDER_PORT_CONTROL + (port * 4),
        SCALE_UP_FORWARDER_PORT_CONTROL_DOWN);
}

// A forwarder that is asking kNeighbour to bring its link up.
ScaleUpForwarderLogic Asking() {
  ScaleUpForwarderLogic forwarder(kPorts);
  forwarder.CardAsksToTrain(kOwnSerial);
  forwarder.TakeTrainingAsked(kNeighbour);
  EXPECT_TRUE(forwarder.StartAsking(kNeighbour));
  return forwarder;
}

TEST(WhenAFarEndSaysYes, TheLinkIsUp) {
  ScaleUpForwarderLogic forwarder = Asking();

  EXPECT_TRUE(forwarder.FarEndSaidYes(kNeighbour, kNeighboursSerial));

  EXPECT_TRUE(forwarder.Up(kNeighbour));
}

TEST(WhenBothEndsAskAtOnce, TheLinkIsUpWhicheverIsAnsweredFirst) {
  ScaleUpForwarderLogic forwarder = Asking();
  forwarder.Train(kNeighbour, kNeighboursSerial);

  EXPECT_TRUE(forwarder.FarEndSaidYes(kNeighbour, kNeighboursSerial));

  EXPECT_TRUE(forwarder.Up(kNeighbour));
}

TEST(WhenTheHostHoldsAPortDownAsItsFarEndSaysYes, TheLinkStaysDown) {
  ScaleUpForwarderLogic forwarder = Asking();
  HoldDown(forwarder, kNeighbour);

  EXPECT_FALSE(forwarder.FarEndSaidYes(kNeighbour, kNeighboursSerial));

  EXPECT_FALSE(forwarder.Up(kNeighbour));
}

TEST(WhenTheFarEndTakesTheLinkDownAsItsYesIsOnItsWay, ItIsAskedAgain) {
  ScaleUpForwarderLogic forwarder = Asking();
  forwarder.FarEndTookTheLinkDown(kNeighbour);

  EXPECT_FALSE(forwarder.FarEndSaidYes(kNeighbour, kNeighboursSerial));

  EXPECT_FALSE(forwarder.Up(kNeighbour));
  EXPECT_TRUE(forwarder.TakeTrainingAsked(kNeighbour));
}

TEST(WhenTheCardIsResetAsAFarEndSaysYes, TheYesIsNotForTheCardThatStartsAgain) {
  ScaleUpForwarderLogic forwarder = Asking();
  forwarder.Reset();
  forwarder.CardAsksToTrain(kOwnSerial);

  EXPECT_FALSE(forwarder.FarEndSaidYes(kNeighbour, kNeighboursSerial));

  EXPECT_FALSE(forwarder.Up(kNeighbour));
}

TEST(WhenTheCardIsReset, TheNeighboursWhoseLinksWereUpAreToBeTold) {
  ScaleUpForwarderLogic forwarder(kPorts);
  forwarder.Train(ScaleUpForwarderLogic::kOwnPort, kOwnSerial);
  forwarder.Train(kOtherNeighbour, kNeighboursSerial);

  EXPECT_EQ(forwarder.Reset(), std::vector{kOtherNeighbour});
}

TEST(WhenAnAccessComesInOnALinkHeldDown, ItIsRefusedThoughTheWayOnIsUp) {
  ScaleUpForwarderLogic forwarder(kPorts);
  forwarder.Train(kNeighbour, kNeighboursSerial);
  forwarder.Train(kOtherNeighbour, kNeighboursSerial);
  Write(forwarder, SCALE_UP_FORWARDER_ROUTE_ID, kFarId);
  Write(forwarder, SCALE_UP_FORWARDER_ROUTE,
        kOtherNeighbour | SCALE_UP_FORWARDER_ROUTE_VALID);
  HoldDown(forwarder, kNeighbour);

  const auto way = forwarder.WayFor(kNeighbour, kFarId, /*forwards=*/0);

  EXPECT_EQ(way.outcome, ScaleUpOutcome::kLinkDown);
  EXPECT_EQ(way.port, kNeighbour);
}

}  // namespace
