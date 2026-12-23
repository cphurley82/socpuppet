#include "socpuppet/core/process_bridge_frame.h"

#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <stdexcept>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include "socpuppet/core/process_bridge_message.h"

namespace {

using socpuppet::ProcessBridgeFrame;
using Message = socpuppet::ProcessBridgeMessage;

Message ReadRequest(std::uint32_t length) {
  return {
      .kind = Message::Kind::kRequest,
      .command = Message::Command::kRead,
      .address = 0x8000'0040,
      .length = length,
      .id = 7,
      .data = {},
  };
}

Message WriteRequest(std::vector<std::uint8_t> data) {
  return {
      .kind = Message::Kind::kRequest,
      .command = Message::Command::kWrite,
      .address = 0x1'0000'0010,
      .length = static_cast<std::uint32_t>(data.size()),
      .id = 1,
      .data = std::move(data),
  };
}

Message Reply(std::vector<std::uint8_t> data) {
  return {
      .kind = Message::Kind::kReply,
      .status = 1,
      .id = 7,
      .data = std::move(data),
  };
}

// Frames each message, hands a reader the bytes one at a time, and gives
// back every whole message it gives.
std::vector<Message> ReadBackOneByteAtATime(const std::vector<Message>& sent) {
  ProcessBridgeFrame::Reader reader;
  std::vector<Message> read;
  for (const Message& message : sent) {
    for (const std::uint8_t byte : ProcessBridgeFrame::Of(message)) {
      reader.Add(std::span{&byte, 1});
      while (std::optional<Message> whole = reader.Next()) {
        read.push_back(*whole);
      }
    }
  }
  return read;
}

TEST(AProcessBridgeFrame, ARequestToReadCarriesNoData) {
  EXPECT_EQ(ProcessBridgeFrame::Of(ReadRequest(8)).size(),
            ProcessBridgeFrame::Of(ReadRequest(1)).size());
}

TEST(AProcessBridgeFrame, AReadsReplyCarriesExactlyTheBytesAsked) {
  const std::vector<std::uint8_t> asked{1, 2, 3, 4, 5, 6, 7, 8};
  EXPECT_EQ(ProcessBridgeFrame::Of(Reply(asked)).size(),
            ProcessBridgeFrame::Of(Reply({})).size() + asked.size());
}

// 🎓 A socket hands over what has come, which may be part of a message or
// several. Each message is followed by another, so a reader that waited
// for data a message does not carry would take the next one's bytes for it:
// the spike's first framing hung on a read request that way.
TEST(AProcessBridgeFrameReaderGivenTheBytesOneAtATime,
     GivesBackEachMessageWholeInOrder) {
  const std::vector<Message> sent{
      WriteRequest({0xDE, 0xAD, 0xBE, 0xEF}),
      // A write's reply, which carries no data.
      {.kind = Message::Kind::kReply, .status = -4, .id = 1, .data = {}},
      ReadRequest(8),
      Reply({1, 2, 3, 4, 5, 6, 7, 8}),
      // A debugger's read, and its reply: how many bytes the far target
      // gave, and they.
      {
          .kind = Message::Kind::kRequest,
          .command = Message::Command::kRead,
          .address = 0x40,
          .length = 4,
          .id = 2,
          .debug = true,
          .data = {},
      },
      {
          .kind = Message::Kind::kReply,
          .length = 2,
          .id = 2,
          .debug = true,
          .data = {9, 8, 0, 0},
      },
      // The far end's wire 3 raised: its level, one byte.
      {.kind = Message::Kind::kWire, .address = 3, .data = {1}},
      // A request whose link has its own say: bytes the frame carries
      // whole and does not read.
      {
          .kind = Message::Kind::kRequest,
          .command = Message::Command::kRead,
          .address = 0x40,
          .length = 4,
          .id = 3,
          .data = {},
          .extensions = {7, 0, 2, 0xBE, 0xEF},
      },
      // In step, the far end's fifth mark.
      {.kind = Message::Kind::kMark, .id = 5, .data = {}},
      {.kind = Message::Kind::kGoodbye, .data = {}},
  };
  EXPECT_EQ(ReadBackOneByteAtATime(sent), sent);
}

// ⚠️ The far end is another process, and its frames are not trusted to be
// small: a frame that says more data follows than the largest transaction
// is refused as soon as its header has come, before the data is waited for.
TEST(AProcessBridgeFrameReaderGivenAHeaderSayingTooMuchFollows,
     RefusesItWithoutWaitingForTheData) {
  constexpr std::size_t kTooMuch =
      socpuppet::kLargestProcessBridgeTransaction + 1;
  const std::vector<std::uint8_t> frame =
      ProcessBridgeFrame::Of(WriteRequest(std::vector<std::uint8_t>(kTooMuch)));
  const std::size_t header_only = frame.size() - kTooMuch;
  ProcessBridgeFrame::Reader reader;
  reader.Add(std::span{frame}.first(header_only));

  EXPECT_THROW(reader.Next(), std::runtime_error);
}

TEST(AProcessBridgeFrameReaderGivenAHeaderSayingTooManyExtensionBytesFollow,
     RefusesItWithoutWaitingForThem) {
  Message read = ReadRequest(4);
  read.extensions.resize(socpuppet::kLargestProcessBridgeExtensions + 1);
  const std::vector<std::uint8_t> frame = ProcessBridgeFrame::Of(read);
  const std::size_t header_only = frame.size() - read.extensions.size();
  ProcessBridgeFrame::Reader reader;
  reader.Add(std::span{frame}.first(header_only));

  EXPECT_THROW(reader.Next(), std::runtime_error);
}

}  // namespace
