#ifndef SOCPUPPET_PLATFORM_MAIN_STACK_EXECUTOR_H_
#define SOCPUPPET_PLATFORM_MAIN_STACK_EXECUTOR_H_

#include <deque>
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
    sensitive << job_handed_;
    dont_initialize();
  }

  // Runs `job` on the main stack, and returns once it is done. Call from a
  // SystemC thread process. If the job throws, the simulation is stopped
  // with that failure and Run() returns false. Jobs run in the order they
  // are handed over, except that a thread whose job is done hands over its
  // next before a waiting thread has its turn.
  bool Run(std::function<void()> job) {
    WaitForATurn();
    job_ = std::move(job);
    job_handed_.notify();
    wait(job_done_);
    return succeeded_;
  }

 private:
  // One job at a time: several threads can ask in the same delta cycle,
  // before the method process has had its turn. They wait in a line, and
  // only the one at its head is woken as each job is done. 🎓 Were they all
  // woken to see which goes next, a grid's 64 chips, each a script, would
  // be 64 wakings for each step of each.
  void WaitForATurn() {
    if (!job_) return;
    sc_core::sc_event my_turn;
    waiting_.push_back(&my_turn);
    // ⚠️ Woken, it may find another job already handed over, by the thread
    // whose job was done: it is then still first in line, and waits again.
    do {
      wait(my_turn);
    } while (job_);
    // Only the head of the line is ever woken.
    waiting_.pop_front();
  }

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
    // The thread whose job this was is woken first, and so goes on first:
    // the kernel (Accellera's) runs threads in the order they were woken.
    // 💡 So a thread does all it can before the next has a turn, and what it
    // does next may be what another process waits for.
    job_done_.notify();
    if (!waiting_.empty()) waiting_.front()->notify();
  }

  std::function<void()> job_;
  bool succeeded_ = false;
  sc_core::sc_event job_handed_;
  sc_core::sc_event job_done_;
  // The line: each waiting thread's own event, which is on its stack.
  std::deque<sc_core::sc_event*> waiting_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_PLATFORM_MAIN_STACK_EXECUTOR_H_
