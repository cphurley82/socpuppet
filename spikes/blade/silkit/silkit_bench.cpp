// SIL Kit on its own, with no SystemC: what its two ways of joining
// processes cost (milestone M40). Grown from a first, quicker benchmark.
//
//   silkit_bench sync <name> <uri> <steps> <step_us> <work_us> [log]
//       A participant kept in step with the others: each step spins for
//       <work_us> of wall time, standing in for a SystemC kernel's step
//       of work. With [log], it writes when each step began and ended on
//       the wall (steady_clock, which is CLOCK_MONOTONIC and so the same
//       clock in every process), one line a step, for timeline.py to say
//       whether the steps of one moment ran side by side.
//   silkit_bench ping <uri> <count> <bytes>
//   silkit_bench pong <uri>
//       Free-running: ping publishes <bytes>, pong publishes them back,
//       ping prints the round trip's wall time.
//
// SILKIT_BENCH_CONFIG, if set, is a participant configuration in YAML,
// so a run can try the middleware's settings (domain sockets or TCP,
// TcpQuickAck, message aggregation). SILKIT_BENCH_ASYNC=1 uses the
// asynchronous step handler, completed from a thread of the bench's own,
// as a SystemC kernel's main thread would complete it.
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <future>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "silkit/SilKit.hpp"
#include "silkit/services/orchestration/all.hpp"
#include "silkit/services/pubsub/all.hpp"

namespace {

using Clock = std::chrono::steady_clock;
using std::chrono::duration;
using std::chrono::microseconds;
using std::chrono::nanoseconds;
namespace Orchestration = SilKit::Services::Orchestration;
namespace PubSub = SilKit::Services::PubSub;

void Spin(microseconds work) {
  const auto until = Clock::now() + work;
  while (Clock::now() < until) {
  }
}

std::int64_t Now() {
  return std::chrono::duration_cast<nanoseconds>(
             Clock::now().time_since_epoch())
      .count();
}

std::shared_ptr<SilKit::Config::IParticipantConfiguration> Configuration() {
  const char* yaml = std::getenv("SILKIT_BENCH_CONFIG");  // NOLINT
  return SilKit::Config::ParticipantConfigurationFromString(
      yaml != nullptr ? yaml : "");
}

int Sync(int argc, char** argv) {
  if (argc < 7) return 2;
  const std::string name = argv[2];
  const int steps = std::atoi(argv[4]);
  const microseconds step(std::atoi(argv[5]));
  const microseconds work(std::atoi(argv[6]));
  const char* log_path = argc > 7 ? argv[7] : nullptr;
  const char* async = std::getenv("SILKIT_BENCH_ASYNC");  // NOLINT
  const bool asynchronous = async != nullptr && std::string(async) == "1";

  auto participant = SilKit::CreateParticipant(Configuration(), name, argv[3]);
  auto* lifecycle = participant->CreateLifecycleService(
      {Orchestration::OperationMode::Coordinated});
  auto* time_sync = lifecycle->CreateTimeSyncService();

  std::vector<std::pair<std::int64_t, std::int64_t>> spans;
  spans.reserve(steps);
  int done = 0;
  const int warm_up = steps / 10;
  Clock::time_point from;
  const bool first = name == "P0";
  auto finish_step = [&] {
    if (++done == steps && first) {
      const double each =
          duration<double, std::micro>(Clock::now() - from).count() /
          (steps - warm_up);
      std::printf("%.1f\n", each);
      std::fflush(stdout);
      lifecycle->Stop("done");
    }
  };

  // The asynchronous handler: SIL Kit's thread hands the step to this one,
  // which does the work and completes it.
  std::mutex mutex;
  std::condition_variable woken;
  bool due = false;
  bool over = false;
  std::thread worker;
  if (asynchronous) {
    worker = std::thread([&] {
      for (;;) {
        {
          std::unique_lock lock(mutex);
          woken.wait(lock, [&] { return due || over; });
          if (over) return;
          due = false;
        }
        const std::int64_t began = Now();
        Spin(work);
        spans.emplace_back(began, Now());
        time_sync->CompleteSimulationStep();
      }
    });
    time_sync->SetSimulationStepHandlerAsync(
        [&](nanoseconds, nanoseconds) {
          if (done == warm_up) from = Clock::now();
          {
            std::lock_guard lock(mutex);
            due = true;
          }
          woken.notify_one();
          // The step's count goes up here, on SIL Kit's thread, before the
          // worker has done it: close enough for a count of thousands.
          finish_step();
        },
        step);
  } else {
    time_sync->SetSimulationStepHandler(
        [&](nanoseconds, nanoseconds) {
          if (done == warm_up) from = Clock::now();
          const std::int64_t began = Now();
          Spin(work);
          spans.emplace_back(began, Now());
          finish_step();
        },
        step);
  }
  lifecycle->StartLifecycle().get();
  if (asynchronous) {
    {
      std::lock_guard lock(mutex);
      over = true;
    }
    woken.notify_one();
    worker.join();
  }
  if (log_path != nullptr) {
    std::ofstream log(log_path);
    for (const auto& [began, ended] : spans) {
      log << began << ' ' << ended << '\n';
    }
  }
  return 0;
}

const PubSub::PubSubSpec kThere{"there", "application/octet-stream"};
const PubSub::PubSubSpec kBack{"back", "application/octet-stream"};

int Pong(int argc, char** argv) {
  if (argc < 3) return 2;
  auto participant =
      SilKit::CreateParticipant(Configuration(), "pong", argv[2]);
  auto* back = participant->CreateDataPublisher("back", kBack, 0);
  std::promise<void> over;
  participant->CreateDataSubscriber(
      "there", kThere,
      [&](PubSub::IDataSubscriber*, const PubSub::DataMessageEvent& event) {
        if (event.data.size() == 1) {
          over.set_value();
          return;
        }
        back->Publish(event.data);
      });
  over.get_future().get();
  return 0;
}

int Ping(int argc, char** argv) {
  if (argc < 5) return 2;
  const int count = std::atoi(argv[3]);
  std::vector<std::uint8_t> payload(std::atoi(argv[4]), 0x5a);
  auto participant =
      SilKit::CreateParticipant(Configuration(), "ping", argv[2]);
  auto* there = participant->CreateDataPublisher("there", kThere, 0);
  std::atomic<int> answers{0};
  participant->CreateDataSubscriber(
      "back", kBack,
      [&](PubSub::IDataSubscriber*, const PubSub::DataMessageEvent&) {
        answers.fetch_add(1);
      });
  // Let the two find each other: an early message has no subscriber yet.
  std::this_thread::sleep_for(std::chrono::seconds(1));
  std::vector<double> took;
  for (int i = 0; i < count; ++i) {
    const int before = answers.load();
    const auto start = Clock::now();
    there->Publish(payload);
    while (answers.load() == before) {
    }  // Spin: a kernel waiting for a reply has nothing else to do.
    took.push_back(duration<double, std::micro>(Clock::now() - start).count());
  }
  std::sort(took.begin(), took.end());
  std::printf("%zu bytes: median %.1f us, p90 %.1f us, p99 %.1f us\n",
              payload.size(), took[took.size() / 2], took[took.size() * 9 / 10],
              took[took.size() * 99 / 100]);
  const std::vector<std::uint8_t> bye(1, 0);
  there->Publish(bye);
  std::this_thread::sleep_for(std::chrono::milliseconds(200));
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 2) return 2;
  const std::string mode = argv[1];
  if (mode == "sync") return Sync(argc, argv);
  if (mode == "ping") return Ping(argc, argv);
  if (mode == "pong") return Pong(argc, argv);
  return 2;
}
