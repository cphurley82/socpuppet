#ifndef SOCPUPPET_MODELS_RUN_FREE_H_
#define SOCPUPPET_MODELS_RUN_FREE_H_

#include <algorithm>
#include <chrono>
#include <functional>
#include <optional>
#include <vector>

#include <systemc>
#include <tlm>

#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/platform/platform.h"

namespace socpuppet {

// Far ends outside the simulation that a run keeps up with beside its
// bridges: a QEMU guest's sockets, say. They are Python's to look after
// (`PumpedFarEnd`, python/socpuppet/pump.py), and this is what a run needs
// of them.
struct FarEndsOutside {
  // What an idle run waits on.
  struct Wait {
    // Descriptors, any of which ends the wait by becoming readable.
    std::vector<int> descriptors;
    // The longest the wait may be, even if none does.
    std::chrono::steady_clock::duration at_most;
  };

  // Takes what has come from them into the platform, and brings them up to
  // date with it, without waiting. Whether anything had come.
  std::function<bool()> look;
  std::function<Wait()> what_to_wait_on;
  // How long on the wall a run that works goes between two looks.
  std::chrono::steady_clock::duration look_every;
  // And how long while a far end is talking, which it is taken to be for
  // `look_every` after something came from it.
  std::chrono::steady_clock::duration look_every_while_talking;
};

namespace run_free_detail {

using Clock = std::chrono::steady_clock;

// The sooner of `until`, if there is one, and `latest`.
inline Clock::time_point Sooner(std::optional<Clock::time_point> until,
                                Clock::time_point latest) {
  return until ? std::min(*until, latest) : latest;
}

// The far ends outside the simulation, if a run has any: when it looks at
// them, and how it waits for what comes from them or from a bridge.
class OutsideLooks {
 public:
  explicit OutsideLooks(const std::optional<FarEndsOutside>& outside)
      : outside_(outside) {}

  // Looks at the far ends outside, if it is time to. Whether anything had
  // come.
  bool Look() {
    looked_ = outside_ && Clock::now() >= look_again_;
    if (!looked_) return false;
    const bool something_came = outside_->look();
    const Clock::time_point now = Clock::now();
    if (something_came) talking_until_ = now + outside_->look_every;
    // What came is not all: the platform's answer to it is to be put out.
    look_again_ =
        something_came
            ? Clock::time_point{}
            : now + (now < talking_until_ ? outside_->look_every_while_talking
                                          : outside_->look_every);
    return something_came;
  }

  // Waits for what comes, from a bridge or from outside, until `until` at the
  // latest if given. ⚠️ What the platform did since the last look is put out
  // before a wait: if this time round had no look, the next has, and waits.
  void WaitForWhatComes(ProcessBridges& bridges,
                        std::optional<Clock::time_point> until = {}) {
    if (!outside_) {
      bridges.WaitForWhatComes(until);
      return;
    }
    if (looked_) {
      const auto [descriptors, at_most] = outside_->what_to_wait_on();
      const Clock::time_point latest = Clock::now() + at_most;
      bridges.WaitForWhatComes(Sooner(until, latest), descriptors);
    }
    look_again_ = {};
  }

 private:
  const std::optional<FarEndsOutside>& outside_;
  // When the far ends outside are next looked at: now, to begin with.
  Clock::time_point look_again_;
  // Until when they are taken to be talking: something came from one.
  Clock::time_point talking_until_;
  bool looked_ = false;
};

// The idle moment a run is waiting for, if it is.
class IdleTime {
 public:
  // When on the wall the next thing `platform` has to do is due, if the gap
  // to it is idle time and the wall is not there yet; nothing if it is to
  // be done now. `platform` has something to do.
  std::optional<Clock::time_point> DueOnTheWall(Platform& platform) {
    const std::optional<sc_core::sc_time> gap = platform.TimeToNextActivity();
    const sc_core::sc_time now = sc_core::sc_time_stamp();
    // The clock has moved on since: that moment's wait is over.
    if (waited_for_ && waited_for_->moment <= now) waited_for_.reset();
    // A busy hart is due again within its quantum, or a little past it.
    const sc_core::sc_time busy_within =
        2 * tlm::tlm_global_quantum::instance().get();
    if (!gap || *gap <= busy_within) return std::nullopt;
    const sc_core::sc_time moment = now + *gap;
    if (!waited_for_ || waited_for_->moment != moment) {
      waited_for_ = Moment{
          .moment = moment,
          .due = Clock::now() +
                 std::chrono::ceil<Clock::duration>(
                     std::chrono::duration<double>(gap->to_seconds())),
      };
    }
    if (Clock::now() < waited_for_->due) return waited_for_->due;
    return std::nullopt;
  }

 private:
  // The idle moment being waited for, and when on the wall it is due.
  struct Moment {
    sc_core::sc_time moment;
    Clock::time_point due;
  };
  std::optional<Moment> waited_for_;
};

// When a wait that begins now is over at the latest: at `until`, if given,
// and no later than `platform` lets a run wait without running the kernel
// (Platform::LongestWaitOnTheWall). Nothing, if it may last for ever.
inline std::optional<Clock::time_point> NoLaterThanThePlatformAllows(
    const Platform& platform, std::optional<Clock::time_point> until = {}) {
  const auto longest = platform.LongestWaitOnTheWall();
  if (!longest) return until;
  return Sooner(until, Clock::now() + *longest);
}

}  // namespace run_free_detail

// Runs `platform` free: as fast as it can while it works, with no regard
// for the clocks of the processes its process bridges join it to, reading
// the bridges' pipes as it goes so that the far ends are answered. Once
// `done()`, it says goodbye across every bridge and runs on until every far end
// has said goodbye too. ⚠️ `done()` promises that nothing here will cross a
// bridge again: a far end may leave once each of its own has said goodbye. 💡 A
// process whose own work is done may still be asked: the far ends' work goes
// on, and may cross to it.
//
// ⚠️ Throws std::runtime_error, naming the bridge's end, if a far end goes
// away mid-run or sets a wire its end does not have
// (ProcessBridges::ThrowWhatWentWrong).
//
// 🎓 Idle time passes as the wall's does. A gap to the next thing due that is
// longer than twice the global quantum is idle time, since a busy hart is due
// again within its quantum, or a little past it (QBox's, a quantum and 96 ns in
// the disk test): twice the quantum leaves room for that. The run waits idle
// time out on the wall, for as long as the gap is, or until something comes
// through a pipe, as QEMU's `-icount sleep=on` does with a guest that is idle.
// Else a firmware that sleeps from one timer to the next would leap from each
// to the next, hours ahead of its far ends in a moment and past the end of
// SystemC's time in seconds. Anything due within twice the quantum runs at
// once, however far ahead of the wall the clock is, so a process that works is
// never held, and one slower than the wall owes nothing. What a far end asks
// during the wait is answered without putting off the moment waited for: its
// wall deadline holds until the clock moves on. ⚠️ With a global quantum of
// zero, every gap is idle time, so the clock moves no faster than the wall's;
// with one shorter than a busy hart's overshoot (QBox's 96 ns), a busy hart is
// held to the wall.
//
// With nothing due, it waits for the pipes without spinning. 🎓 Before the
// kernel's first run its processes are ready to start, which is something
// due: a process that took that for idle would wait to be asked, and two
// such would wait for each other for ever (the blade spike's hang).
//
// 🐧 With far ends `outside` the simulation, it looks at them before each time
// it asks `done()` when it has been idle, and every `look_every` while it
// works, and what comes from one ends an idle wait as what comes through a pipe
// does. `done()` is then asked at least as often as the longest wait they
// allow. 🎓 One that asks and waits for its answer, as a QEMU guest does with
// each register it reads, asks again as soon as it is answered: so while one
// is talking, the looks come every `look_every_while_talking`.
//
// 🎓 A debugger comes through no pipe: what it says to a CPU's GDB server is
// heard as the kernel next runs. So while a debugger may stop a CPU, the run
// waits only as long at a time as the platform allows
// (Platform::LongestWaitOnTheWall), and goes round again: Ctrl-C in GDB is
// answered while the firmware sleeps, not at its next timer. ⚠️ Such a run
// with nothing scheduled and nothing that can come through a pipe waits
// for the debugger, going round as often, where one without a debugger
// throws, as nothing will come (ProcessBridges::WaitForWhatComes). Nothing
// here is called on a debugger's thread: the wait is short, not woken.
//
// ⚠️ Neither `done()` nor a look at the far ends outside may schedule
// something in the kernel every time it is called: a round that finished a
// moment does not wait (below), so an idle run would go round without sleeping
// until its next timer.
inline void RunFree(Platform& platform, ProcessBridges& bridges,
                    const std::function<bool()>& done,
                    const std::optional<FarEndsOutside>& outside = {}) {
  run_free_detail::OutsideLooks far_ends_outside(outside);
  run_free_detail::IdleTime idle;
  // ⚠️ One loop, so that the goodbyes are said and what has come is taken
  // before it can wait: a far end in this process, whose goodbye comes
  // through an in-process pipe, gives nothing to wait on.
  bool said_goodbye = false;
  for (;;) {
    const bool came_from_outside = far_ends_outside.Look();
    if (!said_goodbye && done()) {
      bridges.SayGoodbye();
      said_goodbye = true;
    }
    const bool something_came = bridges.TakeWhatHasCome() || came_from_outside;
    bridges.ThrowWhatWentWrong();
    if (said_goodbye && bridges.EveryFarEndHasSaidGoodbye()) return;
    // ⚠️ What came may be what `done()` waits for, a far end's goodbye say,
    // which nothing else will come after: it is looked at before waiting.
    if (!platform.HasActivity()) {
      if (!something_came) {
        far_ends_outside.WaitForWhatComes(
            bridges, run_free_detail::NoLaterThanThePlatformAllows(platform));
      }
      continue;
    }
    // ⚠️ What finishing this moment does may be what `done()` waits for
    // too: a round that finished one does not wait. 🎓 One is left when
    // something other than this loop's look took what came: a debugger's
    // access across a bridge takes all that comes while it waits for its
    // reply, and leaves a far end's request for the kernel.
    const bool finished_a_moment = platform.FinishThisMoment();
    if (const auto due = idle.DueOnTheWall(platform)) {
      if (!something_came && !finished_a_moment) {
        far_ends_outside.WaitForWhatComes(
            bridges,
            run_free_detail::NoLaterThanThePlatformAllows(platform, due));
      }
      continue;
    }
    platform.Step();
  }
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_RUN_FREE_H_
