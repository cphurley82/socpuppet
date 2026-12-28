// Reads a word from the letterbox, and writes it, plus one, both beside it
// and to the probe.

#include "dsp.h"
#include "scene.h"

void dsp_main(void) {
  volatile uint32_t* letterbox = (volatile uint32_t*)kSceneLetterbox;
  volatile uint32_t* probe = (volatile uint32_t*)kSceneProbe;
  const uint32_t answer = letterbox[0] + 1;
  letterbox[1] = answer;
  *probe = answer;
}
