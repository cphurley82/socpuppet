#include "socpuppet/core/scale_up_switch_logic.h"

#include <array>
#include <cstdint>
#include <optional>
#include <vector>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/scale_up_switch.h"

namespace socpuppet {

namespace {

constexpr std::uint64_t kWord = 4;

// The switch as the host reaches it.
class Rig {
 public:
  ScaleUpSwitchLogic the_switch{4};

  std::uint32_t Read(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> value{};
    EXPECT_TRUE(the_switch.ReadRegister(offset, value)) << "at " << offset;
    return LoadLittleEndian<std::uint32_t>(value);
  }
  bool Write(std::uint64_t offset, std::uint32_t value) {
    return the_switch.WriteRegister(offset, LittleEndianBytes(value));
  }
  bool Route(std::uint32_t id, std::uint32_t port) {
    Write(SCALE_UP_SWITCH_ROUTE_ID, id);
    return Write(SCALE_UP_SWITCH_ROUTE, port | SCALE_UP_SWITCH_ROUTE_VALID);
  }
};

TEST(ASwitch, SaysHowManyPortsItHas) {
  Rig rig;

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORTS), 4U);
}

TEST(WhenAFarEndTrainsAPort, ItIsUpAndTheHostSeesWhatTheFarEndSaid) {
  Rig rig;

  EXPECT_TRUE(rig.the_switch.Train(2, 0x5EED));

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord)) &
                SCALE_UP_SWITCH_PORT_STATUS_UP,
            SCALE_UP_SWITCH_PORT_STATUS_UP);
  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_FAR_END + (2 * kWord)), 0x5EEDU);
  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_STATUS), 0U);
}

TEST(WhenTheHostHoldsAPortDown, ItsFarEndCannotTrainIt) {
  Rig rig;
  rig.Write(SCALE_UP_SWITCH_PORT_CONTROL + kWord,
            SCALE_UP_SWITCH_PORT_CONTROL_DOWN);

  EXPECT_FALSE(rig.the_switch.Train(1, 7));
  EXPECT_FALSE(rig.the_switch.Up(1));
}

TEST(WhenTheHostHoldsAPortThatIsUpDown, ItGoesDownAndItsFarEndIsToBeToldOnce) {
  Rig rig;
  rig.the_switch.Train(1, 7);

  rig.Write(SCALE_UP_SWITCH_PORT_CONTROL + kWord,
            SCALE_UP_SWITCH_PORT_CONTROL_DOWN);

  EXPECT_FALSE(rig.the_switch.Up(1));
  EXPECT_EQ(rig.the_switch.TakeTakenDown(), std::vector<std::uint32_t>{1});
  EXPECT_TRUE(rig.the_switch.TakeTakenDown().empty());
}

TEST(WhenTheHostLetsAPortItHeldDownUp, ItsFarEndIsToBeToldOnce) {
  Rig rig;
  rig.Write(SCALE_UP_SWITCH_PORT_CONTROL + kWord,
            SCALE_UP_SWITCH_PORT_CONTROL_DOWN);

  rig.Write(SCALE_UP_SWITCH_PORT_CONTROL + kWord, 0);

  EXPECT_EQ(rig.the_switch.TakeLetUp(), std::vector<std::uint32_t>{1});
  EXPECT_TRUE(rig.the_switch.TakeLetUp().empty());
}

TEST(WhenTheHostWritesUpToAPortItNeverHeldDown, NoFarEndIsTold) {
  Rig rig;

  rig.Write(SCALE_UP_SWITCH_PORT_CONTROL + kWord, 0);

  EXPECT_TRUE(rig.the_switch.TakeLetUp().empty());
}

TEST(WhenAPortsLinkComesUp, ItsStatusSaysChangedUntilTheHostClearsIt) {
  Rig rig;

  rig.the_switch.Train(2, 7);

  EXPECT_EQ(
      rig.Read(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord)),
      SCALE_UP_SWITCH_PORT_STATUS_UP | SCALE_UP_SWITCH_PORT_STATUS_CHANGED);
  rig.Write(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord),
            SCALE_UP_SWITCH_PORT_STATUS_CHANGED);
  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord)),
            SCALE_UP_SWITCH_PORT_STATUS_UP);
}

TEST(WhenAPortsLinkGoesDown, ItsStatusSaysChanged) {
  Rig rig;
  rig.the_switch.Train(2, 7);
  rig.Write(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord),
            SCALE_UP_SWITCH_PORT_STATUS_CHANGED);

  rig.Write(SCALE_UP_SWITCH_PORT_CONTROL + (2 * kWord),
            SCALE_UP_SWITCH_PORT_CONTROL_DOWN);

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord)),
            SCALE_UP_SWITCH_PORT_STATUS_CHANGED);
}

TEST(WhenAPortsFarEndTakesTheLinkDown, ThePortIsDownAndChanged) {
  Rig rig;
  rig.the_switch.Train(2, 7);
  rig.Write(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord),
            SCALE_UP_SWITCH_PORT_STATUS_CHANGED);

  rig.the_switch.FarEndTookTheLinkDown(2);

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_STATUS + (2 * kWord)),
            SCALE_UP_SWITCH_PORT_STATUS_CHANGED);
}

TEST(WhenTheHostWritesARoute, AnAccessForItsIdGoesOutOfItsPort) {
  Rig rig;

  ASSERT_TRUE(rig.Route(0x123, 3));

  EXPECT_EQ(rig.the_switch.RouteTo(0x123), 3U);
}

TEST(WhenTheHostWritesARoute, ItReadsBack) {
  Rig rig;

  rig.Route(0x123, 3);

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_ROUTE), 3U | SCALE_UP_SWITCH_ROUTE_VALID);
}

TEST(WhenTheHostWritesARoute, AnotherIdStillHasNoRoute) {
  Rig rig;

  rig.Route(0x123, 3);

  EXPECT_EQ(rig.the_switch.RouteTo(0x124), std::nullopt);
}

TEST(WhenTheHostWritesARouteToAPortTheSwitchHasNot, ItIsRefused) {
  Rig rig;

  EXPECT_FALSE(rig.Route(1, rig.the_switch.Ports()));
  EXPECT_EQ(rig.the_switch.RouteTo(1), std::nullopt);
}

TEST(WhenTheHostMarksTheFabricReady, ItReadsAsReady) {
  Rig rig;

  rig.Write(SCALE_UP_SWITCH_READY, SCALE_UP_SWITCH_READY_READY);

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_READY), SCALE_UP_SWITCH_READY_READY);
}

TEST(WhenTheHostEnablesTheInterruptsOfPortsTheSwitchHasNot,
     OnlyThoseItHasReadBackAsEnabled) {
  Rig rig;

  rig.Write(SCALE_UP_SWITCH_INTERRUPT_ENABLE, 0xFFFF'FFFF);

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_INTERRUPT_ENABLE), 0b1111U);
}

TEST(WhenTheHostReadsAPortsRegisterTheSwitchHasNot, ItIsRefused) {
  Rig rig;
  std::array<std::uint8_t, 4> value{};

  EXPECT_FALSE(rig.the_switch.ReadRegister(
      SCALE_UP_SWITCH_PORT_STATUS + (rig.the_switch.Ports() * kWord), value));
}

}  // namespace

TEST(WhenTheSwitchHasPassedAccessesOnFromAPort,
     ItsCountersSayHowManyOfEachKindAndHowManyBytes) {
  Rig rig;

  rig.the_switch.Count(2, ScaleUpAccess::kRead, 16);
  rig.the_switch.Count(2, ScaleUpAccess::kWrite, 8);
  rig.the_switch.Count(2, ScaleUpAccess::kWrite, 8);
  rig.the_switch.Count(2, ScaleUpAccess::kAtomic, 4);

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_READS + (2 * kWord)), 1U);
  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_WRITES + (2 * kWord)), 2U);
  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_ATOMICS + (2 * kWord)), 1U);
  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_BYTES + (2 * kWord)), 36U);
}

TEST(WhenTheSwitchHasPassedAccessesOnFromAPort, NoOtherPortsCountersMove) {
  Rig rig;

  rig.the_switch.Count(2, ScaleUpAccess::kRead, 16);

  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_READS + kWord), 0U);
  EXPECT_EQ(rig.Read(SCALE_UP_SWITCH_PORT_BYTES + kWord), 0U);
}

}  // namespace socpuppet
