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
inline void RunFree(Platform& platform, ProcessBridges& bridges,
                    const std::function<bool()>& done) {
  const auto step = [&] {
    bridges.TakeWhatHasCome();
    platform.Step();
  };
  while (!done()) step();
  bridges.SayGoodbye();
  while (!bridges.EveryFarEndHasSaidGoodbye()) step();
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_RUN_FREE_H_
