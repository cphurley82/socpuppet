#ifndef SOCPUPPET_CORE_SPIN_BEFORE_SLEEPING_H_
#define SOCPUPPET_CORE_SPIN_BEFORE_SLEEPING_H_

#include <sys/resource.h>

#include <cstdint>
#include <functional>
#include <utility>

namespace socpuppet {

// How many times so far the system has taken the calling thread's core
// from it for another program: a preemption, which getrusage counts as an
// involuntary context switch. 🎓 A thread that sleeps of its own accord is
// not preempted, so the count stands still on a machine with cores to
// spare, and climbs where more programs want cores than there are.
inline std::int64_t PreemptionsOfThisThread() {
  rusage usage{};
#ifdef RUSAGE_THREAD
  ::getrusage(RUSAGE_THREAD, &usage);
#else
  // macOS counts for the process alone: its other threads' are in it.
  ::getrusage(RUSAGE_SELF, &usage);
#endif
  return usage.ru_nivcsw;
}

// Whether a wait for another process's reply is to spin before it sleeps,
// learnt from how this process's spins have gone.
//
// 🎓 A reply from a process with a core of its own comes within
// microseconds, sooner than the system puts a sleeper to sleep and wakes it
// again, so a wait that looks again and again for a moment first, a spin,
// is the quicker. Where processes outnumber cores it is the slower: the
// core it spins on is one the process that answers is waiting for. Which
// of the two a process is in is not its to count, since a machine's cores
// are wanted by programs it knows nothing of, but two things tell it. A
// spin that ends with no reply was for nothing; and a process that has
// just been preempted is on a machine whose cores are wanted.
//
// So: a spin in vain counts against spinning if it is one of the
// `kBlamedOnAPreemption` that follow a preemption, and otherwise it is put
// down to an answerer that was busy, which costs nobody a core. After
// `kInVainBeforeResting` that count, running, the next `kRest` waits sleep
// at once; then one spins again, to see, and if that one counts too the
// process rests again. ⚠️ What follows a preemption is used up by spins in
// vain alone, so it outlasts a rest: one preemption can rest a process
// more than once.
//
// 💡 The three figures are measured ones
// (spikes/faster-simulations/README.md): on a machine of 12 threads they
// keep 2, 8 and 12 processes within 2% of always spinning, which is a
// fifth and more quicker there than never spinning; and where processes
// outnumber cores, 17 on 12 threads or 8 on 4, they answer 6 to 15% sooner
// than always spinning does.
class SpinBeforeSleeping {
 public:
  // `preemptions` says how often the thread that waits has been preempted
  // so far. It is asked only after a spin in vain, which a sleep follows
  // anyway: a spin that brings its reply costs no call to the system.
  explicit SpinBeforeSleeping(
      std::function<std::int64_t()> preemptions = PreemptionsOfThisThread)
      : preemptions_(std::move(preemptions)),
        preemptions_seen_(preemptions_()) {}

  // Whether the wait about to begin is to spin before it sleeps: asked once
  // for each wait, since one that is not to spin is one of a rest. A wait
  // that does spin says how it went (Spun).
  bool ShouldSpin() {
    if (resting_ == 0) return true;
    // The spin tried after a rest is on trial: one in vain rests again.
    if (--resting_ == 0) in_vain_ = kInVainBeforeResting - 1;
    return false;
  }

  // What became of a spin: whether the reply came before the wait had to
  // sleep for it.
  void Spun(bool the_reply_came_meanwhile) {
    if (the_reply_came_meanwhile) {
      in_vain_ = 0;
      return;
    }
    if (const std::int64_t preemptions = preemptions_();
        preemptions != preemptions_seen_) {
      preemptions_seen_ = preemptions;
      blamed_on_a_preemption_ = kBlamedOnAPreemption;
    }
    if (blamed_on_a_preemption_ == 0) {
      // The answerer was busy, and nobody else wanted this core.
      in_vain_ = 0;
      return;
    }
    --blamed_on_a_preemption_;
    if (++in_vain_ >= kInVainBeforeResting) resting_ = kRest;
  }

  // How many spins running bring no reply before the next wait does not
  // spin. One says little: the process that answers may have been busy.
  static constexpr int kInVainBeforeResting = 2;
  // How many waits sleep at once before one spins again, to see.
  static constexpr int kRest = 64;
  // How many spins in vain after a preemption are put down to it.
  static constexpr int kBlamedOnAPreemption = 4;

 private:
  std::function<std::int64_t()> preemptions_;
  // How often the thread had been preempted at its last spin in vain, or
  // when this began.
  std::int64_t preemptions_seen_;
  // How many more spins in vain are put down to the last preemption.
  int blamed_on_a_preemption_ = 0;
  // How many spins that count have ended with no reply, running.
  int in_vain_ = 0;
  // How many waits are still to sleep at once.
  int resting_ = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SPIN_BEFORE_SLEEPING_H_
