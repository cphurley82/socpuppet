#ifndef SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_
#define SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_

#include <poll.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <format>
#include <map>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/models/process_bridge_extensions.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

class ProcessBridgeEnd;

// Every process bridge end in this process. 💡 A process is one thread,
// and no thread of its own reads the ends' pipes: whoever is waiting reads
// them all, a call waiting on its reply or the loop that runs the platform
// (models/run_free.h).
class ProcessBridges {
 public:
  // For an end: its pipe is read with the others' from now on.
  void Add(ProcessBridgeEnd& end) { ends_.push_back(&end); }

  // Takes what has come through every pipe: replies are put by for the
  // calls that wait for them, and the far ends' requests for answering.
  // Whether anything had come.
  bool TakeWhatHasCome();

  // Answers, in the calling process, the far ends' requests that have
  // come: what a call waiting on its reply does, since the far end may be
  // waiting on its own reply to one of them.
  // Answers the far ends' requests that have come; whether there were any.
  bool AnswerWhatWasAsked();

  // Tells every far end that this process will make no more requests.
  void SayGoodbye();

  // ⚠️ Throws std::runtime_error, naming the bridge, if a far end has gone
  // mid-run: a crossing to it has failed, or would.
  void ThrowIfAFarEndWentAway() const;

  // Whether every far end has said goodbye: none will make another
  // request.
  bool EveryFarEndHasSaidGoodbye() const;

  // Waits, without spinning, until something may have come through a pipe
  // that another process sends on, from a far end that has not gone. ⚠️
  // Throws if every far end is in this process or has gone, as nothing can
  // come.
  void WaitForWhatComes() const;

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

  // `extensions` are what the link the bridge stands in for carries beyond
  // its transactions' address and bytes, and are the same at both ends.
  ProcessBridgeEnd(const sc_core::sc_module_name& name, ProcessBridgePipe& pipe,
                   ProcessBridges& bridges,
                   ProcessBridgeExtensions extensions = {})
      : sc_module(name),
        pipe_(pipe),
        bridges_(bridges),
        extensions_(std::move(extensions)) {
    target.register_b_transport(this, &ProcessBridgeEnd::b_transport);
    bridges_.Add(*this);
    SC_THREAD(AnswerWhenAsked);
  }

  // Tells the far end that this process will make no more requests.
  void SayGoodbye() {
    pipe_.Send({.kind = Message::Kind::kGoodbye, .data = {}});
  }

  // The pipe's descriptor to wait on, if it has one.
  std::optional<int> Descriptor() const { return pipe_.Descriptor(); }

  // Whether the far end has said goodbye.
  bool FarEndHasSaidGoodbye() const { return far_end_said_goodbye_; }

  // Whether the far end has gone, its process ended.
  bool FarEndHasGone() const { return pipe_.FarEndHasGone(); }

  // Whether it went mid-run: before it said goodbye, or with a crossing to
  // it still to come. A far end's goodbye promises it will ask nothing
  // more, not that it will answer nothing more.
  bool FarEndWentAwayMidRun() const {
    return pipe_.FarEndHasGone() &&
           (!far_end_said_goodbye_ || a_crossing_found_it_gone_);
  }

  // Takes what has come through the pipe: a reply is put by for the call
  // that waits for it, and a far end's request is answered by this end's
  // own process once the kernel runs, unless a waiting call answers it
  // first. ⚠️ A transaction is made in a process: a model may wait in it,
  // or notify an event, and neither works from outside one. Whether
  // anything had come.
  bool TakeWhatHasCome() {
    std::vector<Message> come = pipe_.TakeWhatHasCome();
    for (Message& message : come) {
      if (message.kind == Message::Kind::kReply) {
        replies_.emplace(message.id, std::move(message));
      } else if (message.kind == Message::Kind::kGoodbye) {
        far_end_said_goodbye_ = true;
      } else {
        requests_.push_back(std::move(message));
        asked_.notify(sc_core::SC_ZERO_TIME);
      }
    }
    return !come.empty();
  }

  // Answers the far end's requests that have come, in the calling process.
  bool AnswerWhatWasAsked() {
    std::vector<Message> asked = std::exchange(requests_, {});
    for (Message& request : asked) Answer(request);
    return !asked.empty();
  }

 private:
  using Message = ProcessBridgeMessage;

  // 🎓 The call waits for its reply on the stack: it reads the pipes, and
  // answers the far ends' requests, until the reply has come. It spins a
  // little, as a reply often comes within microseconds, then sleeps until
  // something comes, so that a process sharing a core gives it back.
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& /*delay*/) {
    const bool read = transaction.is_read();
    const std::uint32_t length = transaction.get_data_length();
    // 🚧 A pointer into another process's memory means nothing here: no
    // DMI until memory is shared between processes. Said outright, as a
    // payload used before may still carry another target's hint.
    transaction.set_dmi_allowed(false);
    if (const std::optional<tlm::tlm_response_status> refusal =
            RefusalOf(transaction)) {
      transaction.set_response_status(*refusal);
      return;
    }
    std::optional<std::vector<std::uint8_t>> extensions =
        extensions_.BytesOf(transaction);
    if (!extensions) {
      // An extension the link does not carry: not sent without it.
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    const std::uint64_t id = ++last_id_;
    pipe_.Send(
        {.kind = Message::Kind::kRequest,
         .command = read ? Message::Command::kRead : Message::Command::kWrite,
         .address = transaction.get_address(),
         .length = length,
         .id = id,
         .data = read ? std::vector<std::uint8_t>{}
                      : std::vector<std::uint8_t>(
                            transaction.get_data_ptr(),
                            transaction.get_data_ptr() + length),
         .extensions = std::move(*extensions)});
    const auto stop_spinning =
        std::chrono::steady_clock::now() + kSpinBeforeSleeping;
    auto reply = replies_.end();
    for (;;) {
      const bool something_came = bridges_.TakeWhatHasCome();
      // ⚠️ An answer's send may have taken what came meanwhile (the pipe's
      // Send), which the pipe's descriptor no longer shows: only a round
      // that neither took nor answered anything may wait on it.
      const bool answered = bridges_.AnswerWhatWasAsked();
      if ((reply = replies_.find(id)) != replies_.end()) break;
      if (pipe_.FarEndHasGone()) {
        // Nothing more will come: the run ends with the error, by name
        // (ProcessBridges::ThrowIfAFarEndWentAway).
        a_crossing_found_it_gone_ = true;
        transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
        return;
      }
      if (!something_came && !answered &&
          std::chrono::steady_clock::now() >= stop_spinning) {
        bridges_.WaitForWhatComes();
      }
    }
    const Message& answer = reply->second;
    const auto status = static_cast<tlm::tlm_response_status>(answer.status);
    const bool bytes_to_copy = read && status == tlm::TLM_OK_RESPONSE;
    if (bytes_to_copy && answer.data.size() != length) {
      // ⚠️ The far end is another process: a reply that does not carry the
      // bytes asked for is not copied into a buffer of that many.
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
    } else {
      if (bytes_to_copy) {
        std::ranges::copy(answer.data, transaction.get_data_ptr());
      }
      transaction.set_response_status(status);
    }
    replies_.erase(reply);
  }

  // Why `transaction` cannot cross, if it cannot. What a transaction says
  // beyond its command, address and bytes is carried or refused, never
  // dropped: neither byte enables nor streaming cross yet.
  static std::optional<tlm::tlm_response_status> RefusalOf(
      const tlm::tlm_generic_payload& transaction) {
    if (!transaction.is_read() && !transaction.is_write()) {
      return tlm::TLM_COMMAND_ERROR_RESPONSE;
    }
    if (transaction.get_byte_enable_ptr() != nullptr) {
      return tlm::TLM_BYTE_ENABLE_ERROR_RESPONSE;
    }
    if (transaction.get_streaming_width() < transaction.get_data_length()) {
      return tlm::TLM_BURST_ERROR_RESPONSE;
    }
    // Not only saves a crossing: a larger write's frame would end the far
    // end's reader, not be answered.
    if (transaction.get_data_length() > kLargestProcessBridgeTransaction) {
      return tlm::TLM_BURST_ERROR_RESPONSE;
    }
    return std::nullopt;
  }

  void AnswerWhenAsked() {
    for (;;) {
      wait(asked_);
      AnswerWhatWasAsked();
    }
  }

  // Makes the far end's transaction here and sends its reply. A request for
  // more than the largest transaction, or a write whose bytes are not as
  // many as it says, is refused and not made.
  void Answer(Message& request) {
    const bool read = request.command == Message::Command::kRead;
    if (request.length > kLargestProcessBridgeTransaction) {
      Reply(request.id, tlm::TLM_BURST_ERROR_RESPONSE, {});
      return;
    }
    if (!read && request.data.size() != request.length) {
      Reply(request.id, tlm::TLM_GENERIC_ERROR_RESPONSE, {});
      return;
    }
    std::vector<std::uint8_t> data =
        read ? std::vector<std::uint8_t>(request.length)
             : std::move(request.data);
    tlm::tlm_generic_payload transaction;
    SetUpAccess(transaction,
                read ? tlm::TLM_READ_COMMAND : tlm::TLM_WRITE_COMMAND,
                request.address, std::span{data});
    // The transaction frees the extensions put on it, with itself.
    if (!extensions_.PutOn(request.extensions, transaction)) {
      Reply(request.id, tlm::TLM_GENERIC_ERROR_RESPONSE, {});
      return;
    }
    sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
    initiator->b_transport(transaction, delay);
    const tlm::tlm_response_status status = transaction.get_response_status();
    Reply(request.id, status,
          read ? std::move(data) : std::vector<std::uint8_t>{});
  }

  // Answers the far end's request `id` with `status`, and a read's bytes.
  void Reply(std::uint64_t id, tlm::tlm_response_status status,
             std::vector<std::uint8_t> data) {
    pipe_.Send({.kind = Message::Kind::kReply,
                .status = static_cast<std::int8_t>(status),
                .id = id,
                .data = std::move(data)});
  }

  // How long a call waiting for its reply spins before it sleeps: the blade
  // spike's figure, at which one thread a process was as fast as three.
  static constexpr std::chrono::microseconds kSpinBeforeSleeping{50};

  ProcessBridgePipe& pipe_;
  ProcessBridges& bridges_;
  ProcessBridgeExtensions extensions_;
  std::uint64_t last_id_ = 0;
  // Replies that have come, by the id of the request they answer.
  std::map<std::uint64_t, Message> replies_;
  // The far end's requests that have come and are not yet answered.
  std::vector<Message> requests_;
  // Notified when a request comes.
  sc_core::sc_event asked_;
  bool far_end_said_goodbye_ = false;
  bool a_crossing_found_it_gone_ = false;
};

inline bool ProcessBridges::TakeWhatHasCome() {
  bool something_came = false;
  for (ProcessBridgeEnd* end : ends_) {
    if (end->TakeWhatHasCome()) something_came = true;
  }
  return something_came;
}

inline bool ProcessBridges::AnswerWhatWasAsked() {
  bool answered = false;
  for (ProcessBridgeEnd* end : ends_) {
    if (end->AnswerWhatWasAsked()) answered = true;
  }
  return answered;
}

inline void ProcessBridges::ThrowIfAFarEndWentAway() const {
  for (const ProcessBridgeEnd* end : ends_) {
    if (!end->FarEndWentAwayMidRun()) continue;
    throw std::runtime_error(std::format(
        "The far end of the process bridge `{}` went away mid-run, before it "
        "said goodbye: its process ended, or closed its end of the pipe. "
        "What that process wrote last says why.",
        end->name()));
  }
}

inline void ProcessBridges::SayGoodbye() {
  for (ProcessBridgeEnd* end : ends_) end->SayGoodbye();
}

inline void ProcessBridges::WaitForWhatComes() const {
  std::vector<pollfd> pipes;
  for (const ProcessBridgeEnd* end : ends_) {
    // A closed socket is always readable: waiting on it would spin.
    if (end->FarEndHasGone()) continue;
    if (const std::optional<int> descriptor = end->Descriptor()) {
      pipes.push_back({.fd = *descriptor, .events = POLLIN, .revents = 0});
    }
  }
  if (pipes.empty()) {
    for (const ProcessBridgeEnd* end : ends_) {
      if (!end->FarEndHasGone()) continue;
      throw std::runtime_error(std::format(
          "This process waits for its process bridges' far ends, and the far "
          "end of `{}` has gone, so nothing will come: it would wait for "
          "ever. What it waits for needs that far end.",
          end->name()));
    }
    throw std::logic_error(
        "A process waits for its process bridges' far ends, and every one "
        "is in this process, so nothing will come: a call waiting for its "
        "reply, or a run waiting for its far ends, would wait for ever.");
  }
  while (::poll(pipes.data(), pipes.size(), -1) < 0) {
    if (errno == EINTR) continue;
    throw std::runtime_error(
        std::string("cannot wait for a process bridge's far ends: ") +
        std::strerror(errno));
  }
}

inline bool ProcessBridges::EveryFarEndHasSaidGoodbye() const {
  return std::ranges::all_of(ends_, [](const ProcessBridgeEnd* end) {
    return end->FarEndHasSaidGoodbye();
  });
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_
