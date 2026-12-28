// After each interrupt at input 0, tells the probe, spins, and tells it
// again. Each spin is 1000 rounds longer than the last. A round is one
// packet: instructions that the core runs together, written in braces.

#include "dsp.h"
#include "scene.h"

static void spin(uint32_t rounds) {
  __asm__ volatile(
      "1: { %0 = add(%0, #-1)\n\t"
      "p0 = cmp.eq(%0, #1)\n\t"
      "if (!p0.new) jump:t 1b }"
      : "+r"(rounds)
      :
      : "p0");
}

void dsp_main(void) {
  volatile uint32_t* probe = (volatile uint32_t*)kSceneProbe;
  for (uint32_t count = 1;; ++count) {
    dsp_arm_interrupt(0);
    dsp_wait_for_interrupt(0);
    *probe = count;
    spin(1000 * count);
    *probe = count;
  }
}
