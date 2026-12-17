// How long a thread asleep takes to wake when another thread writes to it
// (milestone M40's spike): the price of every hand-over between two
// threads, which a crossing of the bridge makes several of.
//
//   wake_bench <waker core> <sleeper core> <count>
//
// A core of -1 leaves that thread to the scheduler. The sleeper waits in
// read() on an eventfd; the waker sleeps 2 ms, so that the sleeper is well
// asleep, notes the time and writes. Prints one line of JSON with the
// median and the 90th and 99th percentiles of the time to wake, in µs.
#include <sched.h>
#include <sys/eventfd.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <vector>

namespace {

using Clock = std::chrono::steady_clock;

void PinThisThread(int core) {
  if (core < 0) return;
  cpu_set_t cores;
  CPU_ZERO(&cores);
  CPU_SET(static_cast<std::size_t>(core), &cores);
  ::sched_setaffinity(0, sizeof(cores), &cores);
}

std::int64_t NowNs() {
  return std::chrono::duration_cast<std::chrono::nanoseconds>(
             Clock::now().time_since_epoch())
      .count();
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 4) {
    std::fprintf(stderr,
                 "usage: wake_bench <waker core> <sleeper core> "
                 "<count>\n");
    return 2;
  }
  const int waker = std::atoi(argv[1]);
  const int sleeper = std::atoi(argv[2]);
  const int count = std::atoi(argv[3]);
  const int there = ::eventfd(0, 0);
  const int back = ::eventfd(0, 0);
  std::atomic<std::int64_t> sent_ns{0};
  std::vector<double> took;
  took.reserve(static_cast<std::size_t>(count));

  std::thread asleep([&] {
    PinThisThread(sleeper);
    for (int i = 0; i < count; ++i) {
      std::uint64_t value = 0;
      if (::read(there, &value, sizeof(value)) != sizeof(value)) return;
      took.push_back(static_cast<double>(NowNs() - sent_ns.load()) / 1e3);
      value = 1;
      if (::write(back, &value, sizeof(value)) != sizeof(value)) return;
    }
  });
  PinThisThread(waker);
  for (int i = 0; i < count; ++i) {
    ::usleep(2000);
    sent_ns = NowNs();
    std::uint64_t value = 1;
    if (::write(there, &value, sizeof(value)) != sizeof(value)) break;
    if (::read(back, &value, sizeof(value)) != sizeof(value)) break;
  }
  asleep.join();
  if (took.empty()) return 1;
  std::sort(took.begin(), took.end());
  const auto at = [&](double fraction) {
    return took[static_cast<std::size_t>(fraction *
                                         static_cast<double>(took.size() - 1))];
  };
  std::printf(
      R"({"waker": %d, "sleeper": %d, "count": %zu, "median_us": %.1f, )"
      R"("p90_us": %.1f, "p99_us": %.1f, "max_us": %.1f})"
      "\n",
      waker, sleeper, took.size(), at(0.5), at(0.9), at(0.99), took.back());
  return 0;
}
