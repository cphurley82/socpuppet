#include "socpuppet/core/spin_before_sleeping.h"

#include <cstdint>
#include <memory>

#include <gtest/gtest.h>

// 🎓 A call that waits for a reply from another process may spin a little
// first, looking again and again, since a reply often comes within
// microseconds and going to sleep and being woken costs more than that. It
// pays while the process that answers has a core of its own. Where there
// are more processes than cores it does the opposite: the one that spins
// holds the core its answer needs. So a process learns from its own spins
// which of the two it is in, and from whether the system has been taking
// its core for other programs: its preemptions. Nothing here takes time: a
// wait is one question, a spin one answer, and the preemptions a number
// the test gives.

namespace {

using socpuppet::PreemptionsOfThisThread;
using socpuppet::SpinBeforeSleeping;

// What becomes of a wait that spins: its reply comes while it spins, or
// the spin runs out and the wait has to sleep for it.
constexpr bool kTheReplyCameMeanwhile = true;
constexpr bool kItHadToSleep = false;

// On a machine whose cores are wanted: the process has been preempted
// again whenever it is asked, so every spin in vain counts.
SpinBeforeSleeping OneWhoseCoreIsWanted() {
  return SpinBeforeSleeping(
      [preemptions = std::int64_t{0}]() mutable { return ++preemptions; });
}

// One whose core is wanted, and whose next spin in vain would stop it
// spinning.
SpinBeforeSleeping OneSpinInVainShortOfStopping() {
  SpinBeforeSleeping spin = OneWhoseCoreIsWanted();
  for (int wait = 0; wait < SpinBeforeSleeping::kInVainBeforeResting - 1;
       ++wait) {
    spin.ShouldSpin();
    spin.Spun(kItHadToSleep);
  }
  return spin;
}

// One whose spins have just been in vain as often as it takes to stop.
SpinBeforeSleeping OneThatHasStoppedSpinning() {
  SpinBeforeSleeping spin = OneSpinInVainShortOfStopping();
  spin.ShouldSpin();
  spin.Spun(kItHadToSleep);
  return spin;
}

// One that stopped spinning and has rested since: its next wait spins.
SpinBeforeSleeping OneThatHasRested() {
  SpinBeforeSleeping spin = OneThatHasStoppedSpinning();
  for (int wait = 0; wait < SpinBeforeSleeping::kRest; ++wait) {
    spin.ShouldSpin();
  }
  return spin;
}

TEST(AProcessThatHasNotWaitedYet, SpinsBeforeItSleeps) {
  SpinBeforeSleeping spin = OneWhoseCoreIsWanted();

  EXPECT_TRUE(spin.ShouldSpin());
}

// A spin that brought no reply has cost the processor the spin and the
// sleep as well. One says little, as the far end may have been busy;
// several running say the far end is not getting a core.
TEST(WhenSpinningHasBroughtNoReplySeveralTimesRunningWhileTheCoreIsWanted,
     TheNextWaitSleepsAtOnce) {
  SpinBeforeSleeping spin = OneWhoseCoreIsWanted();

  for (int wait = 0; wait < SpinBeforeSleeping::kInVainBeforeResting; ++wait) {
    EXPECT_TRUE(spin.ShouldSpin()) << "wait " << wait;
    spin.Spun(kItHadToSleep);
  }

  EXPECT_FALSE(spin.ShouldSpin());
}

TEST(WhenASpinBringsItsReplyAmongOnesThatDoNot, TheOnesBeforeItNoLongerCount) {
  SpinBeforeSleeping spin = OneSpinInVainShortOfStopping();

  spin.ShouldSpin();
  spin.Spun(kTheReplyCameMeanwhile);
  spin.ShouldSpin();
  spin.Spun(kItHadToSleep);

  EXPECT_TRUE(spin.ShouldSpin());
}

// A process that has stopped spinning would never learn that the cores
// are free again: after a rest it spins once more, to see.
TEST(WhenAProcessHasSleptAtOnceForARest, ItsNextWaitSpinsAgain) {
  SpinBeforeSleeping spin = OneThatHasStoppedSpinning();

  for (int wait = 0; wait < SpinBeforeSleeping::kRest; ++wait) {
    EXPECT_FALSE(spin.ShouldSpin()) << "wait " << wait;
  }

  EXPECT_TRUE(spin.ShouldSpin());
}

TEST(WhenTheSpinTriedAfterARestBringsNoReply, TheProcessRestsAsLongAgain) {
  SpinBeforeSleeping spin = OneThatHasRested();
  spin.ShouldSpin();

  spin.Spun(kItHadToSleep);

  for (int wait = 0; wait < SpinBeforeSleeping::kRest; ++wait) {
    EXPECT_FALSE(spin.ShouldSpin()) << "wait " << wait;
  }
  EXPECT_TRUE(spin.ShouldSpin());
}

TEST(WhenTheSpinTriedAfterARestBringsItsReply, OneSpinInVainDoesNotStopIt) {
  SpinBeforeSleeping spin = OneThatHasRested();
  spin.ShouldSpin();

  spin.Spun(kTheReplyCameMeanwhile);
  spin.ShouldSpin();
  spin.Spun(kItHadToSleep);

  EXPECT_TRUE(spin.ShouldSpin());
}

// 🎓 A spin also ends with no reply when the process that answers is busy
// with work of its own, on a machine with cores to spare. That spin held
// nobody up, and the next reply may well come in a moment: a process that
// stopped spinning then would pay a sleep for each.
TEST(WhenSpinsBringNoReplyAndTheProcessHasNotBeenPreempted,
     ItsWaitsGoOnSpinning) {
  // As a process's count stands when its bridges begin: it has been
  // preempted before, while it started, and not since.
  SpinBeforeSleeping spin([] { return std::int64_t{7}; });

  for (int wait = 0; wait < 10 * SpinBeforeSleeping::kInVainBeforeResting;
       ++wait) {
    EXPECT_TRUE(spin.ShouldSpin()) << "wait " << wait;
    spin.Spun(kItHadToSleep);
  }
}

// One preemption is enough to say the cores are wanted: the system does
// not take a core from a process every time another waits for one.
TEST(WhenAProcessIsPreemptedOnceAndItsNextSpinsBringNoReply,
     TheNextWaitSleepsAtOnce) {
  const auto preemptions = std::make_shared<std::int64_t>(0);
  SpinBeforeSleeping spin([preemptions] { return *preemptions; });
  ++*preemptions;

  for (int wait = 0; wait < SpinBeforeSleeping::kInVainBeforeResting; ++wait) {
    spin.ShouldSpin();
    spin.Spun(kItHadToSleep);
  }

  EXPECT_FALSE(spin.ShouldSpin());
}

// One preemption says the machine's cores were wanted a moment ago, and
// not that they are for ever: only the few spins in vain that follow it
// count.
TEST(WhenTheSpinsInVainThatFollowAPreemptionHaveEachBeenFollowedByAReply,
     LaterSpinsInVainNoLongerCount) {
  const auto preemptions = std::make_shared<std::int64_t>(0);
  SpinBeforeSleeping spin([preemptions] { return *preemptions; });
  ++*preemptions;
  for (int wait = 0; wait < SpinBeforeSleeping::kBlamedOnAPreemption; ++wait) {
    spin.ShouldSpin();
    spin.Spun(kItHadToSleep);
    spin.ShouldSpin();
    spin.Spun(kTheReplyCameMeanwhile);
  }

  for (int wait = 0; wait < SpinBeforeSleeping::kInVainBeforeResting; ++wait) {
    spin.ShouldSpin();
    spin.Spun(kItHadToSleep);
  }

  EXPECT_TRUE(spin.ShouldSpin());
}

// A spin in vain that is put down to a busy answerer says the cores were
// not wanted then, so the ones before it that were put down to a
// preemption are forgotten, as they are when a reply comes.
TEST(WhenASpinInVainWithNoPreemptionBehindItComesBetweenOnesThatCount,
     TheOnesBeforeItNoLongerCount) {
  const auto preemptions = std::make_shared<std::int64_t>(0);
  SpinBeforeSleeping spin([preemptions] { return *preemptions; });
  const auto spins_in_vain = [&spin] {
    spin.ShouldSpin();
    spin.Spun(kItHadToSleep);
  };
  // The first preemption's spins are used up, and the last of them have
  // left the process one that counts short of stopping.
  ++*preemptions;
  const int short_of_stopping = SpinBeforeSleeping::kInVainBeforeResting - 1;
  for (int wait = short_of_stopping;
       wait < SpinBeforeSleeping::kBlamedOnAPreemption; ++wait) {
    spins_in_vain();
    spin.ShouldSpin();
    spin.Spun(kTheReplyCameMeanwhile);
  }
  for (int wait = 0; wait < short_of_stopping; ++wait) spins_in_vain();

  spins_in_vain();
  ++*preemptions;
  spins_in_vain();

  EXPECT_TRUE(spin.ShouldSpin());
}

TEST(ThePreemptionsOfThisThread, AreCountedAndNeverFewerThanBefore) {
  const std::int64_t before = PreemptionsOfThisThread();

  EXPECT_GE(before, 0);
  EXPECT_GE(PreemptionsOfThisThread(), before);
}

}  // namespace
