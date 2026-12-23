#ifndef SOCPUPPET_PLATFORM_MAIN_STACK_EXECUTOR_H_
#define SOCPUPPET_PLATFORM_MAIN_STACK_EXECUTOR_H_

#include <exception>
#include <functional>
#include <utility>

#include <systemc>

#include "socpuppet/platform/failure.h"

namespace socpuppet {

// Runs a thread process's job on the main stack: the stack of whoever called
// sc_start().
//
// A SystemC thread process (SC_THREAD) runs on a small private stack of its
// own, and some code must not: the Python interpreter, for one
// (bindings/python_executor.h). A method process (SC_METHOD) is different:
// the kernel calls it directly, on the main stack. So a thread hands its job
// to this module's method process and waits. The hand-over uses immediate
// notifications, so it costs no simulated time and no delta cycle.
//
// A `HeldForAJob` is made before each job and destroyed after it, with any
// failure of the job's parked by then: what the job needs held while it
// runs, as Python's needs the interpreter's lock.
template <typename HeldForAJob>
class MainStackExecutor : public sc_core::sc_module {
 public:
  explicit MainStackExecutor(const sc_core::sc_module_name& name)
      : sc_module(name) {
    SC_METHOD(RunJob);
    sensitive << job_posted_;
    dont_initialize();
  }

  // Runs `job` on the main stack, and returns once it is done. Call from a
  // SystemC thread process. If the job throws, the simulation is stopped
  // with that failure and Run() returns false.
  bool Run(std::function<void()> job) {
    // One job at a time: several threads can ask in the same delta cycle,
    // before the method process has had its turn.
    while (job_) wait(job_done_);
    job_ = std::move(job);
    job_posted_.notify();
    wait(job_done_);
    return succeeded_;
  }

 private:
  void RunJob() {
    {
      HeldForAJob held;
      try {
        job_();
        succeeded_ = true;
      } catch (...) {
        FailSimulation(std::current_exception());
        succeeded_ = false;
      }
      job_ = nullptr;
    }
    job_done_.notify();
  }

  std::function<void()> job_;
  bool succeeded_ = false;
  sc_core::sc_event job_posted_;
  sc_core::sc_event job_done_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_PLATFORM_MAIN_STACK_EXECUTOR_H_
