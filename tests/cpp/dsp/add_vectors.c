// Adds two vectors of 32 integers, and two of 32 floats, from the
// letterbox. Each sum goes after its two.

#include <hexagon_types.h>
#include <hvx_hexagon_protos.h>

#include "dsp.h"
#include "scene.h"

void dsp_main(void) {
  volatile HVX_Vector* letterbox = (volatile HVX_Vector*)kSceneLetterbox;
  letterbox[2] = Q6_Vw_vadd_VwVw(letterbox[0], letterbox[1]);
  letterbox[5] = Q6_Vsf_vadd_VsfVsf(letterbox[3], letterbox[4]);
}
