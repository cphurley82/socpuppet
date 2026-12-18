#ifndef SOCPUPPET_MODELS_RUN_FREE_H_
#define SOCPUPPET_MODELS_RUN_FREE_H_

#include <functional>

#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/platform/platform.h"

namespace socpuppet {

// Runs `platform` free until `until()`: as fast as it can, with no regard
// for the clocks of the processes its process bridges join it to, reading
// the bridges' pipes as it goes so that the far ends are answered.
inline void RunFree(Platform& platform, ProcessBridges& bridges,
                    const std::function<bool()>& until) {
  while (!until()) {
    bridges.TakeWhatHasCome();
    platform.Step();
  }
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_RUN_FREE_H_
