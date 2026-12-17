#ifndef SPIKES_BLADE_SILKIT_SILKIT_PACING_H_
#define SPIKES_BLADE_SILKIT_SILKIT_PACING_H_

#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <future>
#include <mutex>
#include <set>
#include <string>
#include <vector>

#include <systemc>

#include "silkit/SilKit.hpp"
#include "silkit/services/orchestration/all.hpp"
#include "silkit/services/pubsub/all.hpp"
#include "socpuppet/platform/platform.h"
#include "spikes/blade/bridge.h"

// In step, kept by SIL Kit's own time synchronization (milestone M40's
// spike), the other way to RunInStep: each process is a participant with
// a time synchronization service, and SIL Kit calls its step handler when
// every participant has finished the step before. The handler hands the
// step to the thread that runs the kernel, which runs it and says so.
//
// 🎓 SIL Kit runs the step handler on a thread of its own. The kernel
// stays on the thread that built it, so the handler is the asynchronous
// one: it only says a step is due, and the kernel's thread completes the
// step when it has run it.
namespace blade {

// Runs the kernel a step at a time until every one of `everyone`
// participants has said its work is done, then the first participant
// (`self` is "S0") stops them all. Returns how many steps it took.
inline std::uint64_t RunInSilKitStep(socpuppet::Platform& platform,
                                     const std::vector<BridgeEnd*>& bridges,
                                     SilKit::IParticipant& participant,
                                     const std::string& self,
                                     std::size_t everyone,
                                     const std::function<bool()>& done,
                                     const sc_core::sc_time& step) {
  namespace Orchestration = SilKit::Services::Orchestration;
  namespace PubSub = SilKit::Services::PubSub;
  auto* lifecycle = participant.CreateLifecycleService(
      {Orchestration::OperationMode::Coordinated});
  auto* time_sync = lifecycle->CreateTimeSyncService();

  // Who has said their work is done. Said again every step once done:
  // SIL Kit drops what is published before a subscriber is known.
  const PubSub::PubSubSpec spec{"blade-done", "text/plain"};
  auto* say_done = participant.CreateDataPublisher(self + "-done", spec, 0);
  std::mutex heard_mutex;
  std::set<std::string> heard;
  participant.CreateDataSubscriber(
      self + "-hears-done", spec,
      [&](PubSub::IDataSubscriber*, const PubSub::DataMessageEvent& event) {
        const std::lock_guard lock(heard_mutex);
        heard.emplace(event.data.begin(), event.data.end());
      });

  std::mutex mutex;
  std::condition_variable woken;
  bool due = false;
  time_sync->SetSimulationStepHandlerAsync(
      [&](std::chrono::nanoseconds, std::chrono::nanoseconds) {
        {
          const std::lock_guard lock(mutex);
          due = true;
        }
        woken.notify_one();
      },
      std::chrono::nanoseconds(
          static_cast<std::int64_t>(step.to_seconds() * 1e9 + 0.5)));

  std::future<Orchestration::ParticipantState> running =
      lifecycle->StartLifecycle();
  std::uint64_t steps = 0;
  bool stopping = false;
  const std::vector<std::uint8_t> name(self.begin(), self.end());
  for (;;) {
    {
      std::unique_lock lock(mutex);
      woken.wait_for(lock, std::chrono::milliseconds(10), [&] { return due; });
      if (!due) {
        if (running.wait_for(std::chrono::seconds(0)) ==
            std::future_status::ready) {
          break;
        }
        continue;
      }
      due = false;
    }
    // What the neighbours sent in the step before is all here now.
    for (BridgeEnd* bridge : bridges) bridge->ReleaseStep(steps);
    ++steps;
    platform.Run(step);
    for (BridgeEnd* bridge : bridges) bridge->EndStep(steps);
    if (done()) {
      say_done->Publish(name);
      const std::lock_guard lock(heard_mutex);
      heard.insert(self);
      if (!stopping && self == "S0" && heard.size() >= everyone) {
        stopping = true;
        lifecycle->Stop("every participant's work is done");
      }
    }
    time_sync->CompleteSimulationStep();
  }
  running.get();
  return steps;
}

}  // namespace blade

#endif  // SPIKES_BLADE_SILKIT_SILKIT_PACING_H_
