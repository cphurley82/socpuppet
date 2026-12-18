#ifndef SOCPUPPET_CORE_PROCESS_BRIDGE_PIPE_H_
#define SOCPUPPET_CORE_PROCESS_BRIDGE_PIPE_H_

#include <vector>

#include "socpuppet/core/process_bridge_message.h"

namespace socpuppet {

// One end of what carries a process bridge's messages between its two
// ends, in order: an in-process pipe (core/in_process_pipe.h), or a socket
// between two processes (core/socket_pipe.h).
class ProcessBridgePipe {
 public:
  virtual ~ProcessBridgePipe() = default;

  // Sends a message to the far end.
  virtual void Send(const ProcessBridgeMessage& message) = 0;

  // Every message that has come whole since the last call, in order,
  // without waiting for any.
  virtual std::vector<ProcessBridgeMessage> TakeWhatHasCome() = 0;

  // Whether the far end has been seen to close its end, by the last
  // TakeWhatHasCome(): nothing more will come.
  virtual bool FarEndHasGone() const = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PROCESS_BRIDGE_PIPE_H_
