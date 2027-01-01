#ifndef SOCPUPPET_MODELS_DSP_CORE_H_
#define SOCPUPPET_MODELS_DSP_CORE_H_

#include <cstddef>
#include <cstdint>
#include <memory>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>

namespace socpuppet {

// Where a DspCore finds things, and how much of it there is.
struct DspCoreConfig {
  // The address of the first instruction it executes: the first of its
  // table of events, a multiple of 256.
  std::uint32_t reset_vector;
  // Where the core finds its interrupt controller's registers, which are
  // the core's own: an access of the core's there never reaches the bus.
  std::uint32_t interrupt_controller;
};

// A DSP (digital signal processor) core with a vector unit: the kind of
// processor an accelerator card's engines are made of. It is QEMU's model
// of the Hexagon architecture, inside SystemC by way of QBox, as QboxCpu is
// of RISC-V: one hardware thread, its TLB and its interrupt controller.
//
// Only a build with QBox built for it has this class (tools/build_qbox.py
// --dsp). QEMU runs as a coroutine on SystemC's thread and counts
// instructions for time, 1 ns each, so that two runs of one program agree.
//
// QBox's headers stay out of this one, as they do out of qbox_cpu.h.
class DspCore : public sc_core::sc_module {
 public:
  // Every fetch, load and store leaves through here.
  tlm_utils::simple_initiator_socket<DspCore> socket{"socket"};
  // The interrupt controller's first inputs. A rise is one interrupt, and
  // one that comes while its input is off is kept until firmware arms the
  // input. Left unconnected, one is tied low.
  static constexpr std::size_t kInterrupts = 8;
  sc_core::sc_vector<sc_core::sc_in<bool>> irq{"irq", kInterrupts};
  // While high, the core does nothing. When it goes low, the core starts
  // from its reset vector, and its interrupt controller with every input
  // off. ⚠️ QEMU keeps the core's global registers and its TLB as they
  // were: firmware sets those it relies on (firmware/dsp/start.S). Left
  // unconnected, it is tied low.
  sc_core::sc_in<bool> reset{"reset"};

  DspCore(const sc_core::sc_module_name& name, const DspCoreConfig& config);
  ~DspCore() override;

  // Whether the core is in reset: from when it hears of one until it is
  // about to start again. An access that it had begun before may still come
  // out of `socket` meanwhile, and none that it begins after.
  bool InReset() const { return in_reset_; }
  const sc_core::sc_event& InResetChanged() const { return in_reset_changed_; }

  // SystemC's last chance to bind a port. By now we know whether anyone
  // connected the inputs.
  void before_end_of_elaboration() override;

 private:
  struct Core;

  // QBox's parts, configured before they are built, as they must be.
  static std::unique_ptr<Core> MakeCore(DspCore& dsp,
                                        const DspCoreConfig& config);
  // A target taking back direct memory access it granted earlier.
  void invalidate_direct_mem_ptr(sc_dt::uint64 start, sc_dt::uint64 end);

  void OnInterrupts();
  // A thread, because QBox's CPU waits while it finishes a reset.
  [[noreturn]] void OnReset();

  // What an input left unconnected is bound to.
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
  std::unique_ptr<Core> core_;
  bool in_reset_ = false;
  sc_core::sc_event in_reset_changed_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_DSP_CORE_H_
