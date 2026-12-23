#include "socpuppet/platform/main_stack_executor.h"

#include <functional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>

#include "socpuppet/platform/failure.h"

namespace socpuppet {

namespace {

using testing::UnorderedElementsAre;

// What a test's executor holds for a job: it counts, in `held`, how many of
// it there are.
struct CountedWhileHeld {
  CountedWhileHeld() { ++held; }
  ~CountedWhileHeld() { --held; }
  CountedWhileHeld(const CountedWhileHeld&) = delete;
  CountedWhileHeld& operator=(const CountedWhileHeld&) = delete;
  static inline int held = 0;
};

using Executor = MainStackExecutor<CountedWhileHeld>;

// An executor, and thread processes that each do `thread_does` with it and
// their own number, all started at the same time. Runs until none of them
// has anything left to do.
struct ThreadsWithAnExecutor {
  ThreadsWithAnExecutor(
      int threads, const std::function<void(Executor&, int)>& thread_does) {
    for (int thread = 0; thread < threads; ++thread) {
      sc_core::sc_spawn([&, thread] { thread_does(executor, thread); },
                        ("thread" + std::to_string(thread)).c_str());
    }
    sc_core::sc_start();
  }

  Executor executor{"executor"};
};

// One such thread.
struct AThreadWithAnExecutor : ThreadsWithAnExecutor {
  explicit AThreadWithAnExecutor(
      const std::function<void(Executor&)>& thread_does)
      : ThreadsWithAnExecutor{1,
                              [&](Executor& its, int) { thread_does(its); }} {}
};

bool ThisIsAMethodProcess() {
  return sc_core::sc_get_current_process_handle().proc_kind() ==
         sc_core::SC_METHOD_PROC_;
}

}  // namespace

TEST(WhenAThreadHandsTheExecutorAJob, TheJobRunsInAMethodProcess) {
  bool ran_in_a_method_process = false;

  AThreadWithAnExecutor fixture{[&](Executor& executor) {
    executor.Run([&] { ran_in_a_method_process = ThisIsAMethodProcess(); });
  }};

  // 🎓 The kernel calls a method process on the stack of whoever called
  // sc_start(): the main stack, where a thread process has one of its own.
  EXPECT_TRUE(ran_in_a_method_process);
}

TEST(WhenAThreadHandsTheExecutorAJob, TheJobIsDoneWhenTheThreadGoesOn) {
  bool done_when_the_thread_went_on = false;

  AThreadWithAnExecutor fixture{[&](Executor& executor) {
    bool done = false;
    executor.Run([&] { done = true; });
    done_when_the_thread_went_on = done;
  }};

  EXPECT_TRUE(done_when_the_thread_went_on);
}

TEST(WhenAThreadHandsTheExecutorAJob, ItTakesNoSimulatedTimeAndNoDeltaCycle) {
  sc_core::sc_time took = sc_core::sc_max_time();
  sc_dt::uint64 delta_cycles = ~sc_dt::uint64{0};

  AThreadWithAnExecutor fixture{[&](Executor& executor) {
    const sc_core::sc_time before = sc_core::sc_time_stamp();
    const sc_dt::uint64 cycles_before = sc_core::sc_delta_count();
    executor.Run([] {});
    took = sc_core::sc_time_stamp() - before;
    delta_cycles = sc_core::sc_delta_count() - cycles_before;
  }};

  EXPECT_EQ(took, sc_core::SC_ZERO_TIME);
  EXPECT_EQ(delta_cycles, 0U);
}

TEST(WhenAThreadHandsTheExecutorAJob, WhatTheJobNeedsIsHeldWhileItRuns) {
  int held_during_the_job = 0;
  int held_after_it = 0;

  AThreadWithAnExecutor fixture{[&](Executor& executor) {
    executor.Run([&] { held_during_the_job = CountedWhileHeld::held; });
    held_after_it = CountedWhileHeld::held;
  }};

  EXPECT_EQ(held_during_the_job, 1);
  EXPECT_EQ(held_after_it, 0);
}

TEST(WhenAJobThrows, TheThreadIsToldItFailedAndTheRunEndsWithWhatWasThrown) {
  bool succeeded = true;

  AThreadWithAnExecutor fixture{[&](Executor& executor) {
    succeeded = executor.Run([] { throw std::runtime_error("the job's"); });
  }};

  EXPECT_FALSE(succeeded);
  EXPECT_THROW(RethrowParkedFailure(), std::runtime_error);
}

TEST(WhenAJobThrows, AnotherThreadsJobOfTheSameTurnIsStillRun) {
  std::vector<std::string> ended;

  ThreadsWithAnExecutor fixture{
      2, [&](Executor& executor, int thread) {
        const bool succeeded = executor.Run([thread] {
          if (thread == 0) throw std::runtime_error("thread 0's");
        });
        ended.push_back("thread " + std::to_string(thread) +
                        (succeeded ? " succeeded" : " failed"));
      }};

  EXPECT_THAT(ended,
              UnorderedElementsAre("thread 0 failed", "thread 1 succeeded"));
}

}  // namespace socpuppet
