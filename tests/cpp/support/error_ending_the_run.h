#ifndef TESTS_CPP_SUPPORT_ERROR_ENDING_THE_RUN_H_
#define TESTS_CPP_SUPPORT_ERROR_ENDING_THE_RUN_H_

#include <functional>
#include <stdexcept>
#include <string>

// What the run `run` ends with: the message of the std::runtime_error it
// throws, or nothing if it ends well. 💡 Run once: a process builds one
// kernel, so a run cannot be tried again to describe a failure, as gmock's
// ThrowsMessage would.
inline std::string ErrorEndingTheRun(const std::function<void()>& run) {
  try {
    run();
  } catch (const std::runtime_error& error) {
    return error.what();
  }
  return {};
}

#endif  // TESTS_CPP_SUPPORT_ERROR_ENDING_THE_RUN_H_
