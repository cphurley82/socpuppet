#ifndef SOCPUPPET_MODELS_RUN_FREE_H_
#define SOCPUPPET_MODELS_RUN_FREE_H_

#include <functional>

#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/platform/platform.h"

namespace socpuppet {

// Runs `platform` free: as fast as it can, with no regard for the clocks
// of the processes its process bridges join it to, reading the bridges'
// pipes as it goes so that the far ends are answered. Once `done()`, it
// says goodbye across every bridge and runs on until every far end has
// said goodbye too. ⚠️ `done()` promises that nothing here will cross a
// bridge again: a far end may leave once each of its own has said goodbye. 💡 A
// process whose own work is done may still be asked: the far ends' work goes
// on, and may cross to it.
//
// ⚠️ Throws std::runtime_error, naming the bridge's end, if a far end goes
// away mid-run or sets a wire its end does not have
// (ProcessBridges::ThrowWhatWentWrong).
//
// With nothing due, it waits for the pipes without spinning. 🎓 Before the
// kernel's first run its processes are ready to start, which is something
// due: a process that took that for idle would wait to be asked, and two
// such would wait for each other for ever (the blade spike's hang).
inline void RunFree(Platform& platform, ProcessBridges& bridges,
                    const std::function<bool()>& done) {
  // ⚠️ One loop, so that the goodbyes are said and what has come is taken
  // before it can wait: a far end in this process, whose goodbye comes
  // through an in-process pipe, gives nothing to wait on.
  bool said_goodbye = false;
  for (;;) {
    if (!said_goodbye && done()) {
      bridges.SayGoodbye();
      said_goodbye = true;
    }
    const bool something_came = bridges.TakeWhatHasCome();
    bridges.ThrowWhatWentWrong();
    if (said_goodbye && bridges.EveryFarEndHasSaidGoodbye()) return;
    // ⚠️ What came may be what `done()` waits for, a far end's goodbye say,
    // which nothing else will come after: it is looked at before waiting.
    if (platform.HasActivity()) {
      platform.Step();
    } else if (!something_came) {
      bridges.WaitForWhatComes();
    }
  }
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_RUN_FREE_H_
