#include "socpuppet/core/scale_up_port_logic.h"

#include <cstddef>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/scale_up_port.h"

namespace socpuppet {

namespace {

// Each register is 32 bits wide.
constexpr std::size_t kRegisterBytes = 4;

// The ID field holds every ID a fabric has.
static_assert(SCALE_UP_PORT_ACCELERATOR_ID_ID_MASK + 1 == kScaleUpIds);

}  // namespace

bool ScaleUpPortLogic::ReadRegister(std::uint64_t offset,
                                    std::span<std::uint8_t> out) const {
  if (out.size() != kRegisterBytes) return false;
  std::uint32_t value = 0;
  switch (offset) {
    case SCALE_UP_PORT_CONTROL:
      break;
    case SCALE_UP_PORT_STATUS:
      value = status_ | (up_ ? SCALE_UP_PORT_STATUS_UP : 0U) |
              (training_ ? SCALE_UP_PORT_STATUS_TRAINING : 0U);
      break;
    case SCALE_UP_PORT_INTERRUPT_ENABLE:
      value = interrupt_enable_;
      break;
    case SCALE_UP_PORT_SERIAL_NUMBER:
      value = serial_number_;
      break;
    case SCALE_UP_PORT_FAR_END:
      value = far_end_;
      break;
    case SCALE_UP_PORT_ACCELERATOR_ID:
      value = accelerator_id_;
      break;
    case SCALE_UP_PORT_WINDOW_BASE:
      value = window_base_;
      break;
    case SCALE_UP_PORT_WINDOW_LENGTH:
      value = window_length_;
      break;
    case SCALE_UP_PORT_WINDOW_CONTROL:
      value = window_open_ ? SCALE_UP_PORT_WINDOW_CONTROL_ENABLED : 0U;
      break;
    default:
      return false;
  }
  StoreLittleEndian(value, out);
  return true;
}

bool ScaleUpPortLogic::WriteRegister(std::uint64_t offset,
                                     std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  switch (offset) {
    case SCALE_UP_PORT_CONTROL:
      if ((value & SCALE_UP_PORT_CONTROL_TRAIN) != 0) {
        trains_ = true;
        AskToTrain();
      }
      break;
    case SCALE_UP_PORT_STATUS:
      status_ &= ~(value & SCALE_UP_PORT_STATUS_CHANGED);
      break;
    case SCALE_UP_PORT_INTERRUPT_ENABLE:
      interrupt_enable_ = value & SCALE_UP_PORT_INTERRUPT_ENABLE_CHANGED;
      break;
    case SCALE_UP_PORT_SERIAL_NUMBER:
      serial_number_ = value;
      break;
    case SCALE_UP_PORT_ACCELERATOR_ID:
      accelerator_id_ = value & (SCALE_UP_PORT_ACCELERATOR_ID_ID_MASK |
                                 SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED);
      break;
    case SCALE_UP_PORT_WINDOW_BASE:
      window_base_ = value;
      break;
    case SCALE_UP_PORT_WINDOW_LENGTH:
      window_length_ = value;
      break;
    case SCALE_UP_PORT_WINDOW_CONTROL:
      window_open_ = (value & SCALE_UP_PORT_WINDOW_CONTROL_ENABLED) != 0;
      break;
    default:
      return false;
  }
  return true;
}

bool ScaleUpPortLogic::TakeTrainingAsked() {
  const bool asked = training_asked_;
  training_asked_ = false;
  return asked;
}

void ScaleUpPortLogic::TrainingEnded(std::optional<std::uint32_t> far_end) {
  // A reset ended the training before it was over.
  if (!training_) return;
  training_ = false;
  up_ = far_end.has_value();
  far_end_ = far_end.value_or(0);
  status_ |= SCALE_UP_PORT_STATUS_CHANGED;
}

void ScaleUpPortLogic::FarEndIsReady() {
  if (trains_) AskToTrain();
}

void ScaleUpPortLogic::AskToTrain() {
  if (up_ || training_) return;
  training_ = true;
  training_asked_ = true;
}

void ScaleUpPortLogic::FarEndTookTheLinkDown() {
  if (!up_) return;
  up_ = false;
  far_end_ = 0;
  status_ |= SCALE_UP_PORT_STATUS_CHANGED;
}

std::optional<std::uint16_t> ScaleUpPortLogic::AcceleratorId() const {
  if ((accelerator_id_ & SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED) == 0) {
    return std::nullopt;
  }
  return static_cast<std::uint16_t>(accelerator_id_ &
                                    SCALE_UP_PORT_ACCELERATOR_ID_ID_MASK);
}

std::optional<std::uint64_t> ScaleUpPortLogic::InWindow(
    std::uint64_t address, std::uint64_t length) const {
  if (!window_open_ || address > window_length_ ||
      length > window_length_ - address) {
    return std::nullopt;
  }
  return std::uint64_t{window_base_} + address;
}

}  // namespace socpuppet
