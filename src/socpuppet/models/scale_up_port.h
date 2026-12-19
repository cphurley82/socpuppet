#ifndef SOCPUPPET_MODELS_SCALE_UP_PORT_H_
#define SOCPUPPET_MODELS_SCALE_UP_PORT_H_

#include <array>
#include <cstdint>
#include <optional>
#include <span>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_port_logic.h"
#include "socpuppet/core/time.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/models/tie_low.h"
#include "socpuppet/platform/time_conversion.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

// The accelerator card's scale-up port: its end of the link to the switch
// that joins it to other cards (docs/models/scale-up-port.md). This is the
// SystemC shell; what the registers do, and where a peer's access lands,
// is ScaleUpPortLogic.
//
//   cpu        its registers, as the card's CPU reaches them
//   engine     accesses for peers, from the card's tensor engine, each with
//              a ScaleUpRoute that says which accelerator ID it is for
//   link       towards the switch
//   from_link  from the switch: peers' accesses, and the link going down
//              or the switch's port being let up again
//   local      into the card's memory, where a peer's access lands
//   irq        high while the link has changed and the CPU asked to know
//   reset      the card's reset: as it rises, the port is as at power-on,
//              and the switch is told if the link was up
class ScaleUpPort : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<ScaleUpPort> cpu{"cpu"};
  tlm_utils::simple_target_socket<ScaleUpPort> engine{"engine"};
  tlm_utils::simple_initiator_socket<ScaleUpPort> link{"link"};
  tlm_utils::simple_target_socket<ScaleUpPort> from_link{"from_link"};
  tlm_utils::simple_initiator_socket<ScaleUpPort> local{"local"};
  sc_core::sc_out<bool> irq{"irq"};
  sc_core::sc_in<bool> reset{"reset"};

  // `training` is how long bringing the link up takes.
  ScaleUpPort(const sc_core::sc_module_name& name, Picoseconds training)
      : sc_module(name), training_(ToScTime(training)) {
    cpu.register_b_transport(this, &ScaleUpPort::AccessRegisters);
    cpu.register_transport_dbg(this, &ScaleUpPort::LookAtRegisters);
    engine.register_b_transport(this, &ScaleUpPort::Send);
    from_link.register_b_transport(this, &ScaleUpPort::Receive);
    SC_THREAD(Train);
    SC_THREAD(Reset);
    SC_METHOD(DriveTheLine);
    sensitive << line_may_have_changed_;
    dont_initialize();
  }

  void before_end_of_elaboration() override {
    TieLowIfUnconnected(reset, tied_low_);
  }

 private:
  void AccessRegisters(tlm::tlm_generic_payload& transaction,
                       sc_core::sc_time& /*delay*/) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    const bool ok = transaction.is_read()
                        ? logic_.ReadRegister(transaction.get_address(), data)
                        : logic_.WriteRegister(transaction.get_address(), data);
    transaction.set_response_status(ok ? tlm::TLM_OK_RESPONSE
                                       : tlm::TLM_ADDRESS_ERROR_RESPONSE);
    if (transaction.is_write()) {
      training_asked_.notify(sc_core::SC_ZERO_TIME);
      line_may_have_changed_.notify(sc_core::SC_ZERO_TIME);
    }
  }

  // A debugger may look at the registers, and not touch them.
  unsigned LookAtRegisters(tlm::tlm_generic_payload& transaction) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    return transaction.is_read() &&
                   logic_.ReadRegister(transaction.get_address(), data)
               ? transaction.get_data_length()
               : 0;
  }

  // 🎭 Training stands in for a real link's: it takes `training_`, and
  // then asks the far end once. Whatever answers is the switch's port.
  void Train() {
    for (;;) {
      wait(training_asked_);
      if (!logic_.TakeTrainingAsked()) continue;
      wait(training_);
      // A reset in the meantime ended it: the far end hears nothing.
      if (!logic_.Training()) continue;
      std::array<std::uint8_t, 4> port{};
      tlm::tlm_generic_payload transaction;
      SetUpAccess(transaction, tlm::TLM_READ_COMMAND, 0, port);
      ScaleUpLinkControl asking(ScaleUpLinkMessage::kTrain,
                                logic_.SerialNumber());
      transaction.set_extension(&asking);
      sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
      link->b_transport(transaction, delay);
      transaction.clear_extension(&asking);
      logic_.TrainingEnded(
          transaction.is_response_ok()
              ? std::optional{LoadLittleEndian<std::uint32_t>(port)}
              : std::nullopt);
      line_may_have_changed_.notify(sc_core::SC_ZERO_TIME);
    }
  }

  // The card is reset: the port forgets everything, and a link that was
  // up goes down, which the switch is told, as a real link's far end sees
  // its partner go quiet.
  void Reset() {
    for (;;) {
      wait(reset.posedge_event());
      const bool was_up = logic_.Up();
      logic_.Reset();
      line_may_have_changed_.notify(sc_core::SC_ZERO_TIME);
      if (!was_up) continue;
      std::array<std::uint8_t, 4> nothing{};
      tlm::tlm_generic_payload transaction;
      SetUpAccess(transaction, tlm::TLM_WRITE_COMMAND, 0, nothing);
      ScaleUpLinkControl down(ScaleUpLinkMessage::kDown, 0);
      transaction.set_extension(&down);
      sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
      link->b_transport(transaction, delay);
      transaction.clear_extension(&down);
    }
  }

  // An access the engine sends to a peer: it goes out of `link` as the
  // card's, if the link is up and the card has its ID.
  void Send(tlm::tlm_generic_payload& transaction, sc_core::sc_time& delay) {
    ScaleUpRoute* route = nullptr;
    transaction.get_extension(route);
    if (route == nullptr) {
      // Nothing says which peer it is for.
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kNoRoute));
      return;
    }
    const std::optional<std::uint16_t> id = logic_.AcceleratorId();
    if (!id) {
      // No route leads back to a card with no ID, whatever its link.
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kNoRoute));
      return;
    }
    if (!logic_.Up()) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kLinkDown));
      return;
    }
    route->source = *id;
    link->b_transport(transaction, delay);
  }

  // What comes from the switch: the link's own messages, and peers'
  // accesses, which land in the card's memory inside its window.
  void Receive(tlm::tlm_generic_payload& transaction, sc_core::sc_time& delay) {
    ScaleUpLinkControl* control = nullptr;
    transaction.get_extension(control);
    if (control != nullptr) {
      // The switch has taken the link down, or let its port up again.
      if (control->message == ScaleUpLinkMessage::kUp) {
        logic_.FarEndIsReady();
        training_asked_.notify(sc_core::SC_ZERO_TIME);
      } else {
        logic_.FarEndTookTheLinkDown();
      }
      line_may_have_changed_.notify(sc_core::SC_ZERO_TIME);
      transaction.set_response_status(tlm::TLM_OK_RESPONSE);
      return;
    }
    if (!logic_.Up()) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kLinkDown));
      return;
    }
    const std::optional<std::uint64_t> at = logic_.InWindow(
        transaction.get_address(), transaction.get_data_length());
    if (!at) {
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kOutsideWindow));
      return;
    }
    ScaleUpAtomic* atomic = nullptr;
    transaction.get_extension(atomic);
    if (atomic != nullptr) {
      DoAtomic(transaction, *atomic, *at);
      return;
    }
    const AtAddress in_memory(transaction, *at);
    local->b_transport(transaction, delay);
  }

  // 💡 The read and the write are made with nothing between them, so long
  // as nothing reached through `local` waits: no other process runs
  // between the two, the other atomics among them. ⚠️ The card's own CPU
  // and engine reach its memory by its bus, not through here, and are not
  // ordered against a peer's atomics.
  void DoAtomic(tlm::tlm_generic_payload& transaction,
                const ScaleUpAtomic& atomic, std::uint64_t at) {
    std::array<std::uint8_t, 4> old{};
    if (transaction.get_data_length() != old.size()) {
      // An atomic is on one word of the window, and anything else is on
      // no word of it.
      transaction.set_response_status(StatusOf(ScaleUpOutcome::kOutsideWindow));
      return;
    }
    const tlm::tlm_response_status read =
        Transport(local, tlm::TLM_READ_COMMAND, at, old);
    if (read != tlm::TLM_OK_RESPONSE) {
      transaction.set_response_status(read);
      return;
    }
    const auto was = LoadLittleEndian<std::uint32_t>(old);
    const auto becomes = LittleEndianBytes(
        AfterAtomic(atomic.operation, was, atomic.operand, atomic.compare));
    transaction.set_response_status(
        Transport(local, tlm::TLM_WRITE_COMMAND, at, WriteData(becomes)));
    StoreLittleEndian(was, std::span{transaction.get_data_ptr(), old.size()});
  }

  // The only process that writes the line.
  void DriveTheLine() { irq.write(logic_.Interrupting()); }

  ScaleUpPortLogic logic_;
  sc_core::sc_time training_;
  sc_core::sc_event training_asked_;
  sc_core::sc_event line_may_have_changed_;
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_SCALE_UP_PORT_H_
