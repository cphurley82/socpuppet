#include "socpuppet/core/socket_pipe.h"

#include <poll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

namespace {

using socpuppet::ProcessBridgeFrame;
using socpuppet::ProcessBridgeMessage;
using socpuppet::SocketPipe;

// A local socket's two ends, both in this process: the first for a pipe
// under test, which closes it, and the second the far end's, as a plain
// descriptor for the test to write to and read.
struct TwoEnds {
  TwoEnds() {
    std::array<int, 2> ends{};
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, ends.data()) != 0) {
      throw std::runtime_error("no pair of sockets");
    }
    here = ends[0];
    far = ends[1];
  }
  ~TwoEnds() { ::close(far); }
  int here;
  int far;
};

bool IsReadable(int descriptor) {
  pollfd asked{.fd = descriptor, .events = POLLIN, .revents = 0};
  return ::poll(&asked, 1, 0) == 1;
}

// The far end sends `message`, whole.
void SendFrom(int far, const ProcessBridgeMessage& message) {
  const std::vector<std::uint8_t> frame = ProcessBridgeFrame::Of(message);
  ASSERT_EQ(::send(far, frame.data(), frame.size(), 0),
            static_cast<ssize_t>(frame.size()));
}

ProcessBridgeMessage AWriteOf(std::size_t bytes) {
  return {
      .kind = ProcessBridgeMessage::Kind::kRequest,
      .command = ProcessBridgeMessage::Command::kWrite,
      .length = static_cast<std::uint32_t>(bytes),
      .id = 1,
      .data = std::vector<std::uint8_t>(bytes, 0x5a),
  };
}

// 🎓 A process with a hundred bridges looks at a hundred pipes between two
// moments, and nearly always finds nothing in any. One question to the
// system about every descriptor at once (poll) is far cheaper than a read
// of each, if a descriptor that is not readable is a promise that its
// pipe has nothing.
TEST(ASocketPipe, SaysByItsDescriptorWhetherAnythingHasCome) {
  TwoEnds ends;
  SocketPipe pipe{ends.here};

  // No descriptor is -1: a pipe that names none fails the next line.
  const int says = pipe.ReadableIfAnythingHasCome().value_or(-1);
  ASSERT_EQ(says, ends.here);
  EXPECT_FALSE(IsReadable(says));

  SendFrom(ends.far, AWriteOf(4));
  EXPECT_TRUE(IsReadable(says));
  EXPECT_EQ(pipe.TakeWhatHasCome().size(), 1U);
  EXPECT_FALSE(IsReadable(says));
}

// ⚠️ A send that would wait for room reads what has come meanwhile, so
// that two ends sending at once cannot wedge. What it read is the pipe's
// now and no longer on the socket: until it is taken, the descriptor
// cannot say whether anything has come, and the pipe says so.
TEST(ASocketPipeWhoseSendReadWhatHadCome, IsToBeAskedItselfUntilItIsTaken) {
  TwoEnds ends;
  // Less room than the write below needs, whatever this system's default.
  const int room = 64 * 1024;
  ::setsockopt(ends.here, SOL_SOCKET, SO_SNDBUF, &room, sizeof(room));
  SocketPipe pipe{ends.here};
  SendFrom(ends.far, AWriteOf(4));
  // The far end reads nothing until this end has read what it sent, which
  // this end does only once its own send has filled the socket.
  std::thread far_end{[&] {
    int unread = 1;
    while (unread != 0) ::ioctl(ends.here, FIONREAD, &unread);
    std::array<std::uint8_t, std::size_t{64} * 1024> read{};
    while (::recv(ends.far, read.data(), read.size(), 0) > 0) {
    }
  }};

  pipe.Send(AWriteOf(socpuppet::kLargestProcessBridgeTransaction));

  EXPECT_FALSE(IsReadable(ends.here));
  EXPECT_EQ(pipe.ReadableIfAnythingHasCome(), std::nullopt);
  EXPECT_EQ(pipe.TakeWhatHasCome().size(), 1U);
  EXPECT_EQ(pipe.ReadableIfAnythingHasCome(), ends.here);
  ::shutdown(ends.here, SHUT_WR);
  far_end.join();
}

// 🎓 A far process that ends has often just sent its last message, a
// goodbye say. That message is not lost with it, and the pipe says the far
// end has gone no later than the look that finds nothing more.
TEST(ASocketPipeWhoseFarEndSentAMessageAndLeft,
     GivesTheMessageAndSaysTheFarEndHasGoneOnceALookFindsNothingMore) {
  TwoEnds ends;
  SocketPipe pipe{ends.here};
  SendFrom(ends.far, AWriteOf(4));
  ::shutdown(ends.far, SHUT_RDWR);

  const std::vector<ProcessBridgeMessage> first_look = pipe.TakeWhatHasCome();
  const std::vector<ProcessBridgeMessage> next_look = pipe.TakeWhatHasCome();

  EXPECT_EQ(first_look.size(), 1U);
  EXPECT_TRUE(next_look.empty());
  EXPECT_TRUE(pipe.FarEndHasGone());
}

// 🎓 A process bridge's end is given its socket as a number, from Python
// say: one that is no open descriptor is refused where the pipe is made,
// by its number, not found out at the first send.
TEST(ASocketPipeGivenANumberThatIsNoOpenDescriptor, IsRefusedByThatNumber) {
  constexpr int kNeverOpened = 1'000'000;
  std::string error;

  try {
    const SocketPipe pipe{kNeverOpened};
  } catch (const std::runtime_error& refused) {
    error = refused.what();
  }

  EXPECT_THAT(error, ::testing::HasSubstr("descriptor 1000000"));
  EXPECT_THAT(error, ::testing::HasSubstr("open in this process"));
}

}  // namespace
