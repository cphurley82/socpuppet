#ifndef SOCPUPPET_MODELS_SCALE_UP_SWITCH_H_
#define SOCPUPPET_MODELS_SCALE_UP_SWITCH_H_

#include <array>
#include <cstdint>
#include <optional>
#include <span>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_switch_logic.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/platform/transport.h"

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
class ScaleUpSwitch : public sc_core::sc_module {
 public:
  sc_core::sc_vector<tlm_utils::simple_target_socket_tagged<ScaleUpSwitch>>
      from_port;
  sc_core::sc_vector<tlm_utils::simple_initiator_socket<ScaleUpSwitch>> to_port;
  tlm_utils::simple_target_socket<ScaleUpSwitch> host{"host"};

  ScaleUpSwitch(const sc_core::sc_module_name& name, std::uint32_t ports)
      : sc_module(name),
        from_port("from_port", ports),
        to_port("to_port", ports),
        logic_(ports) {
    for (std::uint32_t port = 0; port < ports; ++port) {
      from_port[port].register_b_transport(this, &ScaleUpSwitch::Pass,
                                           static_cast<int>(port));
    }
    host.register_b_transport(this, &ScaleUpSwitch::Manage);
    host.register_transport_dbg(this, &ScaleUpSwitch::LookAtRegisters);
    SC_THREAD(TellTheFarEnds);
  }

 private:
  void Manage(tlm::tlm_generic_payload& transaction,
              sc_core::sc_time& /*delay*/) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    const bool ok = transaction.is_read()
                        ? logic_.ReadRegister(transaction.get_address(), data)
                        : logic_.WriteRegister(transaction.get_address(), data);
    transaction.set_response_status(ok ? tlm::TLM_OK_RESPONSE
                                       : tlm::TLM_ADDRESS_ERROR_RESPONSE);
    if (transaction.is_write()) ports_taken_down_.notify(sc_core::SC_ZERO_TIME);
  }

  unsigned LookAtRegisters(tlm::tlm_generic_payload& transaction) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    return transaction.is_read() &&
                   logic_.ReadRegister(transaction.get_address(), data)
               ? transaction.get_data_length()
               : 0;
  }

  // The far end of each port the host has taken down, or let up again, is
  // told, from a process of the switch's own: telling it is an access that
  // the host's write should not wait on.
  void TellTheFarEnds() {
    for (;;) {
      wait(ports_taken_down_);
      for (const std::uint32_t port : logic_.TakeTakenDown()) {
        Tell(port, ScaleUpLinkMessage::kDown);
      }
      for (const std::uint32_t port : logic_.TakeLetUp()) {
        Tell(port, ScaleUpLinkMessage::kUp);
      }
    }
  }

  void Tell(std::uint32_t port, ScaleUpLinkMessage message) {
    std::array<std::uint8_t, 4> nothing{};
    tlm::tlm_generic_payload transaction;
    SetUpAccess(transaction, tlm::TLM_WRITE_COMMAND, 0, nothing);
    ScaleUpLinkControl told(message, 0);
    transaction.set_extension(&told);
    sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
    to_port[port]->b_transport(transaction, delay);
    transaction.clear_extension(&told);
  }

  // What comes in on port `from`: a request to train its link, word that
  // its card has taken it down, or an access for another card, which goes
  // out of the port its route names.
  void Pass(int from, tlm::tlm_generic_payload& transaction,
            sc_core::sc_time& delay) {
    const auto port = static_cast<std::uint32_t>(from);
    ScaleUpLinkControl* control = nullptr;
    transaction.get_extension(control);
    if (control != nullptr) {
      if (control->message == ScaleUpLinkMessage::kDown) {
        logic_.FarEndTookTheLinkDown(port);
        transaction.set_response_status(tlm::TLM_OK_RESPONSE);
        return;
      }
      AnswerTraining(port, *control, transaction);
      return;
    }
    ScaleUpRoute* route = nullptr;
    transaction.get_extension(route);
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

  // Which kind of access `transaction` is, as the switch counts them.
  static ScaleUpAccess KindOf(tlm::tlm_generic_payload& transaction) {
    ScaleUpAtomic* atomic = nullptr;
    transaction.get_extension(atomic);
    if (atomic != nullptr) return ScaleUpAccess::kAtomic;
    return transaction.is_read() ? ScaleUpAccess::kRead : ScaleUpAccess::kWrite;
  }

  // A card's port asks to bring the link up, and is answered with the
  // number of the port it is on.
  void AnswerTraining(std::uint32_t port, const ScaleUpLinkControl& control,
                      tlm::tlm_generic_payload& transaction) {
    if (transaction.get_data_length() != 4 ||
        !logic_.Train(port, control.serial_number)) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kLinkDown));
      return;
    }
    StoreLittleEndian(port, std::span{transaction.get_data_ptr(), 4});
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }

  ScaleUpSwitchLogic logic_;
  sc_core::sc_event ports_taken_down_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_SCALE_UP_SWITCH_H_
