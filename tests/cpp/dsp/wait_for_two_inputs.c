// Waits for input 5, then for input 1, and tells the probe as each comes.

#include "dsp.h"
#include "scene.h"

void dsp_main(void) {
  volatile uint32_t* probe = (volatile uint32_t*)kSceneProbe;
  dsp_arm_interrupt(5);
  dsp_wait_for_interrupt(5);
  *probe = 5;
  dsp_arm_interrupt(1);
  dsp_wait_for_interrupt(1);
  *probe = 1;
}
