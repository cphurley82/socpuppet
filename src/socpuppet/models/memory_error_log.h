#ifndef SOCPUPPET_MODELS_MEMORY_ERROR_LOG_H_
#define SOCPUPPET_MODELS_MEMORY_ERROR_LOG_H_

#include <cstdint>
#include <span>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/memory_error_log_logic.h"
#include "socpuppet/models/tie_low.h"

namespace socpuppet {

// 🎭 A stand-in for the error detection of a memory: the log its CPU reads.
// This is the SystemC wrapper, and what the registers mean is in
// MemoryErrorLogLogic.
//
// It is beside the memory and not in the way to it: whoever holds it, a
// test say, calls Found() for each error the memory is to have, and what
// the memory holds is left as it is.
class MemoryErrorLog : public sc_core::sc_module {
 public:
  // The register block.
  tlm_utils::simple_target_socket<MemoryErrorLog> cpu{"cpu"};
  // High while the log has something to tell the CPU that the CPU asked to
  // be told.
  sc_core::sc_out<bool> irq{"irq"};
  // As it rises, the log is as at power-on.
  sc_core::sc_in<bool> reset{"reset"};

  explicit MemoryErrorLog(const sc_core::sc_module_name& name)
      : sc_module(name) {
    cpu.register_b_transport(this, &MemoryErrorLog::b_transport);
    cpu.register_transport_dbg(this, &MemoryErrorLog::transport_dbg);
    SC_METHOD(StartAgain);
    sensitive << reset.pos();
    dont_initialize();
    SC_METHOD(DriveTheLine);
    sensitive << changed_;
    dont_initialize();
  }

  // The memory has an error, `address` bytes from its start, now. The
  // registers say so at once, and `irq` a delta cycle later: whoever calls
  // this may be a script between two runs.
  void Found(std::uint32_t address, bool corrected) {
    logic_.Found(address, corrected);
    changed_.notify(sc_core::SC_ZERO_TIME);
  }

 private:
  void before_end_of_elaboration() override {
    TieLowIfUnconnected(reset, tied_low_);
  }

  void b_transport(tlm::tlm_generic_payload& transaction, sc_core::sc_time&) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    const bool taken =
        transaction.is_read()
            ? logic_.ReadRegister(transaction.get_address(), data)
            : logic_.WriteRegister(transaction.get_address(), data);
    transaction.set_response_status(taken ? tlm::TLM_OK_RESPONSE
                                          : tlm::TLM_ADDRESS_ERROR_RESPONSE);
    changed_.notify(sc_core::SC_ZERO_TIME);
  }

  // Debug transport: a debugger looks at the registers and changes nothing.
  // Returns the number of bytes transferred.
  unsigned transport_dbg(tlm::tlm_generic_payload& transaction) {
    const bool read = transaction.is_read() &&
                      logic_.ReadRegister(transaction.get_address(),
                                          {transaction.get_data_ptr(),
                                           transaction.get_data_length()});
    return read ? transaction.get_data_length() : 0;
  }

  void StartAgain() {
    logic_.Reset();
    changed_.notify(sc_core::SC_ZERO_TIME);
  }

  // The one process that writes `irq`.
  void DriveTheLine() { irq.write(logic_.Interrupting()); }

  MemoryErrorLogLogic logic_;
  // What `irq` is to be may have changed.
  sc_core::sc_event changed_;
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_MEMORY_ERROR_LOG_H_
