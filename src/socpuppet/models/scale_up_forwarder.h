#ifndef SOCPUPPET_MODELS_SCALE_UP_FORWARDER_H_
#define SOCPUPPET_MODELS_SCALE_UP_FORWARDER_H_

#include <cstdint>
#include <optional>
#include <string>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/scale_up_forwarder_logic.h"
#include "socpuppet/core/time.h"
#include "socpuppet/models/interrupt_lines.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/models/scale_up_routing.h"
#include "socpuppet/models/tie_low.h"
#include "socpuppet/platform/time_conversion.h"

namespace socpuppet {

// An accelerator card's scale-up forwarder: what stands between the card's
// scale-up port and its links to its neighbours, and sends on what comes in
// for another card, with nothing of the card's firmware or engine
// (docs/models/scale-up-forwarder.md). This is the SystemC shell; what it
// knows, and its registers, is ScaleUpForwarderLogic.
//
//   from_port[0], to_port[0]  the card's own scale-up port
//   from_port[n], to_port[n]  the link to neighbour n, 1 and up: what comes
//                             from its forwarder, and what goes to it
//   host                      the registers, as the host reaches them
//   irq                       the line for its one vector: it rises when a
//                             link has changed whose port the host has
//                             enabled
//   reset                     the card's reset: as it rises, the forwarder is
//                             as at power-on, and each neighbour whose link
//                             was up is told
class ScaleUpForwarder : public sc_core::sc_module {
 public:
  sc_core::sc_vector<tlm_utils::simple_target_socket_tagged<ScaleUpForwarder>>
      from_port;
  sc_core::sc_vector<tlm_utils::simple_initiator_socket<ScaleUpForwarder>>
      to_port;
  tlm_utils::simple_target_socket<ScaleUpForwarder> host{"host"};
  sc_core::sc_vector<sc_core::sc_out<bool>> irq{"irq", 1};
  sc_core::sc_in<bool> reset{"reset"};

  // `neighbours` is how many links it has beside its card's own port, and
  // `training` how long bringing one up takes.
  ScaleUpForwarder(const sc_core::sc_module_name& name,
                   std::uint32_t neighbours, Picoseconds training)
      : sc_module(name),
        from_port("from_port", neighbours + 1),
        to_port("to_port", neighbours + 1),
        logic_(neighbours + 1),
        lines_("lines", irq, logic_),
        training_(ToScTime(training)) {
    for (std::uint32_t port = 0; port < logic_.Ports(); ++port) {
      from_port[port].register_b_transport(this, &ScaleUpForwarder::Receive,
                                           static_cast<int>(port));
    }
    host.register_b_transport(this, &ScaleUpForwarder::Manage);
    host.register_transport_dbg(this, &ScaleUpForwarder::Look);
    SC_THREAD(TellThem);
    SC_THREAD(Reset);
    // A process for each neighbour's link: asking one far end may wait, and
    // the others need not wait for it.
    for (std::uint32_t port = 1; port < logic_.Ports(); ++port) {
      sc_core::sc_spawn([this, port] { Train(port); },
                        ("train" + std::to_string(port)).c_str());
    }
  }

  void before_end_of_elaboration() override {
    TieLowIfUnconnected(reset, tied_low_);
  }

 private:
  static constexpr std::uint32_t kOwnPort = ScaleUpForwarderLogic::kOwnPort;

  void Manage(tlm::tlm_generic_payload& transaction,
              sc_core::sc_time& /*delay*/) {
    AccessRegisters(logic_, transaction);
    if (transaction.is_write()) {
      far_ends_to_be_told_.notify(sc_core::SC_ZERO_TIME);
      lines_.Update();
    }
  }

  unsigned Look(tlm::tlm_generic_payload& transaction) {
    return LookAtRegisters(logic_, transaction);
  }

  // The far end of each port the host has taken down, or let up again, is
  // told from a process of the forwarder's own, as the switch does.
  void TellThem() {
    for (;;) {
      while (!TellTheFarEnds(logic_, to_port)) wait(far_ends_to_be_told_);
    }
  }

  // Brings up the link of neighbour `port` whenever it is asked for: by the
  // card's firmware, or by the far end once it may be trained again. 🎭 It
  // takes `training_`, as the card's own port does, and then asks the far
  // end once. A far end whose own firmware has not asked yet refuses, and
  // asks in its turn when it has: so the second of the two brings it up.
  void Train(std::uint32_t port) {
    for (;;) {
      while (!logic_.TakeTrainingAsked(port)) wait(training_asked_);
      wait(training_);
      if (!logic_.StartAsking(port)) continue;
      const std::optional<ScaleUpFarEnd> far_end =
          AskToTrain(to_port[port], logic_.SerialNumber());
      if (!far_end) continue;
      const bool up = logic_.FarEndSaidYes(port, far_end->serial_number);
      lines_.Update();
      if (!up) Tell(to_port[port], ScaleUpLinkMessage::kDown);
    }
  }

  void Reset() {
    for (;;) {
      wait(reset.posedge_event());
      const std::vector<std::uint32_t> were_up = logic_.Reset();
      lines_.Update();
      for (const std::uint32_t port : were_up) {
        Tell(to_port[port], ScaleUpLinkMessage::kDown);
      }
    }
  }

  // What comes in on port `from`: word of the link itself, or an access.
  void Receive(int from, tlm::tlm_generic_payload& transaction,
               sc_core::sc_time& delay) {
    const auto port = static_cast<std::uint32_t>(from);
    if (const auto* control = transaction.get_extension<ScaleUpLinkControl>()) {
      Heed(port, *control, transaction);
      lines_.Update();
      return;
    }
    auto* route = transaction.get_extension<ScaleUpRoute>();
    if (route == nullptr) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kNoRoute));
      return;
    }
    Send(port, *route, transaction, delay);
  }

  void Heed(std::uint32_t port, const ScaleUpLinkControl& control,
            tlm::tlm_generic_payload& transaction) {
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
    switch (control.message) {
      case ScaleUpLinkMessage::kDown:
        logic_.FarEndTookTheLinkDown(port);
        return;
      case ScaleUpLinkMessage::kUp:
        logic_.FarEndIsReady(port);
        training_asked_.notify(sc_core::SC_ZERO_TIME);
        return;
      case ScaleUpLinkMessage::kTrain:
        break;
    }
    if (port == kOwnPort) {
      logic_.CardAsksToTrain(control.serial_number);
      training_asked_.notify(sc_core::SC_ZERO_TIME);
    }
    if (!logic_.CardHasAsked()) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kLinkDown));
      return;
    }
    AnswerTraining(logic_, port, logic_.SerialNumber(), control, transaction);
  }

  // Sends an access that came in on `from` out of the port its ID's route
  // names, or refuses it; and notes a refusal, its own or one that comes
  // back.
  void Send(std::uint32_t from, ScaleUpRoute& route,
            tlm::tlm_generic_payload& transaction, sc_core::sc_time& delay) {
    const ScaleUpForwarderLogic::Way way =
        logic_.WayFor(from, route.destination, route.forwards);
    if (way.outcome != ScaleUpOutcome::kDone) {
      logic_.NoteRefusal(from, route.destination, way.port, way.outcome,
                         ScaleUpForwarderLogic::Where::kHere);
      transaction.set_response_status(StatusOf(way.outcome));
      return;
    }
    logic_.CountSent(from, way.port, KindOf(transaction),
                     transaction.get_data_length());
    if (ScaleUpForwarderLogic::Forwards(from, way.port)) ++route.forwards;
    to_port[way.port]->b_transport(transaction, delay);
    const ScaleUpOutcome came_back =
        OutcomeOf(transaction.get_response_status());
    if (came_back != ScaleUpOutcome::kDone) {
      logic_.NoteRefusal(from, route.destination, way.port, came_back,
                         ScaleUpForwarderLogic::Where::kBeyond);
    }
  }

  ScaleUpForwarderLogic logic_;
  // Writes `irq` from what the logic asks of the host.
  InterruptLines lines_;
  sc_core::sc_time training_;
  sc_core::sc_event training_asked_;
  sc_core::sc_event far_ends_to_be_told_;
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_SCALE_UP_FORWARDER_H_
