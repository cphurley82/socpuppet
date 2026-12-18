#ifndef SOCPUPPET_CORE_SILKIT_PIPE_H_
#define SOCPUPPET_CORE_SILKIT_PIPE_H_

#include <memory>
#include <string>

#include "socpuppet/core/process_bridge_pipe.h"

namespace socpuppet {

namespace silkit_pipe_detail {
// The participant SIL Kit made, shared by its pipes (core/silkit_pipe.cpp).
struct Joined;
}  // namespace silkit_pipe_detail

// 🎓 This process as one of Vector's SIL Kit participants: a simulation
// among others that talk through SIL Kit. A registry, a program of its own
// found at a URI (`silkit://host:port`), introduces the participants to each
// other, and they then talk directly, by a local socket on one machine and
// by TCP between machines. A process joins once, and its pipes share it.
//
// ⚠️ SIL Kit has threads of its own, which take what comes: a pipe hands it
// to the thread that reads the pipe through a descriptor it makes readable.
// So a process with SIL Kit's pipes is not one thread, and each of SIL Kit's
// threads may want a core.
class SilKitParticipant {
 public:
  // Joins the simulation whose registry is at `registry_uri`, as `name`:
  // no other participant of that simulation may have it. ⚠️ Throws
  // std::runtime_error, saying so, if the registry cannot be reached.
  SilKitParticipant(const std::string& name, const std::string& registry_uri);
  ~SilKitParticipant();

  SilKitParticipant(const SilKitParticipant&) = delete;
  SilKitParticipant& operator=(const SilKitParticipant&) = delete;

  // This participant's end of the pipe called `link` to the participant
  // `far`, whose own end is its PipeTo(this one's name, `link`). The link's
  // name tells apart two pipes between the same two participants, as a
  // placed board's two links between two processes. It may outlive this
  // participant.
  std::unique_ptr<ProcessBridgePipe> PipeTo(const std::string& far,
                                            const std::string& link);

 private:
  std::shared_ptr<silkit_pipe_detail::Joined> joined_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SILKIT_PIPE_H_
