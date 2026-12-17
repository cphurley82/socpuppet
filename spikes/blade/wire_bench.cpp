// What a round trip between two processes costs on this machine, with no
// SystemC and no SIL Kit (milestone M40's spike): the floor under every
// wire the bridge could use.
//
//   wire_bench <how> <count> <bytes>
//
// <how> is one of
//   socket        a local domain socket, each side asleep in recv()
//   socket-spin   the same, each side spinning on a recv() that never waits
//   shm-spin      two rings in shared memory, each side spinning on a
//                 counter: what a wire of our own in shared memory costs
//                 at best
//
// It forks: the child sends each message back, the parent times each
// round trip and prints the median and the 90th and 99th percentiles.
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace {

using Clock = std::chrono::steady_clock;

bool SendAll(int fd, const std::uint8_t* at, std::size_t size) {
  while (size > 0) {
    const ssize_t sent = ::send(fd, at, size, MSG_NOSIGNAL);
    if (sent < 0) {
      if (errno == EINTR || errno == EAGAIN) continue;
      return false;
    }
    at += sent;
    size -= static_cast<std::size_t>(sent);
  }
  return true;
}

bool ReceiveAll(int fd, std::uint8_t* at, std::size_t size, bool spin) {
  while (size > 0) {
    const ssize_t got = ::recv(fd, at, size, spin ? MSG_DONTWAIT : 0);
    if (got == 0) return false;
    if (got < 0) {
      if (errno == EINTR || errno == EAGAIN) continue;
      return false;
    }
    at += got;
    size -= static_cast<std::size_t>(got);
  }
  return true;
}

// One direction of the shared-memory wire: a sequence number the writer
// bumps once the bytes are in place, and the bytes.
struct Ring {
  alignas(64) std::atomic<std::uint64_t> written{0};
  alignas(64) std::uint8_t bytes[1];  // NOLINT: sized by the mapping
};

std::vector<double> Socket(int count, std::size_t bytes, bool spin) {
  int pair[2];
  ::socketpair(AF_UNIX, SOCK_STREAM, 0, pair);
  std::vector<std::uint8_t> buffer(bytes, 0x5a);
  if (::fork() == 0) {
    ::close(pair[0]);
    while (ReceiveAll(pair[1], buffer.data(), bytes, spin)) {
      SendAll(pair[1], buffer.data(), bytes);
    }
    ::_exit(0);
  }
  ::close(pair[1]);
  std::vector<double> took;
  for (int i = 0; i < count; ++i) {
    const auto from = Clock::now();
    SendAll(pair[0], buffer.data(), bytes);
    ReceiveAll(pair[0], buffer.data(), bytes, spin);
    took.push_back(
        std::chrono::duration<double, std::micro>(Clock::now() - from).count());
  }
  ::close(pair[0]);
  ::wait(nullptr);
  return took;
}

std::vector<double> SharedMemory(int count, std::size_t bytes) {
  const std::size_t ring = 128 + bytes;
  void* mapped = ::mmap(nullptr, 2 * ring, PROT_READ | PROT_WRITE,
                        MAP_SHARED | MAP_ANONYMOUS, -1, 0);
  auto* there = new (mapped) Ring;
  auto* back = new (static_cast<std::uint8_t*>(mapped) + ring) Ring;
  std::vector<std::uint8_t> buffer(bytes, 0x5a);
  if (::fork() == 0) {
    for (std::uint64_t seen = 1;; ++seen) {
      while (there->written.load(std::memory_order_acquire) < seen) {
      }
      if (there->written.load() == ~std::uint64_t{0}) ::_exit(0);
      std::memcpy(buffer.data(), there->bytes, bytes);
      std::memcpy(back->bytes, buffer.data(), bytes);
      back->written.store(seen, std::memory_order_release);
    }
  }
  std::vector<double> took;
  for (int i = 1; i <= count; ++i) {
    const auto from = Clock::now();
    std::memcpy(there->bytes, buffer.data(), bytes);
    there->written.store(static_cast<std::uint64_t>(i),
                         std::memory_order_release);
    while (back->written.load(std::memory_order_acquire) <
           static_cast<std::uint64_t>(i)) {
    }
    std::memcpy(buffer.data(), back->bytes, bytes);
    took.push_back(
        std::chrono::duration<double, std::micro>(Clock::now() - from).count());
  }
  there->written.store(~std::uint64_t{0});
  ::wait(nullptr);
  return took;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 4) return 2;
  const std::string how = argv[1];
  const int count = std::atoi(argv[2]);
  const auto bytes = static_cast<std::size_t>(std::atoll(argv[3]));
  std::vector<double> took;
  if (how == "socket") took = Socket(count, bytes, false);
  if (how == "socket-spin") took = Socket(count, bytes, true);
  if (how == "shm-spin") took = SharedMemory(count, bytes);
  if (took.empty()) return 2;
  std::sort(took.begin(), took.end());
  std::printf(R"({"how": "%s", "bytes": %zu, "count": %d, "median_us": %.2f, )"
              R"("p90_us": %.2f, "p99_us": %.2f})"
              "\n",
              how.c_str(), bytes, count, took[took.size() / 2],
              took[took.size() * 9 / 10], took[took.size() * 99 / 100]);
  return 0;
}
