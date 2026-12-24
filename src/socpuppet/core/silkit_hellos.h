#ifndef SOCPUPPET_CORE_SILKIT_HELLOS_H_
#define SOCPUPPET_CORE_SILKIT_HELLOS_H_

#include <atomic>
#include <functional>
#include <utility>

namespace socpuppet {

// The hellos of one end of a SIL Kit pipe (core/silkit_pipe.h): how each
// end learns that the other is listening.
//
// 🎓 SIL Kit drops what is published before the far end's subscriber is
// known. So each end says hello, and sends nothing of the bridge's until
// the far end's hello says it has heard this end's. A publisher keeps its
// last message for a subscriber that comes later, so the last hello reaches
// a far end however late it listens: the last an end has said has to say
// all the earlier ones did, whether this end has heard the far end.
//
// Two threads say an end's hellos: the one that makes the pipe says the
// first, and SIL Kit's, which hears the far end, answers. No lock is held
// while one is said: SIL Kit's thread may be the one that sends it.
class SilKitHellos {
 public:
  // `say` publishes a hello, which says whether this end has heard the far
  // end. It is called from either thread.
  explicit SilKitHellos(std::function<void(bool heard)> say)
      : say_(std::move(say)) {}

  // This end is listening: says its first hello.
  //
  // ⚠️ The far end's hello may come meanwhile, on SIL Kit's thread, and its
  // answer be said before this one: then a far end that listens late would
  // get this one alone, never learn that it was heard, and wait for good.
  // So this end says hello again if it has heard the far end by the time
  // its first is said, and the last hello it says is one that says so.
  void Listening() {
    const bool heard = heard_;
    say_(heard);
    if (!heard && heard_) say_(true);
  }

  // A hello has come from the far end, which says whether it has heard this
  // end, and this returns that. It is answered while the far end has not
  // heard this end, and once when it first has: then each has heard the
  // other.
  bool Came(bool heard_here) {
    const bool first = !heard_.exchange(true);
    if (first || !heard_here) say_(true);
    return heard_here;
  }

 private:
  std::function<void(bool heard)> say_;
  // Whether a hello has come from the far end.
  std::atomic<bool> heard_ = false;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SILKIT_HELLOS_H_
