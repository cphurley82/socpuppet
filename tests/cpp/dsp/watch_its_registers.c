// Works through each interrupt at input 0 with something in every register
// the interrupt handler uses, and looks whether it is still there. After
// each interrupt it tells the probe how many there have been, or
// kSceneChanged if a register was not as it was left.

#include "dsp.h"
#include "scene.h"

// Fills r0 to r2 and the predicates, and reads them back in later packets,
// `rounds` times over. Returns how many rounds found one changed.
static uint32_t changed_registers(uint32_t rounds) {
  uint32_t changed = 0;
  __asm__ volatile(
      "1: r0 = #11\n\t"
      "r1 = #22\n\t"
      "r2 = #33\n\t"
      "r3 = #0x5a\n\t"
      "p3:0 = r3\n\t"
      "nop\n\t"
      "r3 = p3:0\n\t"
      "r3 = add(r3, #-0x5a)\n\t"
      "r0 = add(r0, #-11)\n\t"
      "r1 = add(r1, #-22)\n\t"
      "r2 = add(r2, #-33)\n\t"
      "r3 = or(r3, r0)\n\t"
      "r3 = or(r3, r1)\n\t"
      "r3 = or(r3, r2)\n\t"
      "p0 = cmp.eq(r3, #0)\n\t"
      "if (!p0) %0 = add(%0, #1)\n\t"
      "%1 = add(%1, #-1)\n\t"
      "p0 = cmp.eq(%1, #0)\n\t"
      "if (!p0) jump 1b"
      : "+r"(changed), "+r"(rounds)
      :
      : "r0", "r1", "r2", "r3", "p0", "p1", "p2", "p3");
  return changed;
}

void dsp_main(void) {
  volatile uint32_t* probe = (volatile uint32_t*)kSceneProbe;
  for (uint32_t count = 1;; ++count) {
    dsp_arm_interrupt(0);
    *probe = kSceneWorking;
    const uint32_t changed = changed_registers(20);
    dsp_wait_for_interrupt(0);
    *probe = changed ? kSceneChanged : count;
  }
}
