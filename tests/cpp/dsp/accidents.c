// Operations that go wrong in the DSP engine's own firmware, which is linked
// with this for tests/python/tensor_engines.py: a store, a load and a call
// to the address in the step's first parameter, and what makes the firmware
// useless in other ways.

#include <stdbool.h>
#include <stdint.h>

#include "dsp.h"
#include "engine/alive.h"
#include "engine/mailbox.h"
#include "engine/step.h"

#define ACCIDENTAL_STORE 0x1000u
#define ACCIDENTAL_LOAD 0x1001u
#define ACCIDENTAL_CALL 0x1002u
#define ACCIDENTAL_LOOP 0x1003u
#define ACCIDENTAL_DEAFNESS 0x1004u
#define ACCIDENTAL_MISCOUNT 0x1005u
#define ACCIDENT_THE_FIRST_TIME 0x1006u
#define ACCIDENT_FOR_GOOD 0x1007u

// "Jump to where you are", as the core has it.
#define GO_NOWHERE 0x5800C000u

// Where the core starts after a reset.
extern uint32_t _start[];

// Whether the accident that happens once is still to come. A reset leaves the
// firmware's memory as it was, and start.S zeroes only what starts as zero.
// Volatile, or the compiler keeps the opposite, which does.
static volatile uint32_t is_still_to_come = 1;

static void store_to_nowhere(void) {
  // The core carries out up to four instructions as one, and a fault of one
  // undoes them all: whatever was stored before this is to stay stored.
  __asm__ volatile("isync");
  *(volatile uint32_t*)0 = 0;
}

bool other_operation(const struct step* step) {
  const uint32_t address = step->parameter[0];
  switch (step->operation) {
    case ACCIDENTAL_STORE:
      *(volatile uint32_t*)address = 0;
      return true;
    case ACCIDENTAL_LOAD:
      (void)*(volatile uint32_t*)address;
      return true;
    case ACCIDENTAL_CALL:
      ((void (*)(void))address)();
      return true;
    case ACCIDENTAL_LOOP:
      for (volatile uint32_t spam = 0;; ++spam) {
      }
    case ACCIDENTAL_DEAFNESS:
      // still_at_it(), but for its look at what the CPU asks.
      for (;;) {
        if ((int32_t)(dsp_cycles() - next_sign_of_life) >= 0) {
          put_off_the_next_sign();
          mailbox_write(DSP_ENGINE_MAILBOX_ALIVE, 1);
        }
      }
    case ACCIDENTAL_MISCOUNT:
      // Refused, at a step that is far past the end of any list.
      mailbox_write(DSP_ENGINE_MAILBOX_STEP, 0xEEEEEEu);
      return false;
    case ACCIDENT_THE_FIRST_TIME:
      if (is_still_to_come) {
        is_still_to_come = 0;
        store_to_nowhere();
      }
      return true;
    case ACCIDENT_FOR_GOOD:
      *(volatile uint32_t*)_start = GO_NOWHERE;
      store_to_nowhere();
      return true;
    default:
      return false;
  }
}
