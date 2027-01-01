#include "socpuppet/core/dsp_engine_mailbox.h"

#include <cstddef>
#include <cstdint>
#include <span>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/dsp_engine_mailbox.h"
#include "socpuppet/regs/tensor_engine.h"

namespace socpuppet {

namespace {

// Every register of either side is 32 bits wide.
constexpr std::size_t kWordBytes = 4;

}  // namespace

DspEngineMailbox::DspEngineMailbox(const DspEngineMemory& memory,
                                   DspEngineCore& core,
                                   const MillisecondClock& clock)
    : memory_(memory), core_(core), clock_(clock) {}

bool DspEngineMailbox::ReadRegister(std::uint64_t offset,
                                    std::span<std::uint8_t> out) const {
  if (out.size() != kWordBytes) return false;
  switch (offset) {
    case TENSOR_ENGINE_COMMAND:
      StoreLittleEndian(std::uint32_t{0}, out);
      break;
    case TENSOR_ENGINE_STATUS:
      StoreLittleEndian(status_.Status(), out);
      break;
    case TENSOR_ENGINE_INTERRUPT_ENABLE:
      StoreLittleEndian(status_.InterruptEnable(), out);
      break;
    case TENSOR_ENGINE_LIST_ADDRESS:
      StoreLittleEndian(next_.address, out);
      break;
    case TENSOR_ENGINE_LIST_LENGTH:
      StoreLittleEndian(next_.length, out);
      break;
    case TENSOR_ENGINE_FAILED_AT:
      StoreLittleEndian(failed_at_, out);
      break;
    case TENSOR_ENGINE_FAULT:
      StoreLittleEndian(fault_, out);
      break;
    case TENSOR_ENGINE_PROGRESS:
      StoreLittleEndian(Progress(), out);
      break;
    case TENSOR_ENGINE_RESET:
      StoreLittleEndian(
          std::uint32_t{held_in_reset_ ? TENSOR_ENGINE_RESET_HELD : 0}, out);
      break;
    default:
      return false;
  }
  return true;
}

bool DspEngineMailbox::WriteRegister(std::uint64_t offset,
                                     std::span<const std::uint8_t> in) {
  if (in.size() != kWordBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  if (offset == TENSOR_ENGINE_RESET) {
    HoldInReset((value & TENSOR_ENGINE_RESET_HELD) != 0);
    return true;
  }
  // The other registers read as at power-on for as long as it lasts.
  if (held_in_reset_) return false;
  switch (offset) {
    case TENSOR_ENGINE_COMMAND:
      if (value == TENSOR_ENGINE_COMMAND_ABORT) {
        abort_asked_ = status_.Busy();
        break;
      }
      if (status_.Busy() || crashed_ || value != TENSOR_ENGINE_COMMAND_RUN) {
        return false;
      }
      list_ = next_;
      step_ = 0;
      begun_ = clock_.Milliseconds();
      alive_ = 0;
      failed_at_ = 0;
      fault_ = TENSOR_ENGINE_FAULT_NONE;
      status_.Start();
      core_.Ring();
      break;
    case TENSOR_ENGINE_STATUS:
      status_.WriteStatus(value);
      break;
    case TENSOR_ENGINE_INTERRUPT_ENABLE:
      status_.WriteInterruptEnable(value);
      break;
    case TENSOR_ENGINE_LIST_ADDRESS:
      next_.address = value;
      break;
    case TENSOR_ENGINE_LIST_LENGTH:
      next_.length = value;
      break;
    default:
      return false;
  }
  return true;
}

bool DspEngineMailbox::ReadFirmwareRegister(std::uint64_t offset,
                                            std::span<std::uint8_t> out) const {
  if (out.size() != kWordBytes) return false;
  switch (offset) {
    case DSP_ENGINE_MAILBOX_ASKED:
      StoreLittleEndian(
          (status_.Busy() ? DSP_ENGINE_MAILBOX_ASKED_LIST : 0U) |
              (abort_asked_ ? DSP_ENGINE_MAILBOX_ASKED_ABORT : 0U),
          out);
      break;
    case DSP_ENGINE_MAILBOX_LIST_ADDRESS:
      StoreLittleEndian(list_.address, out);
      break;
    case DSP_ENGINE_MAILBOX_LIST_LENGTH:
      StoreLittleEndian(list_.length, out);
      break;
    case DSP_ENGINE_MAILBOX_STEP:
      StoreLittleEndian(step_, out);
      break;
    case DSP_ENGINE_MAILBOX_ENDED:
    case DSP_ENGINE_MAILBOX_ALIVE:
      StoreLittleEndian(std::uint32_t{0}, out);
      break;
    case DSP_ENGINE_MAILBOX_MEMORY_ADDRESS:
      StoreLittleEndian(memory_.address, out);
      break;
    case DSP_ENGINE_MAILBOX_MEMORY_LENGTH:
      StoreLittleEndian(memory_.length, out);
      break;
    default:
      return false;
  }
  return true;
}

bool DspEngineMailbox::WriteFirmwareRegister(std::uint64_t offset,
                                             std::span<const std::uint8_t> in) {
  if (in.size() != kWordBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  switch (offset) {
    case DSP_ENGINE_MAILBOX_STEP:
      step_ = value;
      break;
    case DSP_ENGINE_MAILBOX_ALIVE:
      alive_ = clock_.Milliseconds() - begun_;
      break;
    case DSP_ENGINE_MAILBOX_ENDED: {
      if (!status_.Busy()) return false;
      const bool carried_out = value == TENSOR_ENGINE_FAULT_NONE;
      fault_ = value;
      crashed_ = value == TENSOR_ENGINE_FAULT_TRAPPED;
      failed_at_ = carried_out ? 0 : step_;
      abort_asked_ = false;
      status_.Finish(carried_out);
      break;
    }
    default:
      return false;
  }
  return true;
}

void DspEngineMailbox::Reset() {
  HoldInReset(false);
  ClearRegisters();
}

void DspEngineMailbox::HoldInReset(bool hold) {
  if (hold == held_in_reset_) return;
  held_in_reset_ = hold;
  if (hold) {
    ClearRegisters();
    core_.Reset();
  } else {
    core_.LetGo();
  }
}

void DspEngineMailbox::ClearRegisters() {
  status_ = CommandStatus();
  next_ = {};
  list_ = {};
  abort_asked_ = false;
  crashed_ = false;
  step_ = 0;
  begun_ = 0;
  alive_ = 0;
  failed_at_ = 0;
  fault_ = TENSOR_ENGINE_FAULT_NONE;
}

std::uint32_t DspEngineMailbox::Progress() const {
  if (!status_.Busy()) return 0;
  return (step_ & TENSOR_ENGINE_PROGRESS_STEP_MASK) |
         (static_cast<std::uint32_t>(alive_)
          << TENSOR_ENGINE_PROGRESS_BEAT_SHIFT);
}

}  // namespace socpuppet
