// Counts, in the letterbox, how many times it has been started, and tells
// the probe. The first time, it arms input 0 as well. Then it tells the
// probe of each interrupt from there, as 100 and the count.

#include "dsp.h"
#include "scene.h"

void dsp_main(void) {
  volatile uint32_t* letterbox = (volatile uint32_t*)kSceneLetterbox;
  volatile uint32_t* probe = (volatile uint32_t*)kSceneProbe;
  const uint32_t starts = letterbox[0] + 1;
  letterbox[0] = starts;
  if (starts == 1) dsp_arm_interrupt(0);
  *probe = starts;
  for (;;) {
    dsp_wait_for_interrupt(0);
    *probe = 100 + starts;
  }
}
