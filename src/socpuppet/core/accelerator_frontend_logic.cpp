#include "socpuppet/core/accelerator_frontend_logic.h"

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/accelerator_frontend.h"
#include "socpuppet/regs/accelerator_rings.h"

namespace socpuppet {

namespace {

// Each register is 32 bits wide. Where each one is, and what its bits
// mean, are the register maps' names for them, which the firmware, the
// host's runtime and the docs go by as well.
constexpr std::size_t kRegisterBytes = 4;

std::uint32_t Low(std::uint64_t value) {
  return static_cast<std::uint32_t>(value);
}
std::uint32_t High(std::uint64_t value) {
  return static_cast<std::uint32_t>(value >> 32U);
}
void SetLow(std::uint64_t& into, std::uint32_t value) {
  into = (into & ~std::uint64_t{0xFFFF'FFFF}) | value;
}
void SetHigh(std::uint64_t& into, std::uint32_t value) {
  into = (into & 0xFFFF'FFFF) | (std::uint64_t{value} << 32U);
}

// The bits of the status register that may interrupt the CPU, which are
// all of them.
constexpr std::uint32_t kCanInterrupt =
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_ENABLED |
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DISABLED |
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DOORBELL |
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_RESPONSES_READ |
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_LOADER_OFFERED |
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_IMAGE_ANSWERED;

// The bits of the boot status register that may interrupt the host, which
// are all of them.
constexpr std::uint32_t kCanInterruptTheHost =
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE |
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOADER_RESULT |
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_IMAGE_ASK |
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOG;

}  // namespace

AcceleratorFrontendLogic::AcceleratorFrontendLogic(Straps straps)
    : straps_(straps) {
  if (straps.boots_from_host) {
    boot_stage_ = ACCELERATOR_RINGS_BOOT_STAGE_STARTING;
  }
}

std::optional<std::uint32_t> AcceleratorFrontendLogic::ReadBootRegister(
    std::uint64_t offset) const {
  switch (offset) {
    case ACCELERATOR_RINGS_BOOT_STAGE:
      return boot_stage_;
    case ACCELERATOR_RINGS_LOADER_ADDRESS_LOW:
      return Low(loader_address_);
    case ACCELERATOR_RINGS_LOADER_ADDRESS_HIGH:
      return High(loader_address_);
    case ACCELERATOR_RINGS_LOADER_LENGTH:
      return loader_length_;
    case ACCELERATOR_RINGS_LOADER_RESULT:
      return loader_result_;
    case ACCELERATOR_RINGS_IMAGE_ASK:
      return image_ask_;
    case ACCELERATOR_RINGS_IMAGE_NUMBER:
      return image_number_;
    case ACCELERATOR_RINGS_IMAGE_OFFSET:
      return image_offset_;
    case ACCELERATOR_RINGS_IMAGE_LENGTH:
      return image_length_;
    case ACCELERATOR_RINGS_IMAGE_RESULT:
      return image_result_;
    case ACCELERATOR_RINGS_IMAGE_ADDRESS_LOW:
      return Low(image_address_);
    case ACCELERATOR_RINGS_IMAGE_ADDRESS_HIGH:
      return High(image_address_);
    case ACCELERATOR_RINGS_IMAGE_ANSWER:
      return image_answer_;
    case ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_LOW:
      return Low(boot_log_address_);
    case ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_HIGH:
      return High(boot_log_address_);
    case ACCELERATOR_RINGS_BOOT_LOG_SIZE:
      return boot_log_size_;
    case ACCELERATOR_RINGS_BOOT_LOG_LENGTH:
      return boot_log_length_;
    default:
      return std::nullopt;
  }
}

bool AcceleratorFrontendLogic::ReadHostRegister(
    std::uint64_t offset, std::span<std::uint8_t> out) const {
  if (out.size() != kRegisterBytes) return false;
  std::uint32_t value = 0;
  switch (offset) {
    case ACCELERATOR_RINGS_CONTROL:
      value = enabled_ ? ACCELERATOR_RINGS_CONTROL_ENABLE : 0U;
      break;
    case ACCELERATOR_RINGS_STATUS:
      value = ready_ ? ACCELERATOR_RINGS_STATUS_READY : 0U;
      break;
    case ACCELERATOR_RINGS_REQUEST_BASE_LOW:
      value = Low(requests_.base);
      break;
    case ACCELERATOR_RINGS_REQUEST_BASE_HIGH:
      value = High(requests_.base);
      break;
    case ACCELERATOR_RINGS_REQUEST_SLOTS:
      value = requests_.slots;
      break;
    case ACCELERATOR_RINGS_REQUEST_HEAD:
      value = requests_.head;
      break;
    case ACCELERATOR_RINGS_REQUEST_TAIL:
      value = requests_.tail;
      break;
    case ACCELERATOR_RINGS_RESPONSE_BASE_LOW:
      value = Low(responses_.base);
      break;
    case ACCELERATOR_RINGS_RESPONSE_BASE_HIGH:
      value = High(responses_.base);
      break;
    case ACCELERATOR_RINGS_RESPONSE_SLOTS:
      value = responses_.slots;
      break;
    case ACCELERATOR_RINGS_RESPONSE_HEAD:
      value = responses_.head;
      break;
    case ACCELERATOR_RINGS_RESPONSE_TAIL:
      value = responses_.tail;
      break;
    case ACCELERATOR_RINGS_ABORT:
      value = abort_;
      break;
    case ACCELERATOR_RINGS_FORWARDER:
      value = straps_.forwarder_offset;
      break;
    case ACCELERATOR_RINGS_BOOT_STATUS:
      value = boot_events_;
      break;
    case ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE:
      value = boot_interrupt_enable_;
      break;
    default:
      const auto boot = ReadBootRegister(offset);
      if (!boot) return false;
      value = *boot;
  }
  StoreLittleEndian(value, out);
  return true;
}

bool AcceleratorFrontendLogic::WriteHostRegister(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  switch (offset) {
    case ACCELERATOR_RINGS_CONTROL:
      WriteControl(value);
      break;
    case ACCELERATOR_RINGS_REQUEST_BASE_LOW:
      SetLow(requests_.base, value);
      break;
    case ACCELERATOR_RINGS_REQUEST_BASE_HIGH:
      SetHigh(requests_.base, value);
      break;
    case ACCELERATOR_RINGS_REQUEST_SLOTS:
      requests_.slots = value;
      break;
    case ACCELERATOR_RINGS_REQUEST_TAIL:
      requests_.tail = value;
      events_ |= ACCELERATOR_FRONTEND_STATUS_DOORBELL;
      break;
    case ACCELERATOR_RINGS_RESPONSE_BASE_LOW:
      SetLow(responses_.base, value);
      break;
    case ACCELERATOR_RINGS_RESPONSE_BASE_HIGH:
      SetHigh(responses_.base, value);
      break;
    case ACCELERATOR_RINGS_RESPONSE_SLOTS:
      responses_.slots = value;
      break;
    case ACCELERATOR_RINGS_ABORT:
      abort_ = value;
      break;
    case ACCELERATOR_RINGS_RESET:
      if ((value & ACCELERATOR_RINGS_RESET_CARD) != 0) {
        // As at power-on, but for what the board strapped.
        *this = AcceleratorFrontendLogic(straps_);
        reset_asked_ = true;
      }
      break;
    case ACCELERATOR_RINGS_RESPONSE_HEAD:
      responses_.head = value;
      events_ |= ACCELERATOR_FRONTEND_STATUS_RESPONSES_READ;
      // The acknowledgement: the vector falls, and may rise again only
      // once the host has seen it fall.
      asking_ = false;
      quieted_ = true;
      break;
    case ACCELERATOR_RINGS_BOOT_STATUS:
      boot_events_ &= ~value;
      // An acknowledgement too: what the host has not acknowledged, of the
      // boot or of the ring, makes the vector rise again.
      quieted_ = true;
      break;
    case ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE:
      boot_interrupt_enable_ = value & kCanInterruptTheHost;
      break;
    case ACCELERATOR_RINGS_LOADER_ADDRESS_LOW:
      SetLow(loader_address_, value);
      break;
    case ACCELERATOR_RINGS_LOADER_ADDRESS_HIGH:
      SetHigh(loader_address_, value);
      break;
    case ACCELERATOR_RINGS_LOADER_LENGTH:
      OfferLoader(value);
      break;
    case ACCELERATOR_RINGS_IMAGE_ADDRESS_LOW:
      SetLow(image_address_, value);
      break;
    case ACCELERATOR_RINGS_IMAGE_ADDRESS_HIGH:
      SetHigh(image_address_, value);
      break;
    case ACCELERATOR_RINGS_IMAGE_ANSWER:
      AnswerLoader(value);
      break;
    case ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_LOW:
      SetLow(boot_log_address_, value);
      break;
    case ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_HIGH:
      SetHigh(boot_log_address_, value);
      break;
    case ACCELERATOR_RINGS_BOOT_LOG_SIZE:
      boot_log_size_ = value;
      break;
    default:
      return false;
  }
  return true;
}

void AcceleratorFrontendLogic::WriteControl(std::uint32_t value) {
  const bool enable = (value & ACCELERATOR_RINGS_CONTROL_ENABLE) != 0;
  if (enable == enabled_) return;
  enabled_ = enable;
  asking_ = false;
  if (enable) {
    requests_.head = requests_.tail = 0;
    responses_.head = responses_.tail = 0;
    abort_ = 0;
    events_ |= ACCELERATOR_FRONTEND_STATUS_ENABLED;
  } else {
    ready_ = false;
    events_ |= ACCELERATOR_FRONTEND_STATUS_DISABLED;
  }
}

void AcceleratorFrontendLogic::OfferLoader(std::uint32_t length) {
  // Only a ROM takes a loader. An offer at any other time is dropped, so
  // that a ROM never finds one that was meant for the boot before.
  if (boot_stage_ != ACCELERATOR_RINGS_BOOT_STAGE_ROM) return;
  loader_length_ = length;
  loader_result_ = ACCELERATOR_RINGS_LOADER_RESULT_NONE;
  events_ |= ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED;
}

void AcceleratorFrontendLogic::AnswerLoader(std::uint32_t answer) {
  // An answer to nothing is late news of the boot before a reset.
  if (image_ask_ == ACCELERATOR_RINGS_IMAGE_ASK_NOTHING) return;
  // And `NONE` is no answer: it is what the register reads as until there
  // is one, and a loader that polls for another value would wait for ever.
  if (answer == ACCELERATOR_RINGS_IMAGE_ANSWER_NONE) return;
  image_ask_ = ACCELERATOR_RINGS_IMAGE_ASK_NOTHING;
  image_answer_ = answer;
  events_ |= ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED;
}

bool AcceleratorFrontendLogic::ReadCpuRegister(
    std::uint64_t offset, std::span<std::uint8_t> out) const {
  if (out.size() != kRegisterBytes) return false;
  std::uint32_t value = 0;
  switch (offset) {
    case ACCELERATOR_FRONTEND_CONTROL:
      value = ready_ ? ACCELERATOR_FRONTEND_CONTROL_READY : 0U;
      break;
    case ACCELERATOR_FRONTEND_STATUS:
      value = events_;
      break;
    case ACCELERATOR_FRONTEND_INTERRUPT_ENABLE:
      value = interrupt_enable_;
      break;
    case ACCELERATOR_FRONTEND_REQUEST_BASE_LOW:
      value = Low(requests_.base);
      break;
    case ACCELERATOR_FRONTEND_REQUEST_BASE_HIGH:
      value = High(requests_.base);
      break;
    case ACCELERATOR_FRONTEND_REQUEST_SLOTS:
      value = requests_.slots;
      break;
    case ACCELERATOR_FRONTEND_REQUEST_HEAD:
      value = requests_.head;
      break;
    case ACCELERATOR_FRONTEND_REQUEST_TAIL:
      value = requests_.tail;
      break;
    case ACCELERATOR_FRONTEND_RESPONSE_BASE_LOW:
      value = Low(responses_.base);
      break;
    case ACCELERATOR_FRONTEND_RESPONSE_BASE_HIGH:
      value = High(responses_.base);
      break;
    case ACCELERATOR_FRONTEND_RESPONSE_SLOTS:
      value = responses_.slots;
      break;
    case ACCELERATOR_FRONTEND_RESPONSE_HEAD:
      value = responses_.head;
      break;
    case ACCELERATOR_FRONTEND_RESPONSE_TAIL:
      value = responses_.tail;
      break;
    case ACCELERATOR_FRONTEND_SERIAL_NUMBER:
      value = straps_.serial_number;
      break;
    case ACCELERATOR_FRONTEND_MEMORY_SIZE:
      value = straps_.memory_size;
      break;
    case ACCELERATOR_FRONTEND_ABORT:
      value = abort_;
      break;
    default:
      const auto boot = ReadBootRegister(offset);
      if (!boot) return false;
      value = *boot;
  }
  StoreLittleEndian(value, out);
  return true;
}

bool AcceleratorFrontendLogic::WriteCpuRegister(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  switch (offset) {
    case ACCELERATOR_FRONTEND_CONTROL:
      // Until a reset is acknowledged the firmware may be saying it of the
      // card as it was before.
      ready_ =
          (value & ACCELERATOR_FRONTEND_CONTROL_READY) != 0 && HeldForTheHost();
      break;
    case ACCELERATOR_FRONTEND_STATUS:
      events_ &= ~value;
      break;
    case ACCELERATOR_FRONTEND_INTERRUPT_ENABLE:
      interrupt_enable_ = value & kCanInterrupt;
      break;
    // The rings are the host's only while it has the card enabled, and
    // the firmware's word about them counts only once it has let go of
    // the rings it had before. A write that comes too soon is taken and
    // dropped: it is late news of a reset, not the firmware's mistake.
    case ACCELERATOR_FRONTEND_REQUEST_HEAD:
      if (HeldForTheHost()) requests_.head = value;
      break;
    case ACCELERATOR_FRONTEND_RESPONSE_TAIL:
      if (!HeldForTheHost()) break;
      if (responses_.tail == responses_.head && value != responses_.tail) {
        asking_ = true;
      }
      responses_.tail = value;
      break;
    case ACCELERATOR_FRONTEND_BOOT_STAGE:
      // The same firmware may run on a card that boots itself, whose host
      // was never told of stages. It writes no other boot register: those
      // are a ROM's and a loader's, which only this kind of card has.
      if (!straps_.boots_from_host) break;
      boot_stage_ = value;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_STAGE;
      break;
    case ACCELERATOR_FRONTEND_LOADER_RESULT:
      loader_result_ = value;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_LOADER_RESULT;
      break;
    case ACCELERATOR_FRONTEND_IMAGE_NUMBER:
      image_number_ = value;
      break;
    case ACCELERATOR_FRONTEND_IMAGE_OFFSET:
      image_offset_ = value;
      break;
    case ACCELERATOR_FRONTEND_IMAGE_LENGTH:
      image_length_ = value;
      break;
    case ACCELERATOR_FRONTEND_IMAGE_RESULT:
      image_result_ = value;
      break;
    case ACCELERATOR_FRONTEND_IMAGE_ASK:
      image_ask_ = value;
      image_answer_ = ACCELERATOR_RINGS_IMAGE_ANSWER_NONE;
      events_ &= ~ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_IMAGE_ASK;
      break;
    case ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH:
      boot_log_length_ = value;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_LOG;
      break;
    default:
      return false;
  }
  return true;
}

bool AcceleratorFrontendLogic::HeldForTheHost() const {
  return enabled_ && (events_ & ACCELERATOR_FRONTEND_STATUS_DISABLED) == 0;
}

bool AcceleratorFrontendLogic::Interrupting(std::size_t vector) const {
  const bool booting = (boot_events_ & boot_interrupt_enable_) != 0;
  return vector == 0 && (asking_ || booting) && !quieted_;
}

}  // namespace socpuppet
