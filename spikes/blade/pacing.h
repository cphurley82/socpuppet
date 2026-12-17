#ifndef SPIKES_BLADE_PACING_H_
#define SPIKES_BLADE_PACING_H_

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <functional>
#include <optional>
#include <vector>

#include <systemc>

#include "socpuppet/platform/platform.h"
#include "spikes/blade/bridge.h"

// The two ways a process of the blade runs its kernel (milestone M40's
// spike): free-running, or in step with the processes it is joined to.
namespace blade {

// Free-running, as socpuppet.pump runs a platform with a far end: while a
// CPU works the kernel runs flat out, and while nothing does it waits on
// the wall for the far ends, moving its clock on as far as the wall's.
// Until `done()`, which is asked every `look_every` of simulated time.
inline void RunFree(socpuppet::Platform& platform,
                    const std::vector<BridgeEnd*>& bridges,
                    const std::function<bool()>& done,
                    const sc_core::sc_time& look_every,
                    std::chrono::microseconds spin = {}) {
  const sc_core::sc_time quantum = tlm::tlm_global_quantum::instance().get();
  const sc_core::sc_time working_within = 2 * quantum;
  using WallClock = std::chrono::steady_clock;
  // Start the kernel first: before its first run nothing is known to be
  // due, and a process that took itself for idle would spin for its
  // whole spin, waiting on a far end doing the same.
  platform.Run(sc_core::SC_ZERO_TIME);
  while (!done()) {
    // With one thread a process, nothing reads the wires while the kernel
    // runs: a far end's request waits here for the end of a look, so a
    // process of one thread looks every quantum.
    TheWallBell().Poll();
    const std::optional<sc_core::sc_time> ahead = platform.TimeToNextActivity();
    if (ahead && *ahead <= working_within) {
      platform.Run(look_every);
      continue;
    }
    // Asleep: wait on the wall for a far end, or for the next moment, or
    // for 10 ms so that `done` is asked now and then.
    std::chrono::nanoseconds longest = std::chrono::milliseconds(10);
    if (ahead) {
      longest = std::min(
          longest, std::chrono::nanoseconds(
                       static_cast<std::int64_t>(ahead->to_seconds() * 1e9)));
    }
    const auto from = WallClock::now();
    const std::uint64_t seen = TheWallBell().Rings();
    const bool something = std::ranges::any_of(bridges, [](BridgeEnd* each) {
      return each->HasRequests() || each->FarEndIsDone();
    });
    if (!something) {
      // Spin for a while first: a far end that is busy asks again soon.
      // Never past `longest`: the next moment is due then, and `done`
      // must be asked.
      const auto spin_until =
          WallClock::now() +
          std::min(std::chrono::duration_cast<std::chrono::nanoseconds>(spin),
                   longest);
      while (WallClock::now() < spin_until && TheWallBell().Rings() == seen) {
      }
      TheWallBell().WaitAfter(seen, longest);
    }
    const sc_core::sc_time waited(
        std::chrono::duration<double>(WallClock::now() - from).count(),
        sc_core::SC_SEC);
    sc_core::sc_time run =
        std::max(waited, sc_core::sc_time(1, sc_core::SC_NS));
    if (ahead) run = std::min(run, *ahead);
    platform.Run(run);
  }
}

// In step: every process runs `step` of simulated time, then tells the
// far end of each bridge it has, and waits for theirs, so that none runs
// more than a step ahead of a neighbour. What crossed during a step is
// answered at its end, in the order it was sent, so a run repeats.
// Returns how many steps it took.
inline std::uint64_t RunInStep(socpuppet::Platform& platform,
                               const std::vector<BridgeEnd*>& bridges,
                               const std::function<bool()>& done,
                               const sc_core::sc_time& step) {
  std::uint64_t steps = 0;
  while (!done()) {
    platform.Run(step);
    ++steps;
    for (BridgeEnd* bridge : bridges) bridge->EndStep(steps);
    for (BridgeEnd* bridge : bridges) bridge->AnswerTheStepsRequests(steps);
    for (BridgeEnd* bridge : bridges) bridge->TakeTheStepsReplies(steps);
  }
  return steps;
}

}  // namespace blade

#endif  // SPIKES_BLADE_PACING_H_
