#ifndef SOCPUPPET_CORE_SOCKET_PIPE_H_
#define SOCPUPPET_CORE_SOCKET_PIPE_H_

#include <fcntl.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <format>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "socpuppet/core/process_bridge_frame.h"
#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"

namespace socpuppet {

// A pipe between two processes on this machine: a local stream socket
// (a socket in the file system, or one of a pair), each message sent as
// its frame (core/process_bridge_frame.h). It is read without waiting, by
// whoever looks: no thread of its own reads it.
class SocketPipe final : public ProcessBridgePipe {
 public:
  // Takes `socket`, connected to the far end's, and closes it when done.
  explicit SocketPipe(int socket) : socket_(socket) {
    // ⚠️ The socket itself is told never to wait, not each send and read:
    // macOS waits for room in a send given MSG_DONTWAIT, where Linux does
    // not, and two ends each waiting there for the other to read wait for
    // ever.
    // The flags are an int to fcntl(), and unsigned as the bits they are.
    const int flags = ::fcntl(socket_, F_GETFL);
    if (flags < 0 || ::fcntl(socket_, F_SETFL,
                             static_cast<int>(static_cast<unsigned>(flags) |
                                              unsigned{O_NONBLOCK})) < 0) {
      throw std::runtime_error(std::format(
          "The socket of a process bridge, descriptor {}, cannot be used: "
          "{}. Give the bridge's end a connected local socket that is open "
          "in this process.",
          socket_, std::strerror(errno)));
    }
#ifdef SO_NOSIGPIPE
    // macOS has no MSG_NOSIGNAL: a send to a far end that has gone says so
    // with EPIPE, not a signal that ends this process.
    const int on = 1;
    ::setsockopt(socket_, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof(on));
#endif
  }
  ~SocketPipe() override { ::close(socket_); }

  SocketPipe(const SocketPipe&) = delete;
  SocketPipe& operator=(const SocketPipe&) = delete;

  // ⚠️ A socket holds only so much, and the far end may be sending too: a
  // send that would wait for room reads what has come meanwhile, so that
  // the far end's own send can finish and it can read this one.
  void Send(const ProcessBridgeMessage& message) override {
    const std::vector<std::uint8_t> frame = ProcessBridgeFrame::Of(message);
    std::span<const std::uint8_t> left{frame};
    // A far end that has gone hears nothing more.
    while (!left.empty() && !gone_) {
      const ssize_t sent = ::send(socket_, left.data(), left.size(), kNoSignal);
      if (sent >= 0) {
        left = left.subspan(static_cast<std::size_t>(sent));
      } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
        ReadWhatHasCome();
        read_while_sending_ = true;
        if (!gone_) WaitForRoomOrWhatComes();
      } else if (errno == EPIPE || errno == ECONNRESET) {
        // ECONNRESET if the far end left with what was sent to it unread:
        // Linux marks this end so, and the next send says it.
        gone_ = true;
      } else if (errno != EINTR) {
        throw std::runtime_error(
            std::string("cannot send to the far end of a process bridge: ") +
            std::strerror(errno));
      }
    }
  }

  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    ReadWhatHasCome();
    read_while_sending_ = false;
    std::vector<ProcessBridgeMessage> whole;
    while (std::optional<ProcessBridgeMessage> message = reader_.Next()) {
      whole.push_back(*std::move(message));
    }
    return whole;
  }

  std::optional<int> Descriptor() const override { return socket_; }

  // The socket, but for what a send read meanwhile and nobody has taken:
  // that is in this pipe already, and the socket no longer shows it.
  std::optional<int> ReadableIfAnythingHasCome() const override {
    if (read_while_sending_) return std::nullopt;
    return socket_;
  }

  bool FarEndHasGone() const override { return gone_; }

 private:
  // Reads what has come into the frame reader, without waiting: the
  // socket never waits.
  void ReadWhatHasCome() {
    for (;;) {
      const ssize_t got =
          ::recv(socket_, incoming_.data(), incoming_.size(), 0);
      if (got < 0 && errno == EINTR) continue;
      // The far end closed its end, or its process ended: ECONNRESET if it
      // left with what was sent to it unread.
      if (got == 0 || (got < 0 && errno == ECONNRESET)) gone_ = true;
      if (got <= 0) return;
      const auto read = static_cast<std::size_t>(got);
      reader_.Add(std::span{incoming_}.first(read));
      // 💡 A read that did not fill its room took all there was: another
      // would be a call to the system to be told so, for each message
      // that comes. What comes from now on the socket shows, the far
      // end's leaving too, and the next look reads it.
      if (read < incoming_.size()) return;
    }
  }

  void WaitForRoomOrWhatComes() const {
    pollfd socket{.fd = socket_, .events = POLLIN | POLLOUT, .revents = 0};
    if (::poll(&socket, 1, -1) < 0 && errno != EINTR) {
      throw std::runtime_error(
          std::string("cannot wait on the far end of a process bridge: ") +
          std::strerror(errno));
    }
  }

  // A send to a far end that has gone says so with EPIPE, rather than a
  // signal that ends this process; macOS, without MSG_NOSIGNAL, is told so
  // in the constructor.
#ifdef MSG_NOSIGNAL
  static constexpr int kNoSignal = MSG_NOSIGNAL;
#else
  static constexpr int kNoSignal = 0;
#endif

  int socket_;
  bool gone_ = false;
  // Whether a send read what had come, since it was last taken.
  bool read_while_sending_ = false;
  // Where each read puts what has come.
  std::array<std::uint8_t, std::size_t{64} * 1024> incoming_;
  ProcessBridgeFrame::Reader reader_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SOCKET_PIPE_H_
