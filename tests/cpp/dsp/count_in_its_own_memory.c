// Counts how many times it has been started in a variable of its own, and
// tells the probe. C says such a variable is zero when a program starts,
// and the start-up code is what makes it so: it says 1 every time.

#include "dsp.h"
#include "scene.h"

static volatile uint32_t starts;

void dsp_main(void) {
  ++starts;
  *(volatile uint32_t*)kSceneProbe = starts;
}
