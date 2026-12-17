#ifndef SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_
#define SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_

#include <algorithm>
#include <cstdint>
#include <map>
#include <span>
#include <utility>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

class ProcessBridgeEnd;

// Every process bridge end in this process. 💡 A process is one thread:
// nothing else reads the ends' pipes, so whoever is waiting reads them all,
// takes what has come, and answers the far ends' requests.
class ProcessBridges {
 public:
  // For an end: its pipe is read by whoever waits from now on.
  void Add(ProcessBridgeEnd& end) { ends_.push_back(&end); }

  // Takes what has come through every pipe: replies are put by for the
  // ends that wait for them, and the far ends' requests are answered.
  void TakeWhatHasCome();

 private:
  std::vector<ProcessBridgeEnd*> ends_;
};

// One end of a process bridge: a connection whose two ends are in two
// processes, each with its own SystemC kernel, joined by a pipe.
//
//   this process                                     the far process
//   target ─▶ a request through the pipe ══▶ the far end's initiator
//   initiator ◀── the far end's requests ◀══ the far end's target
//
// A transaction made at `target` is made at the far end's `initiator`, at
// the same address and with the same data, and its response comes back:
// so a board's two SoCs look the same to their models whether they are
// joined in one kernel or by a bridge.
class ProcessBridgeEnd : public sc_core::sc_module {
 public:
  // Transactions from this process, to be made in the far one.
  tlm_utils::simple_target_socket<ProcessBridgeEnd> target{"target"};
  // Transactions from the far process, made here.
  tlm_utils::simple_initiator_socket<ProcessBridgeEnd> initiator{"initiator"};

  ProcessBridgeEnd(const sc_core::sc_module_name& name, ProcessBridgePipe& pipe,
                   ProcessBridges& bridges)
      : sc_module(name), pipe_(pipe), bridges_(bridges) {
    target.register_b_transport(this, &ProcessBridgeEnd::b_transport);
    bridges_.Add(*this);
  }

  // Takes what has come through the pipe: a reply is put by for the call
  // that waits for it, and a far end's request is answered.
  void TakeWhatHasCome() {
    for (Message& message : pipe_.TakeWhatHasCome()) {
      if (message.kind == Message::Kind::kReply) {
        replies_.emplace(message.id, std::move(message));
      } else {
        Answer(message);
      }
    }
  }

 private:
  using Message = ProcessBridgeMessage;

  // 🎓 The call waits for its reply on the stack: it reads the pipes, and
  // answers the far ends' requests, until the reply has come.
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& /*delay*/) {
    const std::uint64_t id = ++last_id_;
    const bool read = transaction.is_read();
    const std::uint32_t length = transaction.get_data_length();
    pipe_.Send(
        {.kind = Message::Kind::kRequest,
         .command = read ? Message::Command::kRead : Message::Command::kWrite,
         .address = transaction.get_address(),
         .length = length,
         .id = id,
         .data = read ? std::vector<std::uint8_t>{}
                      : std::vector<std::uint8_t>(
                            transaction.get_data_ptr(),
                            transaction.get_data_ptr() + length)});
    auto reply = replies_.end();
    while ((reply = replies_.find(id)) == replies_.end()) {
      bridges_.TakeWhatHasCome();
    }
    if (read) {
      std::ranges::copy(reply->second.data, transaction.get_data_ptr());
    }
    transaction.set_response_status(
        static_cast<tlm::tlm_response_status>(reply->second.status));
    replies_.erase(reply);
  }

  // Makes the far end's transaction here and sends its reply.
  void Answer(Message& request) {
    const bool read = request.command == Message::Command::kRead;
    std::vector<std::uint8_t> data =
        read ? std::vector<std::uint8_t>(request.length)
             : std::move(request.data);
    const tlm::tlm_response_status status = Transport(
        initiator, read ? tlm::TLM_READ_COMMAND : tlm::TLM_WRITE_COMMAND,
        request.address, std::span{data});
    pipe_.Send({.kind = Message::Kind::kReply,
                .status = static_cast<std::int8_t>(status),
                .id = request.id,
                .data = read ? std::move(data) : std::vector<std::uint8_t>{}});
  }

  ProcessBridgePipe& pipe_;
  ProcessBridges& bridges_;
  std::uint64_t last_id_ = 0;
  // Replies that have come, by the id of the request they answer.
  std::map<std::uint64_t, Message> replies_;
};

inline void ProcessBridges::TakeWhatHasCome() {
  for (ProcessBridgeEnd* end : ends_) end->TakeWhatHasCome();
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_
