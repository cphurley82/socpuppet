#ifndef SOCPUPPET_CORE_SOCKET_PIPE_H_
#define SOCPUPPET_CORE_SOCKET_PIPE_H_

#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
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
  explicit SocketPipe(int socket) : socket_(socket) {}
  ~SocketPipe() override { ::close(socket_); }

  SocketPipe(const SocketPipe&) = delete;
  SocketPipe& operator=(const SocketPipe&) = delete;

  void Send(const ProcessBridgeMessage& message) override {
    const std::vector<std::uint8_t> frame = ProcessBridgeFrame::Of(message);
    std::span<const std::uint8_t> left{frame};
    while (!left.empty()) {
      const ssize_t sent = ::send(socket_, left.data(), left.size(), 0);
      if (sent < 0 && errno == EINTR) continue;
      if (sent < 0) {
        throw std::runtime_error(
            std::string("cannot send to the far end of a process bridge: ") +
            std::strerror(errno));
      }
      left = left.subspan(static_cast<std::size_t>(sent));
    }
  }

  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    for (;;) {
      const ssize_t got =
          ::recv(socket_, incoming_.data(), incoming_.size(), MSG_DONTWAIT);
      if (got < 0 && errno == EINTR) continue;
      if (got == 0) far_end_has_gone_ = true;
      if (got <= 0) break;
      reader_.Add(std::span{incoming_}.first(static_cast<std::size_t>(got)));
    }
    std::vector<ProcessBridgeMessage> whole;
    while (std::optional<ProcessBridgeMessage> message = reader_.Next()) {
      whole.push_back(*std::move(message));
    }
    return whole;
  }

  bool FarEndHasGone() const override { return far_end_has_gone_; }

 private:
  int socket_;
  // Where each read puts what has come.
  std::array<std::uint8_t, 64 * 1024> incoming_;
  ProcessBridgeFrame::Reader reader_;
  bool far_end_has_gone_ = false;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SOCKET_PIPE_H_
