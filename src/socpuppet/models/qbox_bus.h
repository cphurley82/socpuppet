#ifndef SOCPUPPET_MODELS_QBOX_BUS_H_
#define SOCPUPPET_MODELS_QBOX_BUS_H_

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/models/hart_adapter.h"

namespace socpuppet {

// Carries the bus accesses of a CPU of QBox's (qbox_cpu.cpp, dsp_core.cpp)
// to `Out`, the socket of the adapter around it, and settles there what
// QBox leaves to whoever binds to it: the CPU's time, and a line that an
// access changed.
template <typename Out>
class QboxBus {
 public:
  // What QBox's CPU is bound to.
  tlm_utils::simple_target_socket<QboxBus> from_core{"from_core"};

  explicit QboxBus(Out& out) : out_(out) {
    from_core.register_b_transport(this, &QboxBus::b_transport);
    from_core.register_get_direct_mem_ptr(this, &QboxBus::get_direct_mem_ptr);
    from_core.register_transport_dbg(this, &QboxBus::transport_dbg);
  }

  // A target taking back direct memory access it granted earlier.
  void InvalidateDirectMemory(sc_dt::uint64 start, sc_dt::uint64 end) {
    from_core->invalidate_direct_mem_ptr(start, end);
  }

 private:
  // QBox keeps the CPU's time in QEMU's clock, which counts instructions,
  // and hands an access the CPU's lead over SystemC's clock from there. It
  // keeps that lead within the quantum only now and then, when QEMU's
  // timer for the end of a quantum fires, so a lead can be longer, and
  // with no quantum at all every access has one. And what a target adds
  // to the delay, QBox writes back and then forgets: QEMU's clock never
  // had it, and the next access reads the time from there again
  // (docs/upstream.md). So a lead longer than the quantum, before an
  // access or with what the target added, is paid here, by letting the
  // clock catch up. This runs on SystemC's thread: QEMU is a coroutine
  // there.
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& delay) {
    CatchUpIfPastTheQuantum(delay);
    out_->b_transport(transaction, delay);
    CatchUpIfPastTheQuantum(delay);
    LetALineThatChangedBeHeard();
  }
  static void CatchUpIfPastTheQuantum(sc_core::sc_time& delay) {
    if (delay <= tlm::tlm_global_quantum::instance().get()) return;
    sc_core::wait(delay);
    delay = sc_core::SC_ZERO_TIME;
  }
  bool get_direct_mem_ptr(tlm::tlm_generic_payload& transaction,
                          tlm::tlm_dmi& dmi) {
    return out_->get_direct_mem_ptr(transaction, dmi);
  }
  // A debugger's access, before the CPU has run far enough to reach the
  // memory directly. ⚠️ QBox judges it by the payload's response status,
  // which a debug transport need not set: TLM's answer is the count of
  // bytes moved. A target that moved every byte answered.
  unsigned transport_dbg(tlm::tlm_generic_payload& transaction) {
    const unsigned moved = out_->transport_dbg(transaction);
    if (moved == transaction.get_data_length() &&
        transaction.get_response_status() == tlm::TLM_INCOMPLETE_RESPONSE) {
      transaction.set_response_status(tlm::TLM_OK_RESPONSE);
    }
    return moved;
  }

  Out& out_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_QBOX_BUS_H_
