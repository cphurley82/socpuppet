#ifndef SOCPUPPET_PLATFORM_DEBUGGED_CPUS_H_
#define SOCPUPPET_PLATFORM_DEBUGGED_CPUS_H_

namespace socpuppet {

// What a run needs to know of the CPUs that have a debugger: a CPU says it
// here, and Platform reads it.

// How many CPUs are stopped in a debugger with simulated time held with
// them. 🎓 While one is, the kernel has nothing scheduled and waits for
// something from outside it, the debugger's next word: that is not the run
// being over, and whoever asks the kernel what comes next waits with it. A
// CPU that holds the clock counts itself here while it does, and Platform
// reads it, on the one thread that runs the kernel. One count per process,
// as there is one kernel.
inline int& CpusHoldingTheClock() {
  static int count = 0;
  return count;
}

// How many CPUs a debugger may stop: each with a GDB server counts itself
// here for as long as it lives (ACpuADebuggerMayStop). 🎓 A debugger speaks
// on a thread of its own, and the kernel hears it when it next runs. A run
// that is waiting on the wall is not running the kernel, so while this is
// not zero it waits only a little at a time (Platform::LongestWaitOnTheWall).
// One count per process, as there is one kernel.
//
// ⚠️ Threads: a CPU writes the count as it is made and as it is destroyed,
// with its platform, and a run reads it on the thread that runs the kernel.
// A platform is built before it runs and destroyed after, so the two never
// meet, and the count is a plain int. No debugger's thread reads or writes
// it, or calls anything of a run's: there is no wake for one to call, only
// a wait that is short. What a debugger's thread does do is its own
// project's: QBox asks for SystemC's thread with async_request_update(),
// which is made to be called from another thread, and DBT-RISE notifies an
// event, which is not (docs/upstream.md).
inline int& CpusADebuggerMayStop() {
  static int count = 0;
  return count;
}

// One CPU a debugger may stop, counted for as long as this lives.
class ACpuADebuggerMayStop {
 public:
  ACpuADebuggerMayStop() { ++CpusADebuggerMayStop(); }
  ~ACpuADebuggerMayStop() { --CpusADebuggerMayStop(); }
  ACpuADebuggerMayStop(const ACpuADebuggerMayStop&) = delete;
  ACpuADebuggerMayStop& operator=(const ACpuADebuggerMayStop&) = delete;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_PLATFORM_DEBUGGED_CPUS_H_
