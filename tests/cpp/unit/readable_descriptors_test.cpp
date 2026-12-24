#include "socpuppet/core/readable_descriptors.h"

#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <cstdint>
#include <span>
#include <stdexcept>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

// 🎓 A process with a hundred process bridges asks, between any two
// moments of its simulation, whether anything has come through any of
// their sockets, and nearly always nothing has. These are the two ways of
// asking the system that in one call, held to the same answers: by a list
// of every descriptor each time (poll, on any system), and by a list the
// system keeps (epoll, on Linux), whose answer costs by how many are
// readable and not by how many are watched.

namespace {

using ::testing::IsEmpty;
using ::testing::UnorderedElementsAre;

// A local socket's two ends, both in this process: `watched` for the
// descriptors under test, and `far` for the test to write to.
struct TwoEnds {
  TwoEnds() {
    std::array<int, 2> ends{};
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, ends.data()) != 0) {
      throw std::runtime_error("no pair of sockets");
    }
    watched = ends[0];
    far = ends[1];
  }
  ~TwoEnds() {
    ::close(watched);
    if (far >= 0) ::close(far);
  }
  void SomethingComes() const {
    const std::uint8_t byte = 0;
    ASSERT_EQ(::send(far, &byte, 1, 0), 1);
  }
  void IsRead() const {
    std::uint8_t byte = 0;
    ASSERT_EQ(::recv(watched, &byte, 1, 0), 1);
  }
  void FarEndGoes() {
    ::close(far);
    far = -1;
  }
  int watched;
  int far;
};

std::vector<int> Readable(auto& descriptors) {
  const std::span<const int> readable = descriptors.Readable();
  return {readable.begin(), readable.end()};
}

// Whether a wait on what `descriptors` gives to wait on would end at once:
// poll() finds one of them readable now.
bool AWaitWouldEndAtOnce(const auto& descriptors) {
  std::vector<pollfd> waited_on;
  for (const int descriptor : descriptors.ToWaitOn()) {
    waited_on.push_back({.fd = descriptor, .events = POLLIN, .revents = 0});
  }
  return ::poll(waited_on.data(), static_cast<nfds_t>(waited_on.size()), 0) > 0;
}

template <typename Descriptors>
class ReadableDescriptorsContract : public ::testing::Test {};

#ifdef __linux__
using EveryWay = ::testing::Types<socpuppet::PolledDescriptors,
                                  socpuppet::EpolledDescriptors>;
#else
using EveryWay = ::testing::Types<socpuppet::PolledDescriptors>;
#endif
TYPED_TEST_SUITE(ReadableDescriptorsContract, EveryWay);

TYPED_TEST(ReadableDescriptorsContract, WithNoneWatchedNoneIsReadable) {
  TypeParam descriptors;

  EXPECT_THAT(Readable(descriptors), IsEmpty());
}

TYPED_TEST(ReadableDescriptorsContract, OneNothingHasComeToIsNotReadable) {
  const TwoEnds socket;
  TypeParam descriptors;
  descriptors.Watch(socket.watched);

  EXPECT_THAT(Readable(descriptors), IsEmpty());
}

TYPED_TEST(ReadableDescriptorsContract,
           TheOnesSomethingHasComeToAreReadableAndNoOthers) {
  const TwoEnds first;
  const TwoEnds second;
  const TwoEnds third;
  TypeParam descriptors;
  descriptors.Watch(first.watched);
  descriptors.Watch(second.watched);
  descriptors.Watch(third.watched);
  first.SomethingComes();
  third.SomethingComes();

  EXPECT_THAT(Readable(descriptors),
              UnorderedElementsAre(first.watched, third.watched));
}

TYPED_TEST(ReadableDescriptorsContract, OneStaysReadableUntilWhatCameIsRead) {
  const TwoEnds socket;
  TypeParam descriptors;
  descriptors.Watch(socket.watched);
  socket.SomethingComes();

  EXPECT_THAT(Readable(descriptors), UnorderedElementsAre(socket.watched));
  EXPECT_THAT(Readable(descriptors), UnorderedElementsAre(socket.watched));
  socket.IsRead();
  EXPECT_THAT(Readable(descriptors), IsEmpty());
}

// ⚠️ A far end that has gone is something to look at, and stays so: a read
// is how its pipe finds out.
TYPED_TEST(ReadableDescriptorsContract, OneWhoseFarEndHasGoneIsReadable) {
  TwoEnds socket;
  TypeParam descriptors;
  descriptors.Watch(socket.watched);
  socket.FarEndGoes();

  EXPECT_THAT(Readable(descriptors), UnorderedElementsAre(socket.watched));
}

TYPED_TEST(ReadableDescriptorsContract, OneWatchedTwiceIsGivenOnce) {
  const TwoEnds socket;
  TypeParam descriptors;
  descriptors.Watch(socket.watched);
  descriptors.Watch(socket.watched);
  socket.SomethingComes();

  EXPECT_THAT(Readable(descriptors), UnorderedElementsAre(socket.watched));
}

// 🎓 A process with nothing to do sleeps until something comes through one
// of its pipes: it hands the system what these give to wait on.
TYPED_TEST(ReadableDescriptorsContract, WithNoneWatchedThereIsNothingToWaitOn) {
  const TypeParam descriptors;

  EXPECT_THAT(descriptors.ToWaitOn(), IsEmpty());
}

TYPED_TEST(ReadableDescriptorsContract,
           AWaitOnWhatItGivesEndsOnlyWhileAWatchedOneIsReadable) {
  const TwoEnds first;
  const TwoEnds second;
  TypeParam descriptors;
  descriptors.Watch(first.watched);
  descriptors.Watch(second.watched);

  EXPECT_FALSE(AWaitWouldEndAtOnce(descriptors));
  second.SomethingComes();
  EXPECT_TRUE(AWaitWouldEndAtOnce(descriptors));
  second.IsRead();
  EXPECT_FALSE(AWaitWouldEndAtOnce(descriptors));
}

// ⚠️ A far end that has gone is readable for ever, and a wait on it would
// end at once every time: its descriptor is forgotten.
TYPED_TEST(ReadableDescriptorsContract,
           OneForgottenIsNeitherReadableNorWaitedOn) {
  TwoEnds gone;
  const TwoEnds other;
  TypeParam descriptors;
  descriptors.Watch(gone.watched);
  descriptors.Watch(other.watched);
  gone.FarEndGoes();

  descriptors.Forget(gone.watched);

  EXPECT_THAT(Readable(descriptors), IsEmpty());
  EXPECT_FALSE(AWaitWouldEndAtOnce(descriptors));
}

TYPED_TEST(ReadableDescriptorsContract, ForgettingOneLeavesTheOthersWatched) {
  const TwoEnds forgotten;
  const TwoEnds other;
  TypeParam descriptors;
  descriptors.Watch(forgotten.watched);
  descriptors.Watch(other.watched);
  other.SomethingComes();

  descriptors.Forget(forgotten.watched);

  EXPECT_THAT(Readable(descriptors), UnorderedElementsAre(other.watched));
  EXPECT_TRUE(AWaitWouldEndAtOnce(descriptors));
}

TYPED_TEST(ReadableDescriptorsContract,
           WithEveryOneForgottenThereIsNothingToWaitOn) {
  const TwoEnds socket;
  TypeParam descriptors;
  descriptors.Watch(socket.watched);

  descriptors.Forget(socket.watched);

  EXPECT_THAT(descriptors.ToWaitOn(), IsEmpty());
}

TYPED_TEST(ReadableDescriptorsContract,
           ForgettingOneThatIsNotWatchedChangesNothing) {
  const TwoEnds watched;
  const TwoEnds never_watched;
  TypeParam descriptors;
  descriptors.Watch(watched.watched);
  watched.SomethingComes();

  descriptors.Forget(never_watched.watched);

  EXPECT_THAT(Readable(descriptors), UnorderedElementsAre(watched.watched));
  EXPECT_TRUE(AWaitWouldEndAtOnce(descriptors));
}

TYPED_TEST(ReadableDescriptorsContract, ADescriptorThatIsNotOpenIsRefused) {
  constexpr int kNeverOpened = 1'000'000;
  TypeParam descriptors;

  EXPECT_THROW(descriptors.Watch(kNeverOpened), std::runtime_error);
}

#ifdef __linux__
// 🎓 What the system's own list is for: a wait on a hundred sockets costs
// the system a hundred to set up and to take down again, and a wait on the
// list costs one.
TEST(DescriptorsWatchedByEpoll, AreWaitedOnByOneDescriptorHoweverManyTheyAre) {
  const TwoEnds first;
  const TwoEnds second;
  const TwoEnds third;
  socpuppet::EpolledDescriptors descriptors;
  descriptors.Watch(first.watched);
  descriptors.Watch(second.watched);
  descriptors.Watch(third.watched);

  EXPECT_EQ(descriptors.ToWaitOn().size(), 1U);
}
#endif

}  // namespace
