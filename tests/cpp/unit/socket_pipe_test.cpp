#include "socpuppet/core/socket_pipe.h"

#include <stdexcept>
#include <string>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

namespace {

using socpuppet::SocketPipe;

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
