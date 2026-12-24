#ifndef SOCPUPPET_CORE_PROCESS_BRIDGE_PIPE_H_
#define SOCPUPPET_CORE_PROCESS_BRIDGE_PIPE_H_

#include <optional>
#include <vector>

#include "socpuppet/core/process_bridge_message.h"

namespace socpuppet {

// One end of what carries a process bridge's messages between its two
// ends, in order: an in-process pipe (core/in_process_pipe.h), a socket
// between two processes (core/socket_pipe.h), or SIL Kit between two
// processes, in a build with it (core/silkit_pipe.h).
class ProcessBridgePipe {
 public:
  virtual ~ProcessBridgePipe() = default;

  // Sends a message to the far end. ⚠️ A send that would wait for room may
  // take what has come meanwhile, which the descriptor then no longer
  // shows: take what has come after the last send, before waiting on it.
  virtual void Send(const ProcessBridgeMessage& message) = 0;

  // Every message that has come whole since the last call, in order,
  // without waiting for any.
  virtual std::vector<ProcessBridgeMessage> TakeWhatHasCome() = 0;

  // A descriptor that becomes readable when something comes, for a process
  // with nothing else to do to wait on. Nothing, if what comes is sent from
  // this process, which cannot send while it waits. 💡 A pipe that is read
  // by a thread of its own, as SIL Kit's is, gives one that thread makes
  // readable.
  virtual std::optional<int> Descriptor() const = 0;

  // A descriptor that says whether anything has come: while it is not
  // readable, nothing has, and TakeWhatHasCome would give nothing. 💡 So
  // one question to the system about many pipes' descriptors at once
  // (core/readable_descriptors.h) spares a look at each. Nothing, when the
  // pipe cannot promise that now: it is then looked at itself. A pipe
  // names the same descriptor each time it names one, open for as long as
  // the pipe is. ⚠️ It stops naming one only in a Send: whoever holds
  // many pipes asks after each send, even one that throws, and after each
  // TakeWhatHasCome of a pipe that named none, not at every look
  // (models/process_bridge_end.h).
  virtual std::optional<int> ReadableIfAnythingHasCome() const {
    return std::nullopt;
  }

  // Whether the far end has closed its end, its process gone: nothing more
  // will come from it, and nothing sent reaches it.
  virtual bool FarEndHasGone() const = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PROCESS_BRIDGE_PIPE_H_
