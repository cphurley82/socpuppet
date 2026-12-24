#include "socpuppet/core/silkit_hellos.h"

#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

// 🎓 The two ends of a pipe carried by SIL Kit say hello before either
// sends anything else, since SIL Kit drops what is published to an end that
// is not yet known to be listening. A hello says whether its end has heard
// the other's. Nothing here needs SIL Kit: what an end says is noted in a
// list, and the far end's hellos are handed to it by the test.

namespace {

using socpuppet::SilKitHellos;
using ::testing::ElementsAre;
using ::testing::IsEmpty;

// What a hello says: whether its end has heard the far end.
constexpr bool kHeard = true;
constexpr bool kNotHeard = false;

// An end's hellos, and what it has said, in order.
struct AnEnd {
  std::vector<bool> said;
  SilKitHellos hellos{[this](bool heard) { said.push_back(heard); }};
};

// An end that has said its first hello, and what it has said since.
struct AnEndThatIsListening : AnEnd {
  AnEndThatIsListening() {
    hellos.Listening();
    said.clear();
  }
};

TEST(WhenAnEndStartsListening, ItSaysHelloHavingHeardNothing) {
  AnEnd end;

  end.hellos.Listening();

  EXPECT_THAT(end.said, ElementsAre(kNotHeard));
}

// ⚠️ SIL Kit's thread can hear the far end before the thread that makes the
// pipe has said this end's first hello. A far end that listens late gets
// the last hello alone: one that said nothing was heard would leave it
// waiting for good, since this end, once heard, answers no more.
TEST(WhenTheFarEndsHelloCameBeforeAnEndStartsListening,
     ItsFirstHelloSaysItWasHeard) {
  AnEnd end;
  end.hellos.Came(kNotHeard);
  end.said.clear();

  end.hellos.Listening();

  EXPECT_THAT(end.said, ElementsAre(kHeard));
}

// The same, a moment later: the far end's hello comes, and is answered,
// while this end is saying its first.
TEST(WhenTheFarEndsHelloComesWhileAnEndSaysItsFirst,
     TheLastHelloSaidSaysItWasHeard) {
  std::vector<bool> said;
  SilKitHellos* its_hellos = nullptr;
  bool the_far_ends_has_come = false;
  SilKitHellos hellos{[&](bool heard) {
    if (!std::exchange(the_far_ends_has_come, true)) {
      its_hellos->Came(kNotHeard);
    }
    said.push_back(heard);
  }};
  its_hellos = &hellos;

  hellos.Listening();

  EXPECT_EQ(said.back(), kHeard);
}

TEST(WhenTheFarEndsFirstHelloComes, ItIsAnsweredWithOneThatSaysItWasHeard) {
  AnEndThatIsListening end;

  end.hellos.Came(kNotHeard);

  EXPECT_THAT(end.said, ElementsAre(kHeard));
}

// The far end may have heard this end already: this end's answer is how
// it learns that this end has heard it too.
TEST(WhenTheFarEndsFirstHelloSaysItHasHeardThisEnd, ItIsAnsweredAllTheSame) {
  AnEndThatIsListening end;

  end.hellos.Came(kHeard);

  EXPECT_THAT(end.said, ElementsAre(kHeard));
}

TEST(WhenTheFarEndSaysAgainThatItHasNotHeardThisEnd, ItIsAnsweredAgain) {
  AnEndThatIsListening end;
  end.hellos.Came(kNotHeard);
  end.said.clear();

  end.hellos.Came(kNotHeard);

  EXPECT_THAT(end.said, ElementsAre(kHeard));
}

// Or the two ends would answer each other for ever.
TEST(WhenALaterHelloSaysTheFarEndHasHeardThisEnd, NothingMoreIsSaid) {
  AnEndThatIsListening end;
  end.hellos.Came(kNotHeard);
  end.said.clear();

  end.hellos.Came(kHeard);

  EXPECT_THAT(end.said, IsEmpty());
}

TEST(WhenAHelloComes, TheEndIsToldWhetherTheFarEndHasHeardIt) {
  AnEndThatIsListening end;

  EXPECT_FALSE(end.hellos.Came(kNotHeard));
  EXPECT_TRUE(end.hellos.Came(kHeard));
}

}  // namespace
