#ifndef TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_
#define TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/error_ending_the_run.h"
#include "tests/cpp/support/process_bridge_rigs.h"
#include "tests/cpp/support/process_bridge_scene.h"
#include "tests/cpp/support/processor_time.h"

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
// free that holds only between processes
// (ProcessBridgeBetweenProcessesContract); in step, in one kernel too.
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

// What a process bridge between two processes must do besides, whatever
// pipe joins them: wait without spinning, notice a far side that has gone,
// hold idle time to the wall, and carry wires between processes. Each is a
// placement of the scene's sides, one process each (ProcessEach, say).
template <typename Placement>
class ProcessBridgeBetweenProcessesContract : public ::testing::Test {};

TYPED_TEST_SUITE_P(ProcessBridgeBetweenProcessesContract);

// A side with nothing to do waits, neither ending its run nor spinning,
// and answers a crossing that comes a second of the wall later. Only
// between processes: in one kernel, a side slow to ask holds up the others
// with it.
// ⚠️ What is measured is the processor time the idle side's process
// takes, not how long the run takes.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             AnIdleSideWaitsWithoutSpinningAndAnswersACrossingASecondLater) {
  constexpr std::chrono::milliseconds kTheFarSideIsSlowToAskFor{1000};
  const std::chrono::nanoseconds before = ProcessorTimeOfThisProcess();

  RunTheScene<TypeParam>(
      {kNoScript, [&](BusDriver& b) {
         std::this_thread::sleep_for(kTheFarSideIsSlowToAskFor);
         EXPECT_EQ(b.Read32(kNextSide + 0x20),
                   socpuppet::LoadLittleEndian<std::uint32_t>(
                       MemoryAt<4>("a", 0x20)));
       }});

  // A side that spun would take about the whole wait; one that waited,
  // almost none.
  EXPECT_LT(ProcessorTimeOfThisProcess() - before,
            kTheFarSideIsSlowToAskFor / 2);
}

// A call waiting on the stack for a reply that is slow to come spins only
// briefly, then sleeps until something comes: a process sharing its core
// gives it back. The far side's script holds its kernel for a second of the
// wall before it can answer. ⚠️ What is measured is the processor time the
// waiting side's process takes, not how long the run takes.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             ACallWaitingForASlowFarSideSleepsRatherThanSpins) {
  constexpr std::chrono::milliseconds kTheFarSideIsSlowToAnswerFor{1000};
  const std::chrono::nanoseconds before = ProcessorTimeOfThisProcess();

  RunTheScene<TypeParam>(
      {[&](BusDriver& a) {
         EXPECT_EQ(a.Read32(kNextSide + 0x20),
                   socpuppet::LoadLittleEndian<std::uint32_t>(
                       MemoryAt<4>("b", 0x20)));
       },
       [&](BusDriver& /*b*/) {
         std::this_thread::sleep_for(kTheFarSideIsSlowToAnswerFor);
       }});

  // A side that spun would take about the whole wait; one that slept,
  // almost none.
  EXPECT_LT(ProcessorTimeOfThisProcess() - before,
            kTheFarSideIsSlowToAnswerFor / 2);
}

// Reads across to the next side until a read fails, as one will once the
// far side has gone: until then, it may answer.
inline tlm::tlm_response_status CrossUntilACrossingFails(BusDriver& side) {
  std::array<std::uint8_t, 4> bytes{};
  tlm::tlm_response_status status = tlm::TLM_OK_RESPONSE;
  while (status == tlm::TLM_OK_RESPONSE) {
    status = side.Read(kNextSide + 0x20, bytes);
  }
  return status;
}

// ⚠️ A far side may end mid-run, its process gone and its pipe closed:
// a crossing to it fails rather than waiting for ever, and the run ends
// with an error that names the bridge. b leaves once a's first crossing has
// written to its memory, and a crosses on without giving its kernel back,
// so a crossing of a's is what finds b gone. 💡 Were b to leave at once, a
// busy machine could have it gone before a's run began, and a's run, not a
// crossing, would find it so: the same error, and no crossing to fail.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             ACrossingToAFarSideThatHasGoneFailsAndTheRunSaysWhichBridge) {
  constexpr std::uint64_t kLeaveAt = 0x30;
  constexpr std::uint32_t kLeave = 0x1EA7'E5;
  tlm::tlm_response_status status = tlm::TLM_OK_RESPONSE;

  const std::string error = ErrorEndingTheRun([&] {
    RunTheScene<TypeParam>({[&](BusDriver& a) {
                              a.Write32(kNextSide + kLeaveAt, kLeave);
                              status = CrossUntilACrossingFails(a);
                            },
                            [&](BusDriver& b) {
                              while (b.Read32(kLeaveAt) != kLeave) {
                                b.WaitFor(sc_core::sc_time(1, sc_core::SC_NS));
                              }
                              std::_Exit(0);
                            }});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
  EXPECT_EQ(status, tlm::TLM_GENERIC_ERROR_RESPONSE);
}

// 🎓 A side with nothing to do waits on its pipes, and a closed socket is
// always readable, so a side that only waited on it would spin for ever:
// one with nothing to do whose far side has gone ends its run with the
// same error.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             AnIdleSideWhoseFarSideHasGoneEndsItsRunSayingWhich) {
  const std::string error = ErrorEndingTheRun([] {
    RunTheScene<TypeParam>(
        {kNoScript, [](BusDriver& /*b*/) { std::_Exit(0); }});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
}

// Has b say goodbye, its script done, then leave two steps of its kernel
// on: its run says goodbye between one step and the next.
inline void SayGoodbyeThenLeave(BusDriver& /*b*/) {
  sc_core::sc_spawn([] {
    sc_core::wait(1, sc_core::SC_NS);
    sc_core::wait(1, sc_core::SC_NS);
    std::_Exit(0);
  });
}

// A far side's goodbye promises it will ask nothing more, not that it will
// answer nothing more: one that leaves with a crossing to it still to come
// has left mid-run too.
TYPED_TEST_P(
    ProcessBridgeBetweenProcessesContract,
    AFarSideThatLeavesAfterItsGoodbyeWithACrossingToItToComeLeftMidRun) {
  tlm::tlm_response_status status = tlm::TLM_OK_RESPONSE;

  const std::string error = ErrorEndingTheRun([&] {
    RunTheScene<TypeParam>(
        {[&](BusDriver& a) { status = CrossUntilACrossingFails(a); },
         SayGoodbyeThenLeave});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
  EXPECT_EQ(status, tlm::TLM_GENERIC_ERROR_RESPONSE);
}

// But one that leaves at once after its goodbye, with nothing to come, has
// not: what it sent before its process ended is heard, as what is written
// to a socket is once the writer has gone.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             AFarSideThatLeavesAtOnceAfterItsGoodbyeHasNotLeftMidRun) {
  const std::string error = ErrorEndingTheRun(
      [] { RunTheScene<TypeParam>({kNoScript, SayGoodbyeThenLeave}); });

  EXPECT_EQ(error, "");
}

// A side whose work waits on something only a far side could bring, once
// that far side has gone, would wait for ever: its run ends saying which.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             ASideLeftWaitingOnAFarSideThatHasGoneEndsSayingWhich) {
  const std::string error = ErrorEndingTheRun([] {
    // Not in a's script: its process is still waiting when the run ends, and
    // SystemC never unwinds a process's stack, so an event there would never
    // be destroyed.
    const sc_core::sc_event never;
    RunTheScene<TypeParam>(
        {[&never](BusDriver& /*a*/) { sc_core::wait(never); },
         SayGoodbyeThenLeave});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
}

// 🎓 Free-running, a side's idle time passes as the wall's does: one whose
// next thing to do is an hour away waits for the wall to get there, or for
// a far side to ask, rather than leaping to it. Else a firmware that sleeps
// from one timer to the next would be hours ahead of its far sides in a
// moment, and past the end of SystemC's time in seconds. a's only thing to
// do is an hour away, and b asks a moment of the wall later, then says
// goodbye. ⚠️ What is checked is a's own clock, not the wall's.
TYPED_TEST_P(
    ProcessBridgeBetweenProcessesContract,
    ASideWhoseNextThingIsAnHourAwayAnswersAFarSideAskingAMomentLaterFirst) {
  const sc_core::sc_time kAnHour{3600, sc_core::SC_SEC};
  constexpr std::chrono::milliseconds kAMoment{100};

  RunTheScene<TypeParam>(
      {[&](BusDriver& /*a*/) {
         sc_core::sc_spawn([&] {
           sc_core::wait(kAnHour);
           ADD_FAILURE() << "a's clock reached its hour before b had asked "
                            "and said goodbye";
         });
       },
       [&](BusDriver& b) {
         std::this_thread::sleep_for(kAMoment);
         EXPECT_EQ(b.Write32(kNextSide + 0x20, 1), tlm::TLM_OK_RESPONSE);
       }});
}

// 🎓 Only idle time is held to the wall: a side whose next thing is due
// within a quantum or just past it, as a busy hart's is, runs at once,
// however far ahead of the wall its clock is. a ticks every quantum, 10 ms,
// and 96 ns, as QBox's busy hart is due again, and writes its clock down
// each time; b is idle until its own 100 ms, then reads a's clock.
// ⚠️ What is checked is a's clock against b's, not the wall.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             ABusySideFasterThanTheWallIsNotHeldToIt) {
  const sc_core::sc_time kQuantum{10, sc_core::SC_MS};
  const sc_core::sc_time kATicks =
      kQuantum + sc_core::sc_time(96, sc_core::SC_NS);
  const sc_core::sc_time kBIsIdleFor{100, sc_core::SC_MS};
  constexpr std::uint64_t kAsClock = 0x30;
  // Ten times b's wait: a held to the wall would be near b's 100 ms, and
  // one that is not is far past it.
  constexpr std::uint32_t kFarAheadInMs = 1000;

  RunTheScene<TypeParam>(
      {[&](BusDriver& a) {
         tlm::tlm_global_quantum::instance().set(kQuantum);
         sc_core::sc_spawn([bus = &a, kATicks] {
           for (;;) {
             sc_core::wait(kATicks);
             bus->Write32(kAsClock,
                          static_cast<std::uint32_t>(
                              sc_core::sc_time_stamp().to_seconds() * 1000));
           }
         });
       },
       [&](BusDriver& b) {
         tlm::tlm_global_quantum::instance().set(kQuantum);
         sc_core::wait(kBIsIdleFor);
         EXPECT_GE(b.Read32(kNextSide + kAsClock), kFarAheadInMs)
             << "a's clock, in ms, when b's idle 100 ms were over";
       }});
}

// 🎓 Idle time is waited out on the wall from when the wait for that
// moment began: what a far side asks meanwhile is answered, and does not
// put off what is due. a's one thing to do is at 300 ms; b asks every
// 20 ms of the wall until it sees a's mark, or has asked a hundred times.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             AnIdleSidesTimerFiresWhileAFarSideKeepsAsking) {
  const sc_core::sc_time kATimer{300, sc_core::SC_MS};
  constexpr std::chrono::milliseconds kBetweenAsks{20};
  constexpr int kAsks = 100;
  constexpr std::uint64_t kMark = 0x40;
  constexpr std::uint32_t kMarked = 0x5EED'5EED;

  RunTheScene<TypeParam>({[&](BusDriver& a) {
                            sc_core::sc_spawn([bus = &a, kATimer] {
                              sc_core::wait(kATimer);
                              bus->Write32(kMark, kMarked);
                            });
                          },
                          [&](BusDriver& b) {
                            bool marked = false;
                            for (int ask = 0; ask < kAsks && !marked; ++ask) {
                              std::this_thread::sleep_for(kBetweenAsks);
                              marked = b.Read32(kNextSide + kMark) == kMarked;
                            }
                            EXPECT_TRUE(marked)
                                << "a's timer had not fired after b's asks";
                          }});
}

// 🎓 A one-bit wire, an interrupt line say, crosses too: free-running, one
// raised or lowered in one process is so in the other before the next
// crossing from it is made there. A wire crosses once it is seen on its
// own side, a delta cycle after it is written; a delta alone could lose
// the race with the script's crossing, so the script lets a moment pass.
// ⚠️ Only between processes: in one kernel, the far side's request is
// answered by the call waiting for it, before the far end's own thread can
// set the wire (models/process_bridge_end.h).
TYPED_TEST_P(
    ProcessBridgeBetweenProcessesContract,
    AWireRaisedOrLoweredInOneProcessIsSoInTheOtherBeforeTheNextCrossing) {
  const sc_core::sc_time a_moment{1, sc_core::SC_NS};
  RunTheScene<TypeParam>(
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

// A far process busy for a while takes a wire's rise and fall together:
// they are still set one after the other there, so the rise is seen, as an
// edge-triggered interrupt needs. The far side's script holds its kernel
// for a while of the wall, so that both come before it looks.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             AWirePulsedWhileTheFarProcessIsBusyIsSeenToRiseThere) {
  constexpr std::chrono::milliseconds kTheFarSideIsBusyFor{200};
  const sc_core::sc_time a_moment{1, sc_core::SC_NS};
  RunTheScene<TypeParam>(
      {[&](BusDriver& a) {
         a.Write32(kWireSetter, 1);
         a.WaitFor(a_moment);
         a.Write32(kWireSetter, 0);
         a.WaitFor(a_moment);
         EXPECT_EQ(a.Read32(kNextSide + kWireReader + WireReader::kRises), 1U);
       },
       [&](BusDriver& /*b*/) {
         std::this_thread::sleep_for(kTheFarSideIsBusyFor);
       }});
}

// ⚠️ In step, a side waits at each step's end for its far sides to reach
// it: one whose far side has gone ends its run saying which, rather than
// waiting for ever.
TYPED_TEST_P(ProcessBridgeBetweenProcessesContract,
             InStepASideWhoseFarSideHasGoneEndsItsRunSayingWhich) {
  const std::string error = ErrorEndingTheRun([] {
    RunTheScene<InStep<TypeParam>>(
        {kNoScript, [](BusDriver& /*b*/) { std::_Exit(0); }});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
  EXPECT_THAT(error, ::testing::HasSubstr("went away mid-run"));
}

// And one whose far side is there but does not reach the step's end, its
// process stuck say, ends its run saying which once it has waited as long
// as it was told to. b's script holds its kernel for a second of the wall,
// and a waits a fifth of one.
TYPED_TEST_P(
    ProcessBridgeBetweenProcessesContract,
    InStepASideWhoseFarSideDoesNotReachTheStepsEndEndsItsRunSayingWhich) {
  constexpr std::chrono::milliseconds kTheFarSideIsStuckFor{1000};
  const std::string error = ErrorEndingTheRun([&] {
    RunTheScene<InStep<TypeParam, /*kFarEndTimeoutMs=*/200>>(
        {kNoScript, [&](BusDriver& /*b*/) {
           std::this_thread::sleep_for(kTheFarSideIsStuckFor);
           std::_Exit(0);
         }});
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`a.to_b`"));
  EXPECT_THAT(error, ::testing::HasSubstr("did not reach the end of"));
}

REGISTER_TYPED_TEST_SUITE_P(
    ProcessBridgeBetweenProcessesContract,
    AnIdleSideWaitsWithoutSpinningAndAnswersACrossingASecondLater,
    ACallWaitingForASlowFarSideSleepsRatherThanSpins,
    ACrossingToAFarSideThatHasGoneFailsAndTheRunSaysWhichBridge,
    AnIdleSideWhoseFarSideHasGoneEndsItsRunSayingWhich,
    AFarSideThatLeavesAfterItsGoodbyeWithACrossingToItToComeLeftMidRun,
    AFarSideThatLeavesAtOnceAfterItsGoodbyeHasNotLeftMidRun,
    ASideLeftWaitingOnAFarSideThatHasGoneEndsSayingWhich,
    ASideWhoseNextThingIsAnHourAwayAnswersAFarSideAskingAMomentLaterFirst,
    ABusySideFasterThanTheWallIsNotHeldToIt,
    AnIdleSidesTimerFiresWhileAFarSideKeepsAsking,
    AWireRaisedOrLoweredInOneProcessIsSoInTheOtherBeforeTheNextCrossing,
    AWirePulsedWhileTheFarProcessIsBusyIsSeenToRiseThere,
    InStepASideWhoseFarSideHasGoneEndsItsRunSayingWhich,
    InStepASideWhoseFarSideDoesNotReachTheStepsEndEndsItsRunSayingWhich);

#endif  // TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_
