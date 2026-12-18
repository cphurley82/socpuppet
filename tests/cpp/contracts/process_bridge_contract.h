#ifndef TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_
#define TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_

#include <algorithm>
#include <array>
#include <cstdint>
#include <memory>
#include <vector>

#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/process_bridge_scene.h"

// What every process bridge must do, whatever pipe joins its two ends.
//
// 🎓 A process bridge is a connection whose two ends are in two processes,
// each with a SystemC kernel of its own: a transaction made at one end's
// `target` is made at the other end's `initiator`, and its answer comes
// back. The ends talk through a pipe. The contract is run over every kind
// of pipe there is, so that a board's two SoCs look the same to their
// models whether they are joined in one kernel or across two processes.
//
// The scene (tests/cpp/support/process_bridge_scene.h) is two or more
// sides, each a bus with a memory and a window onto the next side:
//
//   a.driver ─▶ a.bus ─┬─ kMemoryBase ─▶ a.memory
//                      └─ kNextSide ──▶ a's end ══ pipe ══ b's end ─▶ b.bus
//
// To hold a kind of pipe to this contract, write a rig for it
// (tests/cpp/support/process_bridge_rigs.h has the two there are) and
//   INSTANTIATE_TYPED_TEST_SUITE_P(Mine, ProcessBridgeContract,
//                                  ::testing::Types<MyRig>);
// A process standing for a second hart on a side, made in that side's
// script. It waits until MakeReady(), then runs at the next delta, if the
// kernel gets that far.
class SecondHart {
 public:
  SecondHart() {
    sc_core::sc_spawn([state = state_] {
      sc_core::wait(state->ready);
      state->ran = true;
    });
    // Lets it run as far as its wait, so that it is waiting when told.
    sc_core::wait(sc_core::SC_ZERO_TIME);
  }

  void MakeReady() { state_->ready.notify(sc_core::SC_ZERO_TIME); }
  bool Ran() const { return state_->ran; }

 private:
  // Shared with the process, which may outlive this.
  struct State {
    sc_core::sc_event ready;
    bool ran = false;
  };
  std::shared_ptr<State> state_ = std::make_shared<State>();
};

template <typename Rig>
class ProcessBridgeContract : public ::testing::Test {
 protected:
  // Runs a scene with a side for each script, until every script is done.
  void Run(const std::vector<Script>& scripts) { RunTheScene<Rig>(scripts); }

  // Enough crossings that the sides' requests are sure to meet in flight.
  static constexpr std::uint32_t kCrossings = Rig::kCrossings;

  // A script that crosses to the next side `times` times, each time
  // writing a number there and reading it back, and expects each to come
  // back as it was written.
  static Script CrossToTheNext(std::uint32_t times) {
    return [times](BusDriver& bus) {
      constexpr std::uint64_t kOffset = 0x40;
      std::uint32_t came_back = 0;
      for (std::uint32_t number = 0; number < times; ++number) {
        bus.Write32(kNextSide + kOffset, number);
        if (bus.Read32(kNextSide + kOffset) == number) ++came_back;
      }
      EXPECT_EQ(came_back, times);
    };
  }
};

TYPED_TEST_SUITE_P(ProcessBridgeContract);

TYPED_TEST_P(ProcessBridgeContract,
             AWriteIsMadeOnTheFarEndAtTheSameOffsetWithItsData) {
  constexpr std::uint64_t kOffset = 0x24;
  constexpr std::array<std::uint8_t, 4> kWritten{0xC0, 0xFF, 0xEE, 0x42};
  // The far side's own bytes on either side of the write, and the write's
  // in the middle: so it reached the far side's memory, at its offset.
  std::array<std::uint8_t, 12> expected = MemoryAt<12>("b", kOffset - 4);
  std::ranges::copy(kWritten, expected.begin() + 4);
  this->Run({[&](BusDriver& a) {
               a.Write(kNextSide + kOffset, kWritten);
               std::array<std::uint8_t, 12> around{};
               a.Read(kNextSide + kOffset - 4, around);
               EXPECT_EQ(around, expected);
             },
             kNoScript});
}

TYPED_TEST_P(ProcessBridgeContract, AReadComesBackWithTheFarEndsBytes) {
  constexpr std::uint64_t kOffset = 0x30;
  this->Run({[&](BusDriver& a) {
               std::array<std::uint8_t, 8> bytes{};
               a.Read(kNextSide + kOffset, bytes);
               EXPECT_EQ(bytes, (MemoryAt<8>("b", kOffset)));
             },
             kNoScript});
}

TYPED_TEST_P(ProcessBridgeContract, TheFarEndsResponseStatusComesBackAsItWas) {
  this->Run({[&](BusDriver& a) {
               std::array<std::uint8_t, 4> bytes{};
               EXPECT_EQ(a.Read(kNextSide + kNothingOnTheFarBus, bytes),
                         tlm::TLM_ADDRESS_ERROR_RESPONSE);
             },
             kNoScript});
}

// 🎓 While one side waits for its reply, the far side's own request comes
// to it, and must be answered while it waits, at once running free or at
// the step's end in step: the far side is waiting too.
// And each side's replies are its own: every number it writes comes back.
TYPED_TEST_P(ProcessBridgeContract,
             TwoSidesCrossingToEachOtherAtOnceBothFinish) {
  this->Run({this->CrossToTheNext(this->kCrossings),
             this->CrossToTheNext(this->kCrossings)});
}

TYPED_TEST_P(ProcessBridgeContract,
             ThreeSidesInARingEachCrossingToTheNextAllFinish) {
  this->Run({this->CrossToTheNext(this->kCrossings),
             this->CrossToTheNext(this->kCrossings),
             this->CrossToTheNext(this->kCrossings)});
}

TYPED_TEST_P(ProcessBridgeContract,
             ASideWhoseScriptIsDoneGoesOnAnsweringAFarSideStillCrossing) {
  this->Run({this->CrossToTheNext(1), this->CrossToTheNext(this->kCrossings)});
}

// 🚧 A far memory offers direct memory access (DMI), but a pointer into
// another process's memory means nothing here: until memory is shared
// between processes, a crossing neither offers DMI nor grants it.
TYPED_TEST_P(ProcessBridgeContract,
             ACrossingNeitherOffersNorGrantsDirectMemory) {
  this->Run({[&](BusDriver& a) {
               a.Read32(kNextSide + 0x10);
               EXPECT_FALSE(a.DirectMemoryWasOffered());
               EXPECT_FALSE(a.RequestDirectMemory(kNextSide + 0x10).Granted());
             },
             kNoScript});
}

// 🎓 A link's transactions may say more than an address and bytes: a PCIe
// configuration access says which function it is for. A bridge standing in
// for the link carries what the link says it may, as bytes.
TYPED_TEST_P(ProcessBridgeContract,
             AnExtensionTheLinkCarriesCrossesWithItsValue) {
  this->Run({[&](BusDriver& a) {
               Spam spam{0xC0FF'EE42};
               std::array<std::uint8_t, 4> echoed{};

               a.ReadShaped(kNextSide + kSpamEcho, echoed,
                            [&](tlm::tlm_generic_payload& read) {
                              read.set_extension(&spam);
                            });

               EXPECT_EQ(socpuppet::LoadLittleEndian<std::uint32_t>(echoed),
                         spam.value);
             },
             kNoScript});
}

// ⚠️ A pipe holds only so much: a socket's buffer is a few hundred KiB.
// Two sides each sending the other more than that at once must not each
// wait for the other to make room, nor mix their bytes up.
TYPED_TEST_P(ProcessBridgeContract,
             TwoSidesEachWritingTheOtherMoreThanAPipeHoldsAtOnceBothLandWhole) {
  // More than once, so that the two sides' writes overlap though their
  // processes start at slightly different times.
  constexpr std::size_t kTimes = 4;
  const auto write_the_next_side_whole = [](BusDriver& side) {
    std::vector<std::uint8_t> bytes(kMemorySize);
    for (std::size_t time = 0; time < kTimes; ++time) {
      for (std::size_t i = 0; i < bytes.size(); ++i) {
        bytes[i] = static_cast<std::uint8_t>(i * 13 + time);
      }
      ASSERT_EQ(side.Write(kNextSide, bytes), tlm::TLM_OK_RESPONSE);
    }
    std::vector<std::uint8_t> back(kMemorySize);
    ASSERT_EQ(side.Read(kNextSide, back), tlm::TLM_OK_RESPONSE);
    EXPECT_EQ(back, bytes);
  };
  this->Run({write_the_next_side_whole, write_the_next_side_whole});
}

// 🎓 Debug transport is how a debugger looks: in no simulated time and with
// no side effects. It crosses too, so a debugger here sees the far side.
TYPED_TEST_P(ProcessBridgeContract, ADebugReadComesBackWithTheFarEndsBytes) {
  constexpr std::uint64_t kOffset = 0x30;
  this->Run({[&](BusDriver& a) {
               std::array<std::uint8_t, 8> bytes{};
               EXPECT_EQ(a.DebugRead(kNextSide + kOffset, bytes), bytes.size());
               EXPECT_EQ(bytes, (MemoryAt<8>("b", kOffset)));
             },
             kNoScript});
}

TYPED_TEST_P(ProcessBridgeContract, ADebugWriteIsMadeOnTheFarEnd) {
  constexpr std::uint64_t kOffset = 0x30;
  const std::array<std::uint8_t, 4> written{0xDE, 0xAD, 0xBE, 0xEF};
  this->Run({[&](BusDriver& a) {
               EXPECT_EQ(a.DebugWrite(kNextSide + kOffset, written),
                         written.size());
               std::array<std::uint8_t, 4> bytes{};
               a.Read(kNextSide + kOffset, bytes);
               EXPECT_EQ(bytes, written);
             },
             kNoScript});
}

// A debug access says how many bytes the target gave: none, where the far
// bus has nothing.
TYPED_TEST_P(ProcessBridgeContract,
             ADebugReadOfNothingOnTheFarBusTransfersNoBytes) {
  this->Run({[&](BusDriver& a) {
               std::array<std::uint8_t, 4> bytes{};
               EXPECT_EQ(a.DebugRead(kNextSide + kNothingOnTheFarBus, bytes),
                         0U);
             },
             kNoScript});
}

REGISTER_TYPED_TEST_SUITE_P(
    ProcessBridgeContract, AWriteIsMadeOnTheFarEndAtTheSameOffsetWithItsData,
    AReadComesBackWithTheFarEndsBytes, TheFarEndsResponseStatusComesBackAsItWas,
    TwoSidesCrossingToEachOtherAtOnceBothFinish,
    ThreeSidesInARingEachCrossingToTheNextAllFinish,
    ASideWhoseScriptIsDoneGoesOnAnsweringAFarSideStillCrossing,
    ACrossingNeitherOffersNorGrantsDirectMemory,
    AnExtensionTheLinkCarriesCrossesWithItsValue,
    TwoSidesEachWritingTheOtherMoreThanAPipeHoldsAtOnceBothLandWhole,
    ADebugReadComesBackWithTheFarEndsBytes, ADebugWriteIsMadeOnTheFarEnd,
    ADebugReadOfNothingOnTheFarBusTransfersNoBytes);

// What a process bridge running free must do besides: a run's two sides'
// clocks are their own.
template <typename Rig>
class ProcessBridgeRunningFreeContract : public ProcessBridgeContract<Rig> {};

TYPED_TEST_SUITE_P(ProcessBridgeRunningFreeContract);

// 🎓 Running free, each process keeps its own clock: a crossing is made
// and answered between one moment of the side that made it and the next.
TYPED_TEST_P(ProcessBridgeRunningFreeContract,
             ACrossingTakesNoSimulatedTimeOnTheSideThatMadeIt) {
  this->Run({[&](BusDriver& a) {
               const sc_core::sc_time before = sc_core::sc_time_stamp();
               a.Read32(kNextSide + 0x10);
               EXPECT_EQ(sc_core::sc_time_stamp(), before);
             },
             kNoScript});
}

TYPED_TEST_P(ProcessBridgeRunningFreeContract,
             NothingElseOnTheSideThatMadeACrossingRunsWhileItWaits) {
  this->Run({[&](BusDriver& a) {
               SecondHart second_hart;
               second_hart.MakeReady();
               a.Read32(kNextSide + 0x10);
               EXPECT_FALSE(second_hart.Ran());
               // Once this side lets time go on, it does run. A delta would
               // not do: within one, which of the two runs first is not
               // fixed.
               sc_core::wait(sc_core::sc_time(1, sc_core::SC_NS));
               EXPECT_TRUE(second_hart.Ran());
             },
             kNoScript});
}

REGISTER_TYPED_TEST_SUITE_P(
    ProcessBridgeRunningFreeContract,
    ACrossingTakesNoSimulatedTimeOnTheSideThatMadeIt,
    NothingElseOnTheSideThatMadeACrossingRunsWhileItWaits);

// What a process bridge in step must do besides (models/run_in_step.h).
// 🎓 In step, every side runs to the end of a step before any goes past
// it, and what crosses during a step is answered at its end, so a run
// repeats exactly.
template <typename Rig>
class ProcessBridgeInStepContract : public ProcessBridgeContract<Rig> {};

TYPED_TEST_SUITE_P(ProcessBridgeInStepContract);

TYPED_TEST_P(ProcessBridgeInStepContract,
             ACrossingIsAnsweredAtTheEndOfTheStepItWasMadeIn) {
  this->Run({[&](BusDriver& a) {
               a.WaitFor(kSceneStep / 4);
               a.Read32(kNextSide + 0x10);
               EXPECT_EQ(sc_core::sc_time_stamp(), kSceneStep);
             },
             kNoScript});
}

TYPED_TEST_P(ProcessBridgeInStepContract,
             TheRestOfTheSideThatMadeACrossingRunsWhileItWaits) {
  this->Run({[&](BusDriver& a) {
               SecondHart second_hart;
               second_hart.MakeReady();
               a.Read32(kNextSide + 0x10);
               EXPECT_TRUE(second_hart.Ran());
             },
             kNoScript});
}

// 🎓 A wire crosses in step as a request does, held to the step's end and
// done there in the order it came: one raised or lowered during a step is
// so on the far side before a crossing made after it in that step. Running
// free that holds only between processes (process_bridge_test.cpp); in
// step, in one kernel too.
TYPED_TEST_P(ProcessBridgeInStepContract,
             AWireRaisedOrLoweredInAStepIsSoOnTheFarSideBeforeALaterCrossing) {
  const sc_core::sc_time a_moment{1, sc_core::SC_NS};
  this->Run(
      {[&](BusDriver& a) {
         a.Write32(kWireSetter, 1);
         a.WaitFor(a_moment);
         EXPECT_EQ(a.Read32(kNextSide + kWireReader + WireReader::kLevel), 1U);
         a.Write32(kWireSetter, 0);
         a.WaitFor(a_moment);
         EXPECT_EQ(a.Read32(kNextSide + kWireReader + WireReader::kLevel), 0U);
       },
       kNoScript});
}

REGISTER_TYPED_TEST_SUITE_P(
    ProcessBridgeInStepContract,
    ACrossingIsAnsweredAtTheEndOfTheStepItWasMadeIn,
    TheRestOfTheSideThatMadeACrossingRunsWhileItWaits,
    AWireRaisedOrLoweredInAStepIsSoOnTheFarSideBeforeALaterCrossing);

#endif  // TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_
