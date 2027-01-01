// Operations that go wrong in the DSP engine's own firmware, which is linked
// with this for tests/python/test_dsp_engine.py: a store, a load and a call
// to the address in the step's first parameter, and a loop with no end.

#include <stdbool.h>
#include <stdint.h>

#include "engine/step.h"

#define ACCIDENTAL_STORE 0x1000u
#define ACCIDENTAL_LOAD 0x1001u
#define ACCIDENTAL_CALL 0x1002u
#define ACCIDENTAL_LOOP 0x1003u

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
    default:
      return false;
  }
}
