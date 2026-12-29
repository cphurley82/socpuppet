#ifndef SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_
#define SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_

#include <poll.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <deque>
#include <format>
#include <limits>
#include <map>
#include <memory>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/core/readable_descriptors.h"
#include "socpuppet/core/spin_before_sleeping.h"
#include "socpuppet/models/process_bridge_extensions.h"
#include "socpuppet/models/tie_low.h"
#include "socpuppet/platform/failure.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

class ProcessBridgeEnd;

// Every process bridge end in this process. 💡 A process is one thread,
// and no thread of its own reads the ends' pipes: whoever is waiting reads
// them all, a call waiting on its reply or the loop that runs the platform
// (models/run_free.h). In step, a call waits in the kernel, and only the
// loop reads them, at each step's end (models/run_in_step.h).
class ProcessBridges {
 public:
  // `spin_policy` says whether this process's calls spin before they
  // sleep for a reply: the system's own count of preemptions tells it,
  // unless it is given one that is told otherwise.
  explicit ProcessBridges(SpinBeforeSleeping spin_policy = SpinBeforeSleeping())
      : spin_policy_(std::move(spin_policy)) {}

  // For an end: its pipe is read with the others' from now on. Its place
  // among them, to say which it is by (ReadAtEachLook).
  std::size_t Add(ProcessBridgeEnd& end) {
    const std::size_t place = ends_.size();
    ends_.push_back(&end);
    is_read_at_each_look_.push_back(true);
    read_at_each_look_.push_back(place);
    end_waits_on_.emplace_back();
    return place;
  }

  // For the end at `place`: its pipe no longer says by a descriptor
  // whether anything has come, a send through it having read some. It is
  // read at each look from the next on, until it says so again.
  void ReadAtEachLook(std::size_t place) {
    if (is_read_at_each_look_[place]) return;
    is_read_at_each_look_[place] = true;
    read_at_each_look_.push_back(place);
  }

  // Takes what has come through every pipe: replies are put by for the
  // calls that wait for them, and the far ends' requests for answering; in
  // step, held until their mark is released. Whether anything had come.
  bool TakeWhatHasCome();

  // Answers, in the calling process, the far ends' requests that have
  // come, or only debuggers' if `debuggers_only`: what a call waiting on
  // its reply does, since the far end may be waiting on its own reply to
  // one of them. Whether it answered any.
  bool AnswerWhatWasAsked(bool debuggers_only = false);

  // Tells every far end that this process will make no more requests.
  void SayGoodbye();

  // From now on the ends are in step (models/run_in_step.h): what comes
  // from a far end is held until the mark that follows it is released, and
  // a crossing waits for its reply in the kernel, not on the stack.
  void KeepInStep() { in_step_ = true; }
  bool InStep() const { return in_step_; }

  // In step: sends every far end this process's `count`th mark.
  void SendMark(std::uint64_t count);

  // In step: waits until every far end's `count`th mark has come, answering
  // debuggers meanwhile, then releases what came before it. A far end that
  // has said goodbye is not waited for once this process has too: neither
  // will ask the other anything more, and it may have left. ⚠️ Throws
  // std::runtime_error, naming the bridge's end, if a far end goes away
  // first, or its mark has not come after `timeout` of the wall; `step_end`
  // is the simulated time the mark stands for, to say so.
  void WaitForMarks(std::uint64_t count,
                    std::chrono::steady_clock::duration timeout,
                    const sc_core::sc_time& step_end);

  // ⚠️ Throws std::runtime_error, naming the bridge's end, if something
  // went wrong with a far end: it went away mid-run, so a crossing to it
  // has failed or would, or it set a wire this end does not have. Called
  // between moments, never from inside a model's call: a call that finds
  // its far end gone ends the run with the same error itself.
  void ThrowWhatWentWrong() const;

  // Whether every far end has said goodbye: none will make another
  // request.
  bool EveryFarEndHasSaidGoodbye() const;

  // Waits, without spinning, until something may have come through a pipe
  // that another process sends on, from a far end that has not gone; or,
  // given `until`, until then at the latest, which is what a run whose clock
  // is ahead of the wall waits for (models/run_free.h). One of `others`, the
  // descriptors of far ends that are not bridges', becoming readable ends the
  // wait too. ⚠️ Without `until`, throws if every far end is in this process or
  // has gone, as nothing can come; with it, it waits out the time.
  void WaitForWhatComes(
      std::optional<std::chrono::steady_clock::time_point> until = {},
      std::span<const int> others = {});

  // For an end: it has `more` to do, which a call that waits may be able
  // to answer (AnswerWhatWasAsked), or that many `fewer`, taken to be
  // done.
  void MoreToDo(std::size_t more) { to_do_ += more; }
  void FewerToDo(std::size_t fewer) { to_do_ -= fewer; }

  // What says whether a call of this process spins before it waits so, as
  // its calls' spins have gone: one for the process, since its cores are.
  SpinBeforeSleeping& SpinPolicy() { return spin_policy_; }

 private:
  // What to wait on for something to come through a pipe that another
  // process sends on, from a far end that has not gone.
  std::span<const int> WhatToWaitOn();

  std::vector<ProcessBridgeEnd*> ends_;
  // The descriptors of the pipes that have said by one whether anything
  // has come, and by descriptor the place of the end whose pipe's it is.
  ReadableDescriptors watched_;
  std::vector<std::size_t> end_of_descriptor_;
  // The places of the ends whose pipes do not say so now, which are read
  // at each look, and whether each end is among them: every end to begin
  // with, and again after a send through its pipe that read what had come.
  std::vector<std::size_t> read_at_each_look_;
  std::vector<bool> is_read_at_each_look_;
  // The descriptors of the pipes a wait is on, and the one of each end's
  // that is among them, if one is. 💡 A list the system keeps where it can
  // (core/readable_descriptors.h): a process of a large grid has hundreds
  // of pipes, and a wait on each of them costs the system that many to set
  // up and to take down again, each time the process sleeps. A list of its
  // own: a far end that has gone is still looked at, which is how it is
  // found to have gone, and is not waited on; and a pipe may give a
  // descriptor to wait on and none that says whether anything has come
  // (SIL Kit's).
  ReadableDescriptors waited_on_;
  std::vector<std::optional<int>> end_waits_on_;
  // How many things the ends have to do, all told: each end counts one in
  // as it puts it by, and out as it takes it to do it.
  std::size_t to_do_ = 0;
  SpinBeforeSleeping spin_policy_;
  bool in_step_ = false;
  bool said_goodbye_ = false;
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
  // One-bit wires, an interrupt line say: each one's level here is the far
  // end's `wire_out` of the same number, and each of `wire_out` is the far
  // end's `wire_in`.
  sc_core::sc_vector<sc_core::sc_in<bool>> wire_in{"wire_in"};
  sc_core::sc_vector<sc_core::sc_out<bool>> wire_out{"wire_out"};

  // `extensions` are what the link the bridge stands in for carries beyond
  // its transactions' address and bytes, and `wires` how many wires it has
  // each way: the same at both ends.
  ProcessBridgeEnd(const sc_core::sc_module_name& name, ProcessBridgePipe& pipe,
                   ProcessBridges& bridges,
                   ProcessBridgeExtensions extensions = {},
                   std::size_t wires = 0)
      : sc_module(name),
        pipe_(pipe),
        bridges_(bridges),
        extensions_(std::move(extensions)),
        sent_levels_(wires, false) {
    target.register_b_transport(this, &ProcessBridgeEnd::b_transport);
    target.register_transport_dbg(this, &ProcessBridgeEnd::transport_dbg);
    wire_in.init(wires);
    wire_out.init(wires);
    place_ = bridges_.Add(*this);
    SC_THREAD(AnswerWhenAsked);
    if (wires > 0) {
      SC_METHOD(SendWires);
      for (sc_core::sc_in<bool>& wire : wire_in) sensitive << wire;
      dont_initialize();
    }
  }

  // The same, owning `pipe`.
  ProcessBridgeEnd(const sc_core::sc_module_name& name,
                   std::unique_ptr<ProcessBridgePipe> pipe,
                   ProcessBridges& bridges,
                   ProcessBridgeExtensions extensions = {},
                   std::size_t wires = 0)
      : ProcessBridgeEnd(name, *pipe, bridges, std::move(extensions), wires) {
    owned_pipe_ = std::move(pipe);
  }

  // Tells the far end that this process will make no more requests.
  void SayGoodbye() { Send({.kind = Message::Kind::kGoodbye, .data = {}}); }

  // In step: tells the far end this process has reached its `count`th mark.
  void SendMark(std::uint64_t count) {
    Send({.kind = Message::Kind::kMark, .id = count, .data = {}});
  }

  // In step: whether the far end's `count`th mark has come.
  bool HasReachedMark(std::uint64_t count) const {
    return marks_come_ >= count;
  }

  // Whether the far end's goodbye has arrived, released or not.
  bool FarEndsGoodbyeHasArrived() const { return goodbye_has_arrived_; }

  // In step: releases what the far end sent before its `count`th mark,
  // in the order it came, or all that is held if that mark has not come:
  // its requests and wires are made by this end's own thread, the replies
  // wake the calls that wait for them, and its goodbye is heard.
  void ReleaseUpToMark(std::uint64_t count) {
    while (!held_.empty()) {
      Message message = std::move(held_.front());
      held_.pop_front();
      if (message.kind == Message::Kind::kMark) {
        if (message.id == count) return;
        continue;
      }
      if (message.kind == Message::Kind::kReply) {
        replied_.notify(sc_core::SC_ZERO_TIME);
      }
      Take(std::move(message));
    }
  }

  // The pipe's descriptor to wait on, if it has one.
  std::optional<int> Descriptor() const { return pipe_.Descriptor(); }

  // The pipe's descriptor that says whether anything has come, if it has
  // one now (ProcessBridgePipe::ReadableIfAnythingHasCome).
  std::optional<int> ReadableIfAnythingHasCome() const {
    return pipe_.ReadableIfAnythingHasCome();
  }

  // Whether the far end has said goodbye: in step, at a mark that has been
  // released.
  bool FarEndHasSaidGoodbye() const { return far_end_said_goodbye_; }

  // Whether the far end has gone, its process ended.
  bool FarEndHasGone() const { return pipe_.FarEndHasGone(); }

  // Whether it went mid-run: before it said goodbye, or with a crossing to
  // it still to come. A far end's goodbye promises it will ask nothing
  // more, not that it will answer nothing more.
  bool FarEndWentAwayMidRun() const {
    return pipe_.FarEndHasGone() &&
           (!goodbye_has_arrived_ || a_crossing_found_it_gone_);
  }

  // Takes what has come through the pipe: a reply is put by for the call
  // that waits for it, and a far end's request is answered by this end's
  // own process once the kernel runs, unless a waiting call answers it
  // first. In step, all but a debugger's is held until its mark is
  // released (ReleaseUpToMark). ⚠️ A transaction is made in a process: a
  // model may wait in it, or notify an event, and neither works from
  // outside one. Whether anything had come.
  bool TakeWhatHasCome() {
    std::vector<Message> come = pipe_.TakeWhatHasCome();
    for (Message& message : come) {
      if (message.kind == Message::Kind::kGoodbye) goodbye_has_arrived_ = true;
      if (bridges_.InStep() && !message.debug) {
        if (message.kind == Message::Kind::kMark) ++marks_come_;
        held_.push_back(std::move(message));
      } else {
        Take(std::move(message));
      }
    }
    return !come.empty();
  }

  // Answers the far end's requests that have come, in the calling process,
  // or only debuggers' if `debuggers_only`. Whether it answered any. ⚠️ The
  // far end's wires are left to this end's own thread, the only writer of
  // `wire_out`: a request answered here is made before the wires that came
  // before it are set.
  bool AnswerWhatWasAsked(bool debuggers_only = false) {
    // 💡 Nearly always: a call that waits asks every end, time and again,
    // and sorting an empty queue would allocate three.
    if (to_do_.empty()) return false;
    std::vector<Message> asked;
    std::deque<Message> left;
    for (Message& message : std::exchange(to_do_, {})) {
      const bool answer_now = message.kind == Message::Kind::kRequest &&
                              (!debuggers_only || message.debug);
      if (answer_now) {
        asked.push_back(std::move(message));
      } else {
        left.push_back(std::move(message));
      }
    }
    to_do_ = std::move(left);
    bridges_.FewerToDo(asked.size());
    for (Message& request : asked) Answer(request);
    return !asked.empty();
  }

  // What went wrong with the far end, if anything: see
  // ProcessBridges::ThrowWhatWentWrong.
  std::optional<std::string> WhatWentWrong() const {
    if (FarEndWentAwayMidRun()) return ThatItWentAwayMidRun();
    return wrong_wire_;
  }

  // An unconnected wire input is tied low.
  void before_end_of_elaboration() override {
    TieLowIfUnconnected(wire_in, tied_low_);
  }

 private:
  using Message = ProcessBridgeMessage;

  // 🎓 Running free, the call waits for its reply on the stack: it reads
  // the pipes, and answers the far ends' requests, until the reply has
  // come. It spins a little, as a reply often comes within microseconds,
  // then sleeps until something comes, so that a process sharing a core
  // gives it back; and it does not spin while its process's spins have
  // been bringing no replies (core/spin_before_sleeping.h). In step, it
  // waits in the kernel (ReplyInStep).
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& /*delay*/) {
    // 🚧 A pointer into another process's memory means nothing here: no
    // DMI until memory is shared between processes. Said outright, as a
    // payload used before may still carry another target's hint.
    transaction.set_dmi_allowed(false);
    if (const std::optional<tlm::tlm_response_status> refusal =
            RefusalOf(transaction)) {
      transaction.set_response_status(*refusal);
      return;
    }
    const std::optional<Message> answer = Cross(transaction, /*debug=*/false);
    if (!answer) {
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    const std::uint32_t length = transaction.get_data_length();
    const auto status = static_cast<tlm::tlm_response_status>(answer->status);
    const bool bytes_to_copy =
        transaction.is_read() && status == tlm::TLM_OK_RESPONSE;
    if (bytes_to_copy && answer->data.size() != length) {
      // ⚠️ The far end is another process: a reply that does not carry the
      // bytes asked for is not copied into a buffer of that many.
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    if (bytes_to_copy) {
      // 💡 By pointers, which is one memmove: copied as a range, GCC 13
      // moves a reply's megabyte a byte at a time (docs/upstream.md).
      std::copy_n(answer->data.data(), length, transaction.get_data_ptr());
    }
    transaction.set_response_status(status);
  }

  // 🎓 A debugger's access crosses as a request of its own, answered by
  // debug transport on the far side: how many bytes the far target gave
  // comes back with them.
  unsigned transport_dbg(tlm::tlm_generic_payload& transaction) {
    if (RefusalOf(transaction)) return 0;
    const std::optional<Message> answer = Cross(transaction, /*debug=*/true);
    if (!answer) return 0;
    const std::uint32_t length = transaction.get_data_length();
    const std::uint32_t given = std::min(answer->length, length);
    if (given == 0) return 0;
    if (transaction.is_read()) {
      // ⚠️ As for a read's reply: exactly the bytes asked, or none copied.
      if (answer->data.size() != length) return 0;
      std::copy_n(answer->data.data(), given, transaction.get_data_ptr());
    }
    return given;
  }

  // The run's error for a far end that went away mid-run.
  std::string ThatItWentAwayMidRun() const {
    return std::format(
        "The far end of the process bridge `{}` went away mid-run, before "
        "it said goodbye or with a crossing to it still to come: its "
        "process ended, or closed its end of the pipe. What that process "
        "wrote last says why.",
        name());
  }

  // Sends `transaction` to the far end as a request, a debugger's if
  // `debug`, and waits on the stack for its reply, or, in step and not a
  // debugger's, in the kernel. Nothing if it cannot cross: it carries an
  // extension the link does not, or, running free, the far end has gone.
  // In step, a crossing to a far end that has gone waits until the run
  // ends with the error, at the step's end.
  std::optional<Message> Cross(const tlm::tlm_generic_payload& transaction,
                               bool debug) {
    std::optional<std::vector<std::uint8_t>> extensions =
        extensions_.BytesOf(transaction);
    // An extension the link does not carry: not sent without it.
    if (!extensions) return std::nullopt;
    const bool read = transaction.is_read();
    const std::uint32_t length = transaction.get_data_length();
    const std::uint64_t id = ++last_id_;
    Send({
        .kind = Message::Kind::kRequest,
        .command = read ? Message::Command::kRead : Message::Command::kWrite,
        .address = transaction.get_address(),
        .length = length,
        .id = id,
        .debug = debug,
        .data = read ? std::vector<std::uint8_t>{}
                     : std::vector<std::uint8_t>(
                           transaction.get_data_ptr(),
                           transaction.get_data_ptr() + length),
        .extensions = std::move(*extensions),
    });
    if (bridges_.InStep() && !debug) return ReplyInStep(id);
    // 💡 It spins unless its process's spins have been for nothing on a
    // machine whose cores are wanted: with more processes than cores, the
    // core it would spin on is the one its answer needs
    // (core/spin_before_sleeping.h).
    const bool spins = bridges_.SpinPolicy().ShouldSpin();
    const auto stop_spinning =
        std::chrono::steady_clock::now() +
        (spins ? kLongestSpin : std::chrono::microseconds::zero());
    bool slept = false;
    for (;;) {
      const bool something_came = bridges_.TakeWhatHasCome();
      // ⚠️ An answer's send may have taken what came meanwhile (the pipe's
      // Send), which the pipe's descriptor no longer shows: only a round
      // that neither took nor answered anything may wait on it.
      // ⚠️ Debug transport may not wait in simulated time, and an ordinary
      // transaction may: a debug access answers only the far ends' debug
      // accesses, and theirs wait for the kernel.
      const bool answered =
          bridges_.AnswerWhatWasAsked(/*debuggers_only=*/debug);
      if (std::optional<Message> reply = TakeReply(id)) {
        if (spins) {
          bridges_.SpinPolicy().Spun(/*the_reply_came_meanwhile=*/!slept);
        }
        return reply;
      }
      if (pipe_.FarEndHasGone()) {
        // Nothing more will come: the run ends with the error, by name.
        // ⚠️ Parked before the caller hears that its call failed: one that
        // ends the run over it, as a script does, parks an error of its
        // own, and the first is kept (platform/failure.h). A debugger's
        // access may come while the kernel is not running, with nothing to
        // pause: ProcessBridges::ThrowWhatWentWrong says it then.
        a_crossing_found_it_gone_ = true;
        if (!debug) FailSimulation(std::runtime_error(ThatItWentAwayMidRun()));
        return std::nullopt;
      }
      if (!something_came && !answered &&
          std::chrono::steady_clock::now() >= stop_spinning) {
        slept = true;
        bridges_.WaitForWhatComes();
      }
    }
  }

  // 🎓 In step, a crossing's reply comes at a step's end: the call waits
  // for it in the kernel, and the rest of its side runs meanwhile. ⚠️ So it
  // waits as a thread does, and a crossing made from a method is SystemC's
  // error.
  std::optional<Message> ReplyInStep(std::uint64_t id) {
    for (;;) {
      if (std::optional<Message> reply = TakeReply(id)) return reply;
      wait(replied_);
    }
  }

  // The reply to request `id`, taken from those that have come, if it has.
  std::optional<Message> TakeReply(std::uint64_t id) {
    const auto reply = replies_.find(id);
    if (reply == replies_.end()) return std::nullopt;
    Message answer = std::move(reply->second);
    replies_.erase(reply);
    return answer;
  }

  // Takes one message from the far end, as TakeWhatHasCome says.
  void Take(Message&& message) {
    if (message.kind == Message::Kind::kReply) {
      replies_.emplace(message.id, std::move(message));
    } else if (message.kind == Message::Kind::kGoodbye) {
      far_end_said_goodbye_ = true;
    } else if (message.kind == Message::Kind::kWire && !IsAWireHere(message)) {
      // Dropped: the run ends with the error, by name, between moments
      // (ProcessBridges::ThrowWhatWentWrong).
    } else {
      to_do_.push_back(std::move(message));
      bridges_.MoreToDo(1);
      asked_.notify(sc_core::SC_ZERO_TIME);
    }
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

  // 🎓 Does what the far end sent, in the order it came: makes its
  // requests and sets its wires. The only process that drives `wire_out`,
  // as a SystemC signal takes one writer. A wire it sets is seen a delta
  // cycle later, so it waits that delta after each: a request that came
  // after a wire sees it, and a wire's rise and fall that came together are
  // each seen, as an edge-triggered interrupt needs.
  void AnswerWhenAsked() {
    for (;;) {
      // On what is to do, not on the event alone: what came while this
      // waited a delta is still to do.
      while (to_do_.empty()) wait(asked_);
      Message message = std::move(to_do_.front());
      to_do_.pop_front();
      bridges_.FewerToDo(1);
      if (message.kind == Message::Kind::kWire) {
        wire_out[message.address].write(message.data[0] != 0);
        wait(sc_core::SC_ZERO_TIME);
      } else {
        Answer(message);
      }
    }
  }

  // Sends the far end each wire whose level has changed since it was last
  // sent.
  void SendWires() {
    for (std::size_t wire = 0; wire < wire_in.size(); ++wire) {
      const bool level = wire_in[wire].read();
      if (level == sent_levels_[wire]) continue;
      sent_levels_[wire] = level;
      Send({
          .kind = Message::Kind::kWire,
          .address = wire,
          .data = {static_cast<std::uint8_t>(level ? 1 : 0)},
      });
    }
  }

  // Whether `message` sets a wire this end has, to a level of one byte;
  // if not, it is kept as what went wrong. ⚠️ The far end is another
  // process: the two ends were built otherwise, or do not speak the same
  // frame.
  bool IsAWireHere(const Message& message) {
    if (message.address >= wire_out.size()) {
      wrong_wire_ = std::format(
          "The far end of the process bridge `{}` set its wire {}, and this "
          "end has {}: give both ends of a bridge as many wires.",
          name(), message.address, wire_out.size());
      return false;
    }
    if (message.data.size() != 1) {
      wrong_wire_ = std::format(
          "The far end of the process bridge `{}` set a wire to a level of {} "
          "bytes, not one: the two ends are not speaking the same frame. "
          "Build both from the same socpuppet.",
          name(), message.data.size());
      return false;
    }
    return true;
  }

  // Makes the far end's transaction here and sends its reply. A request for
  // more than the largest transaction, or a write whose bytes are not as
  // many as it says, is refused and not made.
  void Answer(Message& request) {
    const bool read = request.command == Message::Command::kRead;
    if (request.length > kLargestProcessBridgeTransaction) {
      Reply(request, tlm::TLM_BURST_ERROR_RESPONSE, {});
      return;
    }
    if (!read && request.data.size() != request.length) {
      Reply(request, tlm::TLM_GENERIC_ERROR_RESPONSE, {});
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
      Reply(request, tlm::TLM_GENERIC_ERROR_RESPONSE, {});
      return;
    }
    if (request.debug) {
      const unsigned given = initiator->transport_dbg(transaction);
      Reply(request, tlm::TLM_OK_RESPONSE,
            read ? std::move(data) : std::vector<std::uint8_t>{}, given);
      return;
    }
    sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
    initiator->b_transport(transaction, delay);
    Reply(request, transaction.get_response_status(),
          read ? std::move(data) : std::vector<std::uint8_t>{});
  }

  // Answers the far end's `request` with `status`, and a read's bytes; a
  // debugger's with how many bytes the target gave, `given`.
  void Reply(const Message& request, tlm::tlm_response_status status,
             std::vector<std::uint8_t> data, unsigned given = 0) {
    Send({
        .kind = Message::Kind::kReply,
        .length = given,
        .status = static_cast<std::int8_t>(status),
        .id = request.id,
        .debug = request.debug,
        .data = std::move(data),
    });
  }

  // Sends `message` through the pipe. ⚠️ A send may read what has come
  // meanwhile, which the pipe's descriptor then no longer shows: if the
  // pipe names none now, the bridges read this end at each look until it
  // names one again. A send that fails may have read first, so the pipe is
  // asked on that way out as well.
  void Send(const Message& message) {
    try {
      pipe_.Send(message);
    } catch (...) {
      ReadAtEachLookIfThePipeNamesNoDescriptor();
      throw;
    }
    ReadAtEachLookIfThePipeNamesNoDescriptor();
  }

  // Has the bridges read this end at each look, if its pipe cannot tell by
  // a descriptor just now whether anything has come.
  void ReadAtEachLookIfThePipeNamesNoDescriptor() {
    if (!pipe_.ReadableIfAnythingHasCome()) bridges_.ReadAtEachLook(place_);
  }

  // How long a call waiting for its reply spins before it sleeps, if it
  // spins: the blade spike's figure, at which one thread a process was as
  // fast as three.
  static constexpr std::chrono::microseconds kLongestSpin{50};

  ProcessBridgePipe& pipe_;
  ProcessBridges& bridges_;
  // This end's place among the bridges' ends.
  std::size_t place_ = 0;
  ProcessBridgeExtensions extensions_;
  // The pipe, if this end owns it.
  std::unique_ptr<ProcessBridgePipe> owned_pipe_;
  // Each wire's level as last sent to the far end.
  std::vector<bool> sent_levels_;
  // What the far end sent to be done here, its requests and wires, in the
  // order they came.
  std::deque<Message> to_do_;
  // Why the far end's wires were not set, if one was not.
  std::optional<std::string> wrong_wire_;
  // What an unconnected wire input reads.
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
  std::uint64_t last_id_ = 0;
  // Replies that have come, by the id of the request they answer.
  std::map<std::uint64_t, Message> replies_;
  // The far end's requests that have come and are not yet answered.
  // Notified when a request comes.
  sc_core::sc_event asked_;
  // In step: notified when replies are released.
  sc_core::sc_event replied_;
  // In step: what the far end sent and is held until its mark is released,
  // in the order it came, the marks among it; and how many marks have come.
  std::deque<Message> held_;
  std::uint64_t marks_come_ = 0;
  bool far_end_said_goodbye_ = false;
  bool goodbye_has_arrived_ = false;
  bool a_crossing_found_it_gone_ = false;
};

inline bool ProcessBridges::TakeWhatHasCome() {
  // 💡 A look nearly always finds nothing, and a process may have hundreds
  // of pipes: the ones that have said by a descriptor whether anything
  // has come are asked all at once, by one call to the system, and only
  // those it names are read. Those it does not name cost the look
  // nothing: a watched pipe stops saying so only in a send, and its end
  // tells of that then (ReadAtEachLook).
  bool something_came = false;
  for (const int descriptor : watched_.Readable()) {
    const std::size_t place =
        end_of_descriptor_[static_cast<std::size_t>(descriptor)];
    // One that is read at each look is read below.
    if (is_read_at_each_look_[place]) continue;
    if (ends_[place]->TakeWhatHasCome()) something_came = true;
  }
  // The pipes that do not say so now are read, each one. One that says so
  // once it is read is watched from the next look on, and leaves these.
  for (std::size_t index = 0; index < read_at_each_look_.size();) {
    const std::size_t place = read_at_each_look_[index];
    ProcessBridgeEnd& end = *ends_[place];
    if (end.TakeWhatHasCome()) something_came = true;
    const std::optional<int> says = end.ReadableIfAnythingHasCome();
    if (!says) {
      ++index;
      continue;
    }
    // One watched already is watched once.
    watched_.Watch(*says);
    const auto descriptor = static_cast<std::size_t>(*says);
    if (end_of_descriptor_.size() <= descriptor) {
      end_of_descriptor_.resize(descriptor + 1);
    }
    end_of_descriptor_[descriptor] = place;
    is_read_at_each_look_[place] = false;
    read_at_each_look_[index] = read_at_each_look_.back();
    read_at_each_look_.pop_back();
  }
  return something_came;
}

inline bool ProcessBridges::AnswerWhatWasAsked(bool debuggers_only) {
  // 💡 Nearly always no end has anything to do: a call that waits asks
  // each turn of its spin, and a process may have hundreds of ends. ⚠️ A
  // count, and not a flag this pass would clear: an answer may make a
  // crossing of its own, whose wait must still see what the ends this
  // pass has not reached have to do.
  if (to_do_ == 0) return false;
  bool answered = false;
  for (ProcessBridgeEnd* end : ends_) {
    if (end->AnswerWhatWasAsked(debuggers_only)) answered = true;
  }
  return answered;
}

// 🎓 This process's bridges: a process has one SystemC kernel, so one set
// of bridges for its calls and its run to wait on. What a platform built
// by name, from Python say, puts its ends in (models/builtin_components.h).
inline ProcessBridges& ProcessBridgesOfThisProcess() {
  static ProcessBridges bridges;
  return bridges;
}

// Pipes made before the ends that are to hold them, each by a number. 💡 A
// platform built by name takes only numbers, which name a socket but not a
// SIL Kit pipe (core/silkit_pipe.h): so such a pipe is handed over here, and
// the end's "handed_pipe" is the number it was given.
class HandedOverPipes {
 public:
  // Keeps `pipe` until it is taken, and returns the number it is taken by.
  int HandOver(std::unique_ptr<ProcessBridgePipe> pipe) {
    const int number = next_++;
    pipes_.emplace(number, std::move(pipe));
    return number;
  }

  // The pipe handed over as `number`, which is then no longer here.
  std::unique_ptr<ProcessBridgePipe> Take(int number) {
    const auto found = pipes_.find(number);
    if (found == pipes_.end()) {
      throw std::invalid_argument(std::format(
          "No pipe was handed over as {}, or it has been taken already: each "
          "is held by one process bridge end.",
          number));
    }
    std::unique_ptr<ProcessBridgePipe> pipe = std::move(found->second);
    pipes_.erase(found);
    return pipe;
  }

 private:
  std::map<int, std::unique_ptr<ProcessBridgePipe>> pipes_;
  int next_ = 0;
};

// This process's pipes handed over to ends to come.
inline HandedOverPipes& PipesHandedOverInThisProcess() {
  static HandedOverPipes pipes;
  return pipes;
}

inline void ProcessBridges::ThrowWhatWentWrong() const {
  for (const ProcessBridgeEnd* end : ends_) {
    if (std::optional<std::string> wrong = end->WhatWentWrong()) {
      throw std::runtime_error(*wrong);
    }
  }
}

inline void ProcessBridges::SayGoodbye() {
  for (ProcessBridgeEnd* end : ends_) end->SayGoodbye();
  said_goodbye_ = true;
}

inline std::span<const int> ProcessBridges::WhatToWaitOn() {
  for (std::size_t index = 0; index < ends_.size(); ++index) {
    const ProcessBridgeEnd& end = *ends_[index];
    // A closed socket is always readable: waiting on it would spin.
    const std::optional<int> descriptor =
        end.FarEndHasGone() ? std::nullopt : end.Descriptor();
    std::optional<int>& waits_on = end_waits_on_[index];
    if (descriptor == waits_on) continue;
    if (waits_on) waited_on_.Forget(*waits_on);
    if (descriptor) waited_on_.Watch(*descriptor);
    waits_on = descriptor;
  }
  return waited_on_.ToWaitOn();
}

inline void ProcessBridges::WaitForWhatComes(
    std::optional<std::chrono::steady_clock::time_point> until,
    std::span<const int> others) {
  std::vector<pollfd> waited_on;
  for (const int descriptor : others) {
    waited_on.push_back({.fd = descriptor, .events = POLLIN, .revents = 0});
  }
  for (const int descriptor : WhatToWaitOn()) {
    waited_on.push_back({.fd = descriptor, .events = POLLIN, .revents = 0});
  }
  if (waited_on.empty() && until) {
    std::this_thread::sleep_until(*until);
    return;
  }
  if (waited_on.empty()) {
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
  // Milliseconds until `until`, rounded up so as not to wake before it, or
  // for ever without one.
  const auto timeout = [&until] {
    if (!until) return -1;
    const auto left = std::chrono::ceil<std::chrono::milliseconds>(
        *until - std::chrono::steady_clock::now());
    return static_cast<int>(std::clamp<std::chrono::milliseconds::rep>(
        left.count(), 0, std::numeric_limits<int>::max()));
  };
  // ⚠️ nfds_t is narrower than a size on macOS.
  const auto count = static_cast<nfds_t>(waited_on.size());
  while (::poll(waited_on.data(), count, timeout()) < 0) {
    if (errno == EINTR) continue;
    throw std::runtime_error(
        std::string("cannot wait for a process bridge's far ends: ") +
        std::strerror(errno));
  }
}

inline void ProcessBridges::SendMark(std::uint64_t count) {
  for (ProcessBridgeEnd* end : ends_) end->SendMark(count);
}

inline void ProcessBridges::WaitForMarks(
    std::uint64_t count, std::chrono::steady_clock::duration timeout,
    const sc_core::sc_time& step_end) {
  const auto give_up = std::chrono::steady_clock::now() + timeout;
  for (;;) {
    TakeWhatHasCome();
    const bool answered = AnswerWhatWasAsked(/*debuggers_only=*/true);
    ThrowWhatWentWrong();
    // ⚠️ An answer's send may have read what this waits for, which no
    // descriptor then shows: a round that answered looks again, not waits.
    if (answered) continue;
    const auto waited_for =
        std::ranges::find_if(ends_, [&](const ProcessBridgeEnd* end) {
          return !end->HasReachedMark(count) &&
                 !(said_goodbye_ && end->FarEndsGoodbyeHasArrived());
        });
    if (waited_for == ends_.end()) break;
    if (std::chrono::steady_clock::now() >= give_up) {
      throw std::runtime_error(std::format(
          "The far end of the process bridge `{}` did not reach the end of "
          "the step at {} within {} s of the wall: in step, no process goes "
          "past a step's end until every one has reached it, and its process "
          "is stuck there, or far slower than this one.",
          (*waited_for)->name(), step_end.to_string(),
          std::chrono::duration<double>(timeout).count()));
    }
    WaitForWhatComes(give_up);
  }
  for (ProcessBridgeEnd* end : ends_) end->ReleaseUpToMark(count);
}

inline bool ProcessBridges::EveryFarEndHasSaidGoodbye() const {
  return std::ranges::all_of(ends_, [](const ProcessBridgeEnd* end) {
    return end->FarEndHasSaidGoodbye();
  });
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PROCESS_BRIDGE_END_H_
