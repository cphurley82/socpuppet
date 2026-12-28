// Sleeps until input 0 interrupts, and tells the probe how many times it
// has by now, for ever.

#include "dsp.h"
#include "scene.h"

void dsp_main(void) {
  volatile uint32_t* probe = (volatile uint32_t*)kSceneProbe;
  for (uint32_t count = 1;; ++count) {
    dsp_arm_interrupt(0);
    dsp_wait_for_interrupt(0);
    *probe = count;
  }
}
