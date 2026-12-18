#ifndef SOCPUPPET_CORE_PROCESS_BRIDGE_FRAME_H_
#define SOCPUPPET_CORE_PROCESS_BRIDGE_FRAME_H_

#include <cstddef>
#include <cstdint>
#include <format>
#include <optional>
#include <span>
#include <stdexcept>
#include <vector>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/process_bridge_message.h"

namespace socpuppet {

// A process bridge's message laid out as bytes, for a pipe that carries
// bytes (a socket): its frame. Every number is little-endian, so the two
// ends agree whatever machine each runs on.
//
//   offset  bytes  what
//        0      1  kind: 1 a request, 2 a reply, 3 a goodbye, 4 a wire,
//                  5 a mark
//        1      1  command: 0 read, 1 write
//        2      1  status: TLM's response status, a signed number
//        3      1  flags: bit 0 a debugger's (debug transport), or a
//                  reply to one
//        4      4  length: how many bytes a request reads or writes, or,
//                  in a debug reply, how many bytes the target gave
//        8      4  how many bytes of data follow the header
//       12      8  id
//       20      8  address
//       28      4  how many bytes of the link's extensions follow the data
//       32         the data: a write request's bytes, or a read's reply's
//                  then the extensions, which the frame does not read
//
// 💡 The frame says how many bytes follow, whatever the message: a read
// request asks for `length` bytes and carries none, and a reader that does
// not have to know that cannot wait for data that will never come.
class ProcessBridgeFrame {
 public:
  // The frame of `message`.
  static std::vector<std::uint8_t> Of(const ProcessBridgeMessage& message) {
    std::vector<std::uint8_t> frame(kHeaderSize);
    const std::span<std::uint8_t> header{frame};
    header[kKindAt] = NumberOf(message.kind);
    header[kCommandAt] =
        message.command == ProcessBridgeMessage::Command::kWrite ? kWrite
                                                                 : kRead;
    header[kStatusAt] = static_cast<std::uint8_t>(message.status);
    header[kFlagsAt] = message.debug ? kDebug : 0;
    StoreLittleEndian(message.length, header.subspan(kLengthAt));
    StoreLittleEndian(static_cast<std::uint32_t>(message.data.size()),
                      header.subspan(kDataLengthAt));
    StoreLittleEndian(message.id, header.subspan(kIdAt));
    StoreLittleEndian(message.address, header.subspan(kAddressAt));
    StoreLittleEndian(static_cast<std::uint32_t>(message.extensions.size()),
                      header.subspan(kExtensionsLengthAt));
    frame.insert(frame.end(), message.data.begin(), message.data.end());
    frame.insert(frame.end(), message.extensions.begin(),
                 message.extensions.end());
    return frame;
  }

  // Whole messages from frames, given their bytes as they come: a piece of
  // a frame, or several frames, at a time.
  class Reader {
   public:
    void Add(std::span<const std::uint8_t> bytes) {
      unread_.insert(unread_.end(), bytes.begin(), bytes.end());
    }

    // The next message whose frame has come whole, if one has.
    std::optional<ProcessBridgeMessage> Next() {
      if (unread_.size() < kHeaderSize) return std::nullopt;
      const std::span<const std::uint8_t> header{unread_.data(), kHeaderSize};
      const std::uint32_t data_length =
          LoadLittleEndian<std::uint32_t>(header.subspan(kDataLengthAt));
      const std::uint32_t extensions_length =
          LoadLittleEndian<std::uint32_t>(header.subspan(kExtensionsLengthAt));
      RefuseMoreThan(kLargestProcessBridgeTransaction, data_length, "of data");
      RefuseMoreThan(kLargestProcessBridgeExtensions, extensions_length,
                     "of extensions");
      const std::size_t data_end = kHeaderSize + data_length;
      const std::size_t size = data_end + extensions_length;
      if (unread_.size() < size) return std::nullopt;
      ProcessBridgeMessage message{
          .kind = KindNumbered(header[kKindAt]),
          .command = header[kCommandAt] == kWrite
                         ? ProcessBridgeMessage::Command::kWrite
                         : ProcessBridgeMessage::Command::kRead,
          .address =
              LoadLittleEndian<std::uint64_t>(header.subspan(kAddressAt)),
          .length = LoadLittleEndian<std::uint32_t>(header.subspan(kLengthAt)),
          .status = static_cast<std::int8_t>(header[kStatusAt]),
          .id = LoadLittleEndian<std::uint64_t>(header.subspan(kIdAt)),
          .debug = (header[kFlagsAt] & kDebug) != 0,
          .data = {unread_.begin() + kHeaderSize,
                   unread_.begin() + static_cast<std::ptrdiff_t>(data_end)},
          .extensions = {
              unread_.begin() + static_cast<std::ptrdiff_t>(data_end),
              unread_.begin() + static_cast<std::ptrdiff_t>(size)}};
      unread_.erase(unread_.begin(),
                    unread_.begin() + static_cast<std::ptrdiff_t>(size));
      return message;
    }

   private:
    // ⚠️ The far end is another process: a frame that says more follows
    // than may is refused before it is waited for, and the stream cannot be
    // read past it.
    static void RefuseMoreThan(std::uint32_t most, std::uint32_t length,
                               const char* what) {
      if (length <= most) return;
      throw std::runtime_error(std::format(
          "A process bridge's frame says {} bytes {} follow, more than the "
          "{} there may be: the far end is not speaking the same frame, or "
          "is not a process bridge at all.",
          length, what, most));
    }

    // What has come and is not yet a whole message.
    std::vector<std::uint8_t> unread_;
  };

 private:
  // Where each field is, as the table above has it.
  static constexpr std::size_t kKindAt = 0;
  static constexpr std::size_t kCommandAt = 1;
  static constexpr std::size_t kStatusAt = 2;
  static constexpr std::size_t kFlagsAt = 3;
  static constexpr std::size_t kLengthAt = 4;
  static constexpr std::size_t kDataLengthAt = 8;
  static constexpr std::size_t kIdAt = 12;
  static constexpr std::size_t kAddressAt = 20;
  static constexpr std::size_t kExtensionsLengthAt = 28;
  static constexpr std::size_t kHeaderSize = 32;
  // The number a frame gives each kind of message, as the table has it.
  static std::uint8_t NumberOf(ProcessBridgeMessage::Kind kind) {
    switch (kind) {
      case ProcessBridgeMessage::Kind::kRequest:
        return 1;
      case ProcessBridgeMessage::Kind::kReply:
        return 2;
      case ProcessBridgeMessage::Kind::kGoodbye:
        return 3;
      case ProcessBridgeMessage::Kind::kWire:
        return 4;
      case ProcessBridgeMessage::Kind::kMark:
        break;
    }
    return 5;
  }
  static ProcessBridgeMessage::Kind KindNumbered(std::uint8_t number) {
    switch (number) {
      case 1:
        return ProcessBridgeMessage::Kind::kRequest;
      case 2:
        return ProcessBridgeMessage::Kind::kReply;
      case 3:
        return ProcessBridgeMessage::Kind::kGoodbye;
      case 4:
        return ProcessBridgeMessage::Kind::kWire;
      case 5:
        return ProcessBridgeMessage::Kind::kMark;
      default:
        throw std::runtime_error(std::format(
            "A process bridge's frame says its message is of kind {}, and "
            "there is none: the two ends are not speaking the same frame. "
            "Build both from the same socpuppet.",
            number));
    }
  }
  // The numbers a frame gives a command.
  static constexpr std::uint8_t kRead = 0;
  static constexpr std::uint8_t kWrite = 1;
  // The flags' bits.
  static constexpr std::uint8_t kDebug = 1;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PROCESS_BRIDGE_FRAME_H_
