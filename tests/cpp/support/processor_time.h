#ifndef TESTS_CPP_SUPPORT_PROCESSOR_TIME_H_
#define TESTS_CPP_SUPPORT_PROCESSOR_TIME_H_

#include <time.h>

#include <chrono>

// The processor time this process has taken, all its threads together: how
// long it has run on a core, not how long it has been on the wall. 💡 A
// test that something waits without spinning measures this, as it does not
// depend on how busy the machine is, except that a busy one may give a
// spinning process less.
inline std::chrono::nanoseconds ProcessorTimeOfThisProcess() {
  timespec now{};
  ::clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &now);
  return std::chrono::seconds(now.tv_sec) +
         std::chrono::nanoseconds(now.tv_nsec);
}

#endif  // TESTS_CPP_SUPPORT_PROCESSOR_TIME_H_
