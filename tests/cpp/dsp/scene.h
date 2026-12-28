#ifndef TESTS_CPP_DSP_SCENE_H_
#define TESTS_CPP_DSP_SCENE_H_

// Where the DSP core's test programs find things: the platform that
// tests/cpp/contracts/dsp_core_test.cpp builds, which includes this too.

#include <stdint.h>

// The RAM, whose first half is the program's (tests/cpp/CMakeLists.txt).
static const uint32_t kSceneRam = 0x10000000U;
static const uint32_t kSceneRamSize = 0x10000U;
// The second half is the letterbox: what a program and its test leave for
// each other. It is no part of the program, so nothing zeroes it.
static const uint32_t kSceneLetterbox = 0x10008000U;
// A device that notes each write it gets, and when.
static const uint32_t kSceneProbe = 0x20000000U;
static const uint32_t kSceneInterruptController = 0x30000000U;
// Where nothing answers.
static const uint32_t kSceneNowhere = 0x40000000U;

// What reach_nowhere.c is told to do, and what it says if it lives.
static const uint32_t kSceneStore = 1U;
static const uint32_t kSceneLoad = 2U;
static const uint32_t kSceneCall = 3U;
static const uint32_t kSceneCarriedOn = 0xCA221ED0U;

// What watch_its_registers.c says as it sets to work, and if a register was
// changed under it.
static const uint32_t kSceneWorking = 0x30B0U;
static const uint32_t kSceneChanged = 0xBADU;

#endif  // TESTS_CPP_DSP_SCENE_H_
