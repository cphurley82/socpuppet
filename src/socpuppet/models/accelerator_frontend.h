#ifndef SOCPUPPET_MODELS_ACCELERATOR_FRONTEND_H_
#define SOCPUPPET_MODELS_ACCELERATOR_FRONTEND_H_

#include <cstddef>
#include <span>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/accelerator_frontend_logic.h"
#include "socpuppet/models/interrupt_lines.h"
#include "socpuppet/models/tie_low.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

// The frontend of socpuppet's accelerator card: the hardware between the
// host and the card's firmware. This is the SystemC wrapper, and the
// logic is in AcceleratorFrontendLogic.
//
// To the host it is a function with no PCIe around it: `bar0` is the
// register block a PCIe endpoint puts behind its first base address
// register, and `irq` has the lines for its interrupt vectors, one for
// each of its channels. It has no way into the host's memory of its own: the
// card's firmware reads the requests and writes the responses there, with the
// card's DMA engine.
//
// To the card's own CPU it is a device on its bus: `cpu` is a second
// register block, and `cpu_irq` is high while the frontend has something
// to tell the CPU that the CPU asked to be told.
//
// When the host resets the card, `card_reset` is high for kResetHeld: the
// card's CPU, tensor engine and scale-up port are reset by it, and the
// frontend resets itself.
//
// On a card that reports its errors, `bite` is the line of the CPU's
// watchdog: it says that the firmware has hung, which nothing the firmware
// writes could.
class AcceleratorFrontend : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<AcceleratorFrontend> bar0{"bar0"};
  // A line for each of the host's vectors that are the frontend's: the
  // control channel's, then one for each data channel, and then the event
  // ring's, on a card that reports its errors.
  sc_core::sc_vector<sc_core::sc_out<bool>> irq;
  tlm_utils::simple_target_socket<AcceleratorFrontend> cpu{"cpu"};
  sc_core::sc_out<bool> cpu_irq{"cpu_irq"};
  sc_core::sc_out<bool> card_reset{"card_reset"};
  // May be left unconnected, and is then low.
  sc_core::sc_in<bool> bite{"bite"};

  // How long the card is held in reset: long enough for every part of it
  // to see the line, and short beside anything the host waits for.
  static constexpr double kResetHeldNs = 1000;

  // `straps` are what the board says of the card, for its firmware.
  AcceleratorFrontend(const sc_core::sc_module_name& name,
                      AcceleratorFrontendLogic::Straps straps)
      : sc_module(name),
        irq("irq",
            1 + std::size_t{straps.channels} + (straps.reports_errors ? 1 : 0)),
        logic_(straps),
        host_lines_("host_lines", irq, logic_.HostInterrupts()) {
    bar0.register_b_transport(this, &AcceleratorFrontend::HostTransport);
    bar0.register_transport_dbg(this, &AcceleratorFrontend::HostDebugTransport);
    cpu.register_b_transport(this, &AcceleratorFrontend::CpuTransport);
    cpu.register_transport_dbg(this, &AcceleratorFrontend::CpuDebugTransport);
    SC_METHOD(DriveTheCpusLine);
    sensitive << cpus_line_may_have_changed_;
    dont_initialize();
    SC_THREAD(HoldTheCardInReset);
    SC_METHOD(Bitten);
    sensitive << bite.pos();
    dont_initialize();
  }

 private:
  void before_end_of_elaboration() override {
    TieLowIfUnconnected(bite, tied_low_);
  }

  static std::span<std::uint8_t> DataOf(tlm::tlm_generic_payload& transaction) {
    return {transaction.get_data_ptr(), transaction.get_data_length()};
  }

  bool Host(tlm::tlm_generic_payload& transaction) {
    return transaction.is_read()
               ? logic_.ReadHostRegister(transaction.get_address(),
                                         DataOf(transaction))
               : logic_.WriteHostRegister(transaction.get_address(),
                                          DataOf(transaction));
  }

  bool Cpu(tlm::tlm_generic_payload& transaction) {
    return transaction.is_read()
               ? logic_.ReadCpuRegister(transaction.get_address(),
                                        DataOf(transaction))
               : logic_.WriteCpuRegister(transaction.get_address(),
                                         DataOf(transaction));
  }

  void HostTransport(tlm::tlm_generic_payload& transaction, sc_core::sc_time&) {
    const bool ok = Host(transaction);
    transaction.set_response_status(ok ? tlm::TLM_OK_RESPONSE
                                       : tlm::TLM_ADDRESS_ERROR_RESPONSE);
    if (transaction.is_write()) SomethingMayHaveChanged();
    if (logic_.TakeResetAsked()) {
      in_reset_ = true;
      reset_asked_.notify(sc_core::SC_ZERO_TIME);
    }
  }

  void Bitten() {
    logic_.TheWatchdogBit();
    SomethingMayHaveChanged();
  }

  void HoldTheCardInReset() {
    for (;;) {
      wait(reset_asked_);
      card_reset.write(true);
      wait(sc_core::sc_time(kResetHeldNs, sc_core::SC_NS));
      card_reset.write(false);
      in_reset_ = false;
    }
  }

  // Debug transport: the host's register block as a debugger sees it, in
  // no simulated time. Returns the bytes transferred, which is none if
  // nothing is there. A write lands, and nobody is told until the next
  // real write.
  unsigned HostDebugTransport(tlm::tlm_generic_payload& transaction) {
    return Host(transaction) ? transaction.get_data_length() : 0;
  }

  // Until the card's reset is over its CPU is not heard. The frontend has
  // reset itself as the host asked, a few delta cycles before the CPU is
  // stopped, and what the old firmware wrote in those would be found by
  // the new one, and by the host.
  void CpuTransport(tlm::tlm_generic_payload& transaction, sc_core::sc_time&) {
    if (in_reset_) {
      DropAccess(transaction);
      return;
    }
    const bool ok = Cpu(transaction);
    transaction.set_response_status(ok ? tlm::TLM_OK_RESPONSE
                                       : tlm::TLM_ADDRESS_ERROR_RESPONSE);
    if (transaction.is_write()) SomethingMayHaveChanged();
  }

  // Debug transport: the CPU's register block as a debugger sees it. A
  // debugger can look and cannot touch: a response tail moved this way
  // would be something the firmware never did.
  unsigned CpuDebugTransport(tlm::tlm_generic_payload& transaction) {
    return transaction.is_read() && Cpu(transaction)
               ? transaction.get_data_length()
               : 0;
  }

  void SomethingMayHaveChanged() {
    host_lines_.Update();
    cpus_line_may_have_changed_.notify();
  }

  // The only process that writes the CPU's line: a SystemC signal takes
  // one writer, and both register blocks change what it should say.
  void DriveTheCpusLine() { cpu_irq.write(logic_.CpuInterrupting()); }

  AcceleratorFrontendLogic logic_;
  // Writes `irq` from what the logic asks of the host.
  InterruptLines host_lines_;
  // Notified when what the CPU's line should say may have changed.
  sc_core::sc_event cpus_line_may_have_changed_;
  // Notified when the host has asked for the card to be reset.
  sc_core::sc_event reset_asked_;
  // From then until `card_reset` falls.
  bool in_reset_ = false;
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_ACCELERATOR_FRONTEND_H_
