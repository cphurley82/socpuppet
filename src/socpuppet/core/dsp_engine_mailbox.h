#ifndef SOCPUPPET_CORE_DSP_ENGINE_MAILBOX_H_
#define SOCPUPPET_CORE_DSP_ENGINE_MAILBOX_H_

#include <cstdint>
#include <span>

#include "socpuppet/core/command_status.h"

namespace socpuppet {

// What the DSP engine's mailbox does to the engine's core.
class DspEngineCore {
 public:
  virtual ~DspEngineCore() = default;
  // Wakes its firmware: the interrupt that says there is a list.
  virtual void Ring() = 0;
  // Resets the core, which is then held in its reset until it is let go.
  // That may be at once: the core is to be reset all the same.
  virtual void Reset() = 0;
  virtual void LetGo() = 0;
};

// The time, for the mailbox to note when the firmware was last heard of.
class MillisecondClock {
 public:
  virtual ~MillisecondClock() = default;
  virtual std::uint64_t Milliseconds() const = 0;
};

// The memory of the card's that the DSP engine is given: all that its
// firmware may touch of it.
struct DspEngineMemory {
  std::uint32_t address;
  std::uint32_t length;
};

// What stands between the card's CPU and the firmware of the DSP engine,
// with no simulator attached. The CPU's side is the tensor engine's
// registers (regs/tensor_engine.rdl), as the 🎭 stand-in has them. The
// firmware's side (regs/dsp_engine_mailbox.rdl) is where it reads which
// list there is, and says how the list went.
//
// The CPU's side fits the CommandLogic concept, so the engine's SystemC
// shell is a CommandDevice.
class DspEngineMailbox {
 public:
  DspEngineMailbox(const DspEngineMemory& memory, DspEngineCore& core,
                   const MillisecondClock& clock);

  // The CPU's side. Each returns false if there is no such access.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in);
  // The firmware carries a list out, so there is never anything to do here.
  static bool CarryOut() { return false; }
  // Whether the engine is asking for the CPU's attention.
  bool Interrupting() const { return status_.Interrupting(); }

  // The firmware's side.
  bool ReadFirmwareRegister(std::uint64_t offset,
                            std::span<std::uint8_t> out) const;
  bool WriteFirmwareRegister(std::uint64_t offset,
                             std::span<const std::uint8_t> in);

  // The card has been reset: both sides are as at power-on, and a core that
  // the CPU was holding in reset is let go.
  void Reset();

  // Whether the CPU holds the engine in reset.
  bool HeldInReset() const { return held_in_reset_; }

 private:
  struct List {
    std::uint32_t address = 0;
    std::uint32_t length = 0;
  };

  // What the CPU asks with RESET.
  void HoldInReset(bool hold);
  void ClearRegisters();
  // What the CPU reads of the list under way, if there is one.
  std::uint32_t Progress() const;

  DspEngineMemory memory_;
  DspEngineCore& core_;
  const MillisecondClock& clock_;
  CommandStatus status_;
  bool held_in_reset_ = false;
  // Whether the firmware has said that it crashed, and not been reset since.
  bool crashed_ = false;
  // What the CPU's registers say, and what they said at the last RUN.
  List next_;
  List list_;
  bool abort_asked_ = false;
  std::uint32_t step_ = 0;
  // When the last RUN was, and how long after it the firmware last said that
  // it is alive, in milliseconds.
  std::uint64_t begun_ = 0;
  std::uint64_t alive_ = 0;
  std::uint32_t failed_at_ = 0;
  std::uint32_t fault_ = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_DSP_ENGINE_MAILBOX_H_
