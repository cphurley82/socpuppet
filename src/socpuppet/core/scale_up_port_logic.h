#ifndef SOCPUPPET_CORE_SCALE_UP_PORT_LOGIC_H_
#define SOCPUPPET_CORE_SCALE_UP_PORT_LOGIC_H_

#include <cstdint>
#include <optional>
#include <span>

#include "socpuppet/core/scale_up_link.h"

namespace socpuppet {

// What the accelerator card's scale-up port does, with no simulator
// attached (docs/models/scale-up-port.md): the registers its firmware reads
// and writes (regs/scale_up_port.rdl), how its link is, which ID the card
// has, and where in the card's memory a peer's access lands. Its SystemC
// shell, models/scale_up_port.h, carries the accesses.
class ScaleUpPortLogic {
 public:
  // Reads and writes of the register block, by the CPU. Each returns false,
  // and touches nothing, if the access is refused.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in);

  // Whether the firmware has asked for the link to be trained since this
  // was last asked. Asking again while it is being trained, or while it is
  // up, asks nothing.
  bool TakeTrainingAsked();
  // Training is over: the switch's port `far_end` answered, or nothing did.
  // A training the port was reset in the middle of changes nothing.
  void TrainingEnded(std::optional<std::uint32_t> far_end);
  // The far end has taken the link down.
  void FarEndTookTheLinkDown();
  // The far end will train the link again: the link is trained, as it
  // would be at the firmware's asking, if the firmware has asked once.
  void FarEndIsReady();
  // The card has been reset: the port is as at power-on. If its link was
  // up, the far end is the shell's to tell.
  void Reset() { *this = ScaleUpPortLogic(); }

  bool Up() const { return up_; }
  // Whether the link is being trained: asked for, and not ended or reset.
  bool Training() const { return training_; }
  // What this end tells the far end it is, as the link is trained.
  std::uint32_t SerialNumber() const { return serial_number_; }
  // The card's accelerator ID, once the host has given it one.
  std::optional<std::uint16_t> AcceleratorId() const;

  // Where in the card's memory a peer's access of `length` bytes at
  // `address`, counted from the window's start, lands: nowhere if the
  // window is closed or the access reaches outside it.
  std::optional<std::uint64_t> InWindow(std::uint64_t address,
                                        std::uint64_t length) const;

  // Whether the port is asking for its CPU's attention.
  bool Interrupting() const { return (status_ & interrupt_enable_) != 0; }

 private:
  // Asks for the link to be trained, unless it is up or being trained.
  void AskToTrain();

  bool up_ = false;
  // Whether the firmware has asked for the link to be trained: from then
  // on it is trained again whenever the far end is ready, as a real
  // link's state machine retrains it once it is enabled.
  bool trains_ = false;
  bool training_ = false;
  bool training_asked_ = false;
  // The bits of STATUS the CPU clears, which are CHANGED alone.
  std::uint32_t status_ = 0;
  std::uint32_t interrupt_enable_ = 0;
  std::uint32_t serial_number_ = 0;
  std::uint32_t far_end_ = 0;
  std::uint32_t accelerator_id_ = 0;
  std::uint32_t window_base_ = 0;
  std::uint32_t window_length_ = 0;
  bool window_open_ = false;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SCALE_UP_PORT_LOGIC_H_
