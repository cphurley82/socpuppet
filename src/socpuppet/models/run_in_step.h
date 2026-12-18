#ifndef SOCPUPPET_MODELS_RUN_IN_STEP_H_
#define SOCPUPPET_MODELS_RUN_IN_STEP_H_

#include <chrono>
#include <cstdint>
#include <functional>

#include <systemc>

#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/platform/platform.h"

namespace socpuppet {

// Runs `platform` in step with the processes its process bridges join it
// to: every process runs to the same simulated moment, one `step` at a
// time, and none goes past a step's end until all have reached it, so a
// run repeats exactly. Once `done()`, looked at each step's end, it says
// goodbye across every bridge and runs on until every far end has said
// goodbye too, as RunFree does.
//
// 🎓 At each step's end, each process sends a mark across every bridge and
// waits for every far end's: what came before a far end's mark is what it
// sent during the step, and is released together, at the step's end,
// whenever it came on the wall. So there are two marks a step:
//
//   1. run the kernel to the step's end; send mark, wait for the far ends'
//      marks, release what came before them: the far ends' requests are
//      made here, at the step's end;
//   2. send mark, wait, release: the replies to this process's requests,
//      which the far ends made at 1., wake the calls that wait for them.
//
// A crossing made during a step waits in the kernel, so the rest of its
// side runs on, and is answered at the step's end. A debugger's crossing
// is answered at once, as running free.
//
// ⚠️ Every process runs with the same `step`: a mark says how many there
// have been, not when.
//
// ⚠️ Throws std::runtime_error, naming the bridge's end, if a far end goes
// away mid-run, or has not reached a step's end after `far_end_timeout` of
// the wall.
inline void RunInStep(Platform& platform, ProcessBridges& bridges,
                      const std::function<bool()>& done,
                      const sc_core::sc_time& step,
                      std::chrono::steady_clock::duration far_end_timeout) {
  bridges.KeepInStep();
  bool said_goodbye = false;
  std::uint64_t marks = 0;
  sc_core::sc_time step_end = platform.Time();
  for (;;) {
    step_end += step;
    platform.Run(step_end - platform.Time());
    bridges.ThrowWhatWentWrong();
    for (int mark = 0; mark < 2; ++mark) {
      bridges.SendMark(++marks);
      bridges.WaitForMarks(marks, far_end_timeout, step_end);
      platform.FinishThisMoment();
    }
    bridges.ThrowWhatWentWrong();
    if (!said_goodbye && done()) {
      bridges.SayGoodbye();
      said_goodbye = true;
    }
    if (said_goodbye && bridges.EveryFarEndHasSaidGoodbye()) return;
  }
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_RUN_IN_STEP_H_
