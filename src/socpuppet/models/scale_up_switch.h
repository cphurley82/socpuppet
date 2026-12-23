#ifndef SOCPUPPET_MODELS_SCALE_UP_SWITCH_H_
#define SOCPUPPET_MODELS_SCALE_UP_SWITCH_H_

#include <cstdint>
#include <optional>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/scale_up_switch_logic.h"
#include "socpuppet/models/interrupt_lines.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/models/scale_up_routing.h"

namespace socpuppet {

// 🎭 socpuppet's stand-in for a scale-up switch: ports, a table from
// accelerator ID to port, counters of what each port's card sent, and
// nothing else of a real switch
// (docs/models/scale-up-switch.md). This is the SystemC shell; what it
// knows, and its registers, is ScaleUpSwitchLogic.
//
//   from_port[n]  what comes from the card's port at the far end of link n
//   to_port[n]    what goes to it
//   host          the management registers, as the host reaches them
//   irq           the line for the host's one vector: it rises when a link
//                 has changed whose port the host has enabled
class ScaleUpSwitch : public sc_core::sc_module {
 public:
  sc_core::sc_vector<tlm_utils::simple_target_socket_tagged<ScaleUpSwitch>>
      from_port;
  sc_core::sc_vector<tlm_utils::simple_initiator_socket<ScaleUpSwitch>> to_port;
  tlm_utils::simple_target_socket<ScaleUpSwitch> host{"host"};
  sc_core::sc_vector<sc_core::sc_out<bool>> irq{"irq", 1};

  ScaleUpSwitch(const sc_core::sc_module_name& name, std::uint32_t ports)
      : sc_module(name),
        from_port("from_port", ports),
        to_port("to_port", ports),
        logic_(ports),
        lines_("lines", irq, logic_) {
    for (std::uint32_t port = 0; port < ports; ++port) {
      from_port[port].register_b_transport(this, &ScaleUpSwitch::Pass,
                                           static_cast<int>(port));
    }
    host.register_b_transport(this, &ScaleUpSwitch::Manage);
    host.register_transport_dbg(this, &ScaleUpSwitch::Look);
    SC_THREAD(TellThem);
  }

 private:
  void Manage(tlm::tlm_generic_payload& transaction,
              sc_core::sc_time& /*delay*/) {
    AccessRegisters(logic_, transaction);
    if (!transaction.is_write()) return;
    ports_taken_down_.notify(sc_core::SC_ZERO_TIME);
    lines_.Update();
  }

  unsigned Look(tlm::tlm_generic_payload& transaction) {
    return LookAtRegisters(logic_, transaction);
  }

  // The far end of each port the host has taken down, or let up again, is
  // told, from a process of the switch's own: telling it is an access that
  // the host's write should not wait on.
  void TellThem() {
    for (;;) {
      while (!TellTheFarEnds(logic_, to_port)) wait(ports_taken_down_);
    }
  }

  // What comes in on port `from`: a request to train its link, word that
  // its card has taken it down, or an access for another card, which goes
  // out of the port its route names.
  void Pass(int from, tlm::tlm_generic_payload& transaction,
            sc_core::sc_time& delay) {
    const auto port = static_cast<std::uint32_t>(from);
    if (const auto* control = transaction.get_extension<ScaleUpLinkControl>()) {
      Heed(port, *control, transaction);
      lines_.Update();
      return;
    }
    const auto* route = transaction.get_extension<ScaleUpRoute>();
    if (route == nullptr) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kNoRoute));
      return;
    }
    const std::optional<std::uint32_t> to = logic_.RouteTo(route->destination);
    if (!to) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kNoRoute));
      return;
    }
    if (!logic_.Up(*to)) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kLinkDown));
      return;
    }
    logic_.Count(port, KindOf(transaction), transaction.get_data_length());
    to_port[*to]->b_transport(transaction, delay);
  }

  void Heed(std::uint32_t port, const ScaleUpLinkControl& control,
            tlm::tlm_generic_payload& transaction) {
    if (control.message == ScaleUpLinkMessage::kDown) {
      logic_.FarEndTookTheLinkDown(port);
      transaction.set_response_status(tlm::TLM_OK_RESPONSE);
      return;
    }
    // A switch is no card, and has no serial number.
    AnswerTraining(logic_, port, /*serial_number=*/0, control, transaction);
  }

  ScaleUpSwitchLogic logic_;
  // Writes `irq` from what the logic asks of the host.
  InterruptLines lines_;
  sc_core::sc_event ports_taken_down_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_SCALE_UP_SWITCH_H_
