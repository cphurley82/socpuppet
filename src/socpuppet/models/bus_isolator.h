#ifndef SOCPUPPET_MODELS_BUS_ISOLATOR_H_
#define SOCPUPPET_MODELS_BUS_ISOLATOR_H_

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/models/tie_low.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

// Stands between a bus master and its bus, and cuts the one off from the
// other while `isolate` is high: an access goes no further, a write is
// lost and a read is all zeros. While it is low every access passes,
// unchanged and in no time.
//
// It is for a master that is reset together with what it reaches. The
// lines of such a reset do not all rise in the same delta cycle, and the
// master may not stop at once, so without this it could still write to a
// block that has just been reset.
//
//   master ─▶ target ──╱ ──▶ initiator ─▶ bus
//                      ▲
//                   isolate
//
// A debugger's look passes at any time. So does an access to memory that
// the master was given a pointer to (DMI) before: it does not come this
// way at all.
class BusIsolator : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<BusIsolator> target{"target"};
  tlm_utils::simple_initiator_socket<BusIsolator> initiator{"initiator"};
  sc_core::sc_in<bool> isolate{"isolate"};

  explicit BusIsolator(const sc_core::sc_module_name& name) : sc_module(name) {
    target.register_b_transport(this, &BusIsolator::Pass);
    target.register_transport_dbg(this, &BusIsolator::PassDebug);
    target.register_get_direct_mem_ptr(this, &BusIsolator::PassDmiRequest);
    initiator.register_invalidate_direct_mem_ptr(
        this, &BusIsolator::PassInvalidation);
  }

 private:
  void before_end_of_elaboration() override {
    TieLowIfUnconnected(isolate, tied_low_);
  }

  void Pass(tlm::tlm_generic_payload& transaction, sc_core::sc_time& delay) {
    if (isolate.read()) {
      DropAccess(transaction);
      return;
    }
    initiator->b_transport(transaction, delay);
  }
  unsigned PassDebug(tlm::tlm_generic_payload& transaction) {
    return initiator->transport_dbg(transaction);
  }
  bool PassDmiRequest(tlm::tlm_generic_payload& transaction,
                      tlm::tlm_dmi& dmi) {
    return initiator->get_direct_mem_ptr(transaction, dmi);
  }
  void PassInvalidation(sc_dt::uint64 start, sc_dt::uint64 end) {
    target->invalidate_direct_mem_ptr(start, end);
  }

  sc_core::sc_signal<bool> tied_low_{"tied_low"};
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_BUS_ISOLATOR_H_
