#ifndef SPIKES_BLADE_SOCKET_WIRE_H_
#define SPIKES_BLADE_SOCKET_WIRE_H_

#include <sched.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <span>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "spikes/blade/wire.h"

// The wire of our own: a local domain socket between two processes on
// one machine (a file in the file system that two processes open, as a
// pipe in both directions), and a thread that reads it, or none: then
// the thread that waits reads it, and a process is one thread.
namespace blade {

// Holds the calling thread to one core, if `core` is not negative.
inline void PinThisThread(int core) {
  if (core < 0) return;
  cpu_set_t cores;
  CPU_ZERO(&cores);
  CPU_SET(static_cast<std::size_t>(core), &cores);
  ::sched_setaffinity(0, sizeof(cores), &cores);
}

// Holds the calling thread, and the threads it makes from now on, to
// these cores.
inline void PinThisThreadTo(const std::vector<int>& some) {
  cpu_set_t cores;
  CPU_ZERO(&cores);
  for (const int core : some) CPU_SET(static_cast<std::size_t>(core), &cores);
  ::sched_setaffinity(0, sizeof(cores), &cores);
}

// The cores this process may use, in order.
inline std::vector<int> AllowedCores() {
  cpu_set_t cores;
  CPU_ZERO(&cores);
  std::vector<int> allowed;
  if (::sched_getaffinity(0, sizeof(cores), &cores) != 0) return allowed;
  for (int core = 0; core < CPU_SETSIZE; ++core) {
    if (CPU_ISSET(static_cast<std::size_t>(core), &cores)) {
      allowed.push_back(core);
    }
  }
  return allowed;
}

class SocketWire final : public Wire {
 public:
  // How the reading thread waits for the next message: asleep in read(),
  // which the kernel wakes, or spinning on a read that does not wait,
  // which costs a core and saves the wake-up.
  // Or both: spinning while messages keep coming, and asleep once none
  // has for 100 µs.
  // Or no thread at all (kPolled): whoever waits for the wire reads it,
  // with ReadWhatHasCome, so the process needs no core but its kernel's.
  enum class Reading { kSleeps, kSpins, kSpinsThenSleeps, kPolled };

  // The end that waits for the other at `path`, in two halves, so that
  // a process can listen for one neighbour before it calls another.
  static int Bind(const std::string& path) {
    const int listener = ::socket(AF_UNIX, SOCK_STREAM, 0);
    const sockaddr_un address = AddressOf(path);
    ::unlink(path.c_str());
    if (::bind(listener, reinterpret_cast<const sockaddr*>(&address),
               sizeof(address)) != 0 ||
        ::listen(listener, 1) != 0) {
      throw std::runtime_error("cannot listen at " + path + ": " +
                               std::strerror(errno));
    }
    return listener;
  }
  static std::unique_ptr<SocketWire> Accept(int listener,
                                            const std::string& path,
                                            Reading reading) {
    const int connection = ::accept(listener, nullptr, nullptr);
    ::close(listener);
    ::unlink(path.c_str());
    return std::unique_ptr<SocketWire>(new SocketWire(connection, reading));
  }

  // The end that finds the other at `path`, trying for ten seconds.
  static std::unique_ptr<SocketWire> Connect(const std::string& path,
                                             Reading reading) {
    const sockaddr_un address = AddressOf(path);
    for (int attempt = 0; attempt < 1000; ++attempt) {
      const int connection = ::socket(AF_UNIX, SOCK_STREAM, 0);
      if (::connect(connection, reinterpret_cast<const sockaddr*>(&address),
                    sizeof(address)) == 0) {
        return std::unique_ptr<SocketWire>(new SocketWire(connection, reading));
      }
      ::close(connection);
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    throw std::runtime_error("nobody listening at " + path);
  }

  ~SocketWire() override {
    stopping_ = true;
    ::shutdown(socket_, SHUT_RDWR);
    if (reader_.joinable()) reader_.join();
    ::close(socket_);
  }

  // Starts reading. Call once OnMessage has been said.
  // `core`, if not negative, is the one core the reading thread may use.
  // A polled wire has no thread to start.
  void Start(int core = -1) {
    if (reading_ == Reading::kPolled) return;
    reader_ = std::thread([this, core] {
      PinThisThread(core);
      Read();
    });
  }

  void Send(const Header& header, std::span<const std::uint8_t> data) override {
    const std::lock_guard lock(sending_);
    WriteAll(&header, sizeof(header));
    if (!data.empty()) WriteAll(data.data(), data.size());
  }

  int Descriptor() const override {
    return reading_ == Reading::kPolled ? socket_ : -1;
  }

  // Polled: reads whatever the socket holds, a piece of a message or
  // several, and hands on each message as it becomes whole. Never waits.
  void ReadWhatHasCome() override {
    if (reading_ != Reading::kPolled || far_end_gone_) return;
    for (;;) {
      std::uint8_t* at = nullptr;
      std::size_t wanted = 0;
      if (header_got_ < sizeof(Header)) {
        at = reinterpret_cast<std::uint8_t*>(&partial_.header) + header_got_;
        wanted = sizeof(Header) - header_got_;
      } else {
        at = partial_.data.data() + data_got_;
        wanted = partial_.data.size() - data_got_;
      }
      if (wanted > 0) {
        const ssize_t got = ::recv(socket_, at, wanted, MSG_DONTWAIT);
        if (got == 0) {
          far_end_gone_ = true;
          if (!stopping_) {
            Delivered(Message{.header = {.kind = Kind::kBye, .status = 1},
                              .data = {}});
          }
          return;
        }
        if (got < 0) return;  // Nothing more yet (or EINTR: next time).
        if (header_got_ < sizeof(Header)) {
          header_got_ += static_cast<std::size_t>(got);
          if (header_got_ < sizeof(Header)) continue;
          partial_.data.resize(DataLength(partial_.header));
          data_got_ = 0;
        } else {
          data_got_ += static_cast<std::size_t>(got);
        }
      }
      if (header_got_ == sizeof(Header) && data_got_ == partial_.data.size()) {
        Delivered(std::move(partial_));
        partial_ = Message{};
        header_got_ = 0;
        data_got_ = 0;
      }
    }
  }

 private:
  SocketWire(int socket, Reading reading) : socket_(socket), reading_(reading) {
    if (socket_ < 0) throw std::runtime_error("no socket");
  }

  static sockaddr_un AddressOf(const std::string& path) {
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    if (path.size() >= sizeof(address.sun_path)) {
      throw std::runtime_error("socket path too long: " + path);
    }
    std::memcpy(address.sun_path, path.c_str(), path.size() + 1);
    return address;
  }

  void WriteAll(const void* bytes, std::size_t size) {
    const auto* at = static_cast<const std::uint8_t*>(bytes);
    // Polled, a send must not wait: the far end may be sending too, and
    // only this thread reads what it sends, so read while the socket is
    // full or both ends wait for ever.
    const int flags =
        MSG_NOSIGNAL | (reading_ == Reading::kPolled ? MSG_DONTWAIT : 0);
    while (size > 0) {
      const ssize_t written = ::send(socket_, at, size, flags);
      if (written < 0) {
        if (errno == EINTR) continue;
        if (errno == EAGAIN) {  // The far end is behind: try again.
          ReadWhatHasCome();
          continue;
        }
        return;  // The far end has gone; what it would have said is lost.
      }
      at += written;
      size -= static_cast<std::size_t>(written);
    }
  }

  // Reads `size` bytes, or returns false once the far end has gone.
  bool ReadAll(void* bytes, std::size_t size) {
    using WallClock = std::chrono::steady_clock;
    constexpr auto kSpinFor = std::chrono::microseconds(100);
    auto* at = static_cast<std::uint8_t*>(bytes);
    while (size > 0) {
      const bool spin = reading_ == Reading::kSpins ||
                        (reading_ == Reading::kSpinsThenSleeps &&
                         WallClock::now() - last_heard_ < kSpinFor);
      const ssize_t got = ::recv(socket_, at, size, spin ? MSG_DONTWAIT : 0);
      if (got == 0) return false;
      if (got < 0) {
        if (errno == EINTR) continue;
        if (errno == EAGAIN || errno == EWOULDBLOCK) {
          if (stopping_) return false;
          continue;
        }
        return false;
      }
      at += got;
      size -= static_cast<std::size_t>(got);
      last_heard_ = WallClock::now();
    }
    return true;
  }

  void Read() {
    for (;;) {
      Message message;
      if (!ReadAll(&message.header, sizeof(message.header))) break;
      message.data.resize(DataLength(message.header));
      if (!message.data.empty() &&
          !ReadAll(message.data.data(), message.data.size())) {
        break;
      }
      Delivered(std::move(message));
    }
    // The far end has gone without a goodbye: say one for it.
    if (!stopping_) {
      Delivered(
          Message{.header = {.kind = Kind::kBye, .status = 1}, .data = {}});
    }
  }

  int socket_;
  Reading reading_;
  std::chrono::steady_clock::time_point last_heard_{};
  std::mutex sending_;
  std::thread reader_;
  std::atomic<bool> stopping_{false};
  // Polled: the message being read, and how much of it has come.
  Message partial_;
  std::size_t header_got_ = 0;
  std::size_t data_got_ = 0;
  bool far_end_gone_ = false;
};

}  // namespace blade

#endif  // SPIKES_BLADE_SOCKET_WIRE_H_
