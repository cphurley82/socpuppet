#ifndef SOCPUPPET_MODELS_DSP_ENGINE_H_
#define SOCPUPPET_MODELS_DSP_ENGINE_H_

#include <cstdint>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/dsp_engine_mailbox.h"
#include "socpuppet/core/elf_image.h"
#include "socpuppet/models/command_device.h"
#include "socpuppet/models/dsp_core.h"
#include "socpuppet/models/memory.h"
#include "socpuppet/models/tie_low.h"

namespace socpuppet {

// The accelerator card's engine as a real one is made: a DSP core that runs
// firmware of its own (firmware/dsp/engine) behind the registers of the
// 🎭 tensor engine, which it can take the place of. The card's CPU gives it
// a list of steps, the mailbox rings the core's doorbell, and the firmware
// carries the steps out and says in the mailbox how that went.
//
// The core finds at its addresses, all of them the build's
// (cmake/DspFirmware.cmake):
//
//   the program's memory, which is the engine's own,
//   the firmware's side of the mailbox (DspEngineMailbox),
//   the core's interrupt controller, whose input 0 is the doorbell,
//   and everything else through `local`, at the card's own addresses.
//
// `cpu` is the register block and `irq` its interrupt line (see
// CommandDevice). 🚧 Nothing goes out through `remote`, the way to other
// cards, yet. While `reset`, the card's reset, is high, the core does
// nothing; as it rises the registers are as at power-on, and as it falls
// the firmware starts afresh. The CPU can do the same to this engine alone,
// with a register. Without firmware the core is never let go.
//
// Only a build whose QBox has the DSP core has this class.
class DspEngine : public CommandDevice<DspEngineMailbox>,
                  private DspEngineCore,
                  private MillisecondClock {
 public:
  tlm_utils::simple_initiator_socket<DspEngine> local{"local"};
  tlm_utils::simple_initiator_socket<DspEngine> remote{"remote"};
  sc_core::sc_in<bool> reset{"reset"};

  // `memory` is what the firmware may touch of the card's: whole pages of
  // 4 KiB, past the engine's own addresses. Any other is refused.
  DspEngine(const sc_core::sc_module_name& name, const DspEngineMemory& memory);

  void before_end_of_elaboration() override;

  // Puts the firmware in the program's memory, once, and lets the core go.
  // Throws std::invalid_argument for a program that was not linked to be there.
  void LoadFirmware(const ElfImage& firmware);

 private:
  // The core's bus.
  void FromCore(tlm::tlm_generic_payload& transaction, sc_core::sc_time& delay);
  unsigned FromCoreDebug(tlm::tlm_generic_payload& transaction);
  bool FromCoreDirect(tlm::tlm_generic_payload& transaction, tlm::tlm_dmi& dmi);
  void TakeBackDirect(sc_dt::uint64 start, sc_dt::uint64 end);

  void Ring() override;
  void Reset() override;
  void LetGo() override;
  std::uint64_t Milliseconds() const override;
  void DriveTheDoorbell();
  void DriveTheCoresReset();
  // Whether what the core does is still the doing of the firmware that a
  // reset has ended, and so is to reach nothing past the engine's memory.
  bool IsOfBeforeTheReset() const;

  DspEngineMailbox mailbox_;
  Memory program_;
  DspCore core_;
  tlm_utils::simple_target_socket<DspEngine> from_core_{"from_core"};
  tlm_utils::simple_initiator_socket<DspEngine> to_program_{"to_program"};
  sc_core::sc_signal<bool> doorbell_{"doorbell"};
  sc_core::sc_signal<bool> core_reset_{"core_reset"};
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
  sc_core::sc_event rung_;
  sc_core::sc_event loaded_;
  sc_core::sc_event reset_asked_;
  // Whether there was a reset that the core has not begun yet.
  bool reset_due_ = false;
  bool has_firmware_ = false;
  // Whether the doorbell is still to rise.
  bool ring_ = false;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_DSP_ENGINE_H_
