#include "socpuppet/core/accelerator_frontend_logic.h"

#include <algorithm>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/accelerator_frontend.h"
#include "socpuppet/regs/accelerator_rings.h"

namespace socpuppet {

namespace {

// Each register is 32 bits wide. Where each one is, and what its bits
// mean, are the register maps' names for them, which the firmware, the
// host's runtime and the docs go by as well.
constexpr std::size_t kRegisterBytes = 4;

// How many bytes of either block each channel has. The control channel has
// the first of them, and each register is at the same offset in every one.
constexpr std::uint64_t kChannelBytes = ACCELERATOR_RINGS_CHANNEL_STRIDE;
static_assert(ACCELERATOR_RINGS_CHANNEL == kChannelBytes);
static_assert(ACCELERATOR_FRONTEND_CHANNEL == kChannelBytes);
static_assert(ACCELERATOR_FRONTEND_CHANNEL_STRIDE == kChannelBytes);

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

// The bits of a data channel's status register that may interrupt the CPU,
// which are all of them.
constexpr std::uint32_t kChannelCanInterrupt =
    ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_ENABLED |
    ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DISABLED |
    ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DOORBELL |
    ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_RESPONSES_READ;

// The bits of the card's own that may, which are all of them too.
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

std::optional<std::uint32_t>
AcceleratorFrontendLogic::Channel::ReadHostRegister(
    std::uint64_t offset) const {
  switch (offset) {
    case ACCELERATOR_RINGS_CONTROL:
      return enabled ? ACCELERATOR_RINGS_CONTROL_ENABLE : 0U;
    // A data channel's. The card has a status of its own.
    case ACCELERATOR_RINGS_CHANNEL_STATUS:
      return (ready ? ACCELERATOR_RINGS_CHANNEL_STATUS_READY : 0U) |
             (IsReleasing() ? ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING : 0U);
    case ACCELERATOR_RINGS_REQUEST_BASE_LOW:
      return Low(requests.base);
    case ACCELERATOR_RINGS_REQUEST_BASE_HIGH:
      return High(requests.base);
    case ACCELERATOR_RINGS_REQUEST_SLOTS:
      return requests.slots;
    case ACCELERATOR_RINGS_REQUEST_HEAD:
      return requests.head;
    case ACCELERATOR_RINGS_REQUEST_TAIL:
      return requests.tail;
    case ACCELERATOR_RINGS_RESPONSE_BASE_LOW:
      return Low(responses.base);
    case ACCELERATOR_RINGS_RESPONSE_BASE_HIGH:
      return High(responses.base);
    case ACCELERATOR_RINGS_RESPONSE_SLOTS:
      return responses.slots;
    case ACCELERATOR_RINGS_RESPONSE_HEAD:
      return responses.head;
    case ACCELERATOR_RINGS_RESPONSE_TAIL:
      return responses.tail;
    case ACCELERATOR_RINGS_ABORT:
      return abort;
    default:
      return std::nullopt;
  }
}

bool AcceleratorFrontendLogic::Channel::WriteHostRegister(std::uint64_t offset,
                                                          std::uint32_t value) {
  switch (offset) {
    case ACCELERATOR_RINGS_REQUEST_BASE_LOW:
      SetLow(requests.base, value);
      break;
    case ACCELERATOR_RINGS_REQUEST_BASE_HIGH:
      SetHigh(requests.base, value);
      break;
    case ACCELERATOR_RINGS_REQUEST_SLOTS:
      requests.slots = value;
      break;
    case ACCELERATOR_RINGS_REQUEST_TAIL:
      requests.tail = value;
      events |= ACCELERATOR_FRONTEND_STATUS_DOORBELL;
      break;
    case ACCELERATOR_RINGS_RESPONSE_BASE_LOW:
      SetLow(responses.base, value);
      break;
    case ACCELERATOR_RINGS_RESPONSE_BASE_HIGH:
      SetHigh(responses.base, value);
      break;
    case ACCELERATOR_RINGS_RESPONSE_SLOTS:
      responses.slots = value;
      break;
    case ACCELERATOR_RINGS_RESPONSE_HEAD:
      responses.head = value;
      events |= ACCELERATOR_FRONTEND_STATUS_RESPONSES_READ;
      // The acknowledgement: the vector falls, and may rise again only
      // once the host has seen it fall.
      asking = false;
      quieted = true;
      break;
    case ACCELERATOR_RINGS_ABORT:
      abort = value;
      break;
    default:
      return false;
  }
  return true;
}

std::optional<std::uint32_t> AcceleratorFrontendLogic::Channel::ReadCpuRegister(
    std::uint64_t offset) const {
  switch (offset) {
    case ACCELERATOR_FRONTEND_CONTROL:
      return ready ? ACCELERATOR_FRONTEND_CONTROL_READY : 0U;
    case ACCELERATOR_FRONTEND_STATUS:
      return events;
    case ACCELERATOR_FRONTEND_INTERRUPT_ENABLE:
      return interrupt_enable;
    case ACCELERATOR_FRONTEND_REQUEST_BASE_LOW:
      return Low(requests.base);
    case ACCELERATOR_FRONTEND_REQUEST_BASE_HIGH:
      return High(requests.base);
    case ACCELERATOR_FRONTEND_REQUEST_SLOTS:
      return requests.slots;
    case ACCELERATOR_FRONTEND_REQUEST_HEAD:
      return requests.head;
    case ACCELERATOR_FRONTEND_REQUEST_TAIL:
      return requests.tail;
    case ACCELERATOR_FRONTEND_RESPONSE_BASE_LOW:
      return Low(responses.base);
    case ACCELERATOR_FRONTEND_RESPONSE_BASE_HIGH:
      return High(responses.base);
    case ACCELERATOR_FRONTEND_RESPONSE_SLOTS:
      return responses.slots;
    case ACCELERATOR_FRONTEND_RESPONSE_HEAD:
      return responses.head;
    case ACCELERATOR_FRONTEND_RESPONSE_TAIL:
      return responses.tail;
    case ACCELERATOR_FRONTEND_ABORT:
      return abort;
    default:
      return std::nullopt;
  }
}

bool AcceleratorFrontendLogic::Channel::WriteCpuRegister(std::uint64_t offset,
                                                         std::uint32_t value) {
  switch (offset) {
    case ACCELERATOR_FRONTEND_CONTROL:
      // Until a reset is acknowledged the firmware may be saying it of the
      // card as it was before.
      ready =
          (value & ACCELERATOR_FRONTEND_CONTROL_READY) != 0 && HeldForTheHost();
      break;
    case ACCELERATOR_FRONTEND_STATUS:
      events &= ~value;
      break;
    case ACCELERATOR_FRONTEND_INTERRUPT_ENABLE:
      interrupt_enable = value & kChannelCanInterrupt;
      break;
    // The rings are the host's only while it has the card enabled, and
    // the firmware's word about them counts only once it has let go of
    // the rings it had before. A write that comes too soon is taken and
    // dropped: it is late news of a reset, not the firmware's mistake.
    case ACCELERATOR_FRONTEND_REQUEST_HEAD:
      if (HeldForTheHost()) requests.head = value;
      break;
    case ACCELERATOR_FRONTEND_RESPONSE_TAIL:
      if (!HeldForTheHost()) break;
      if (responses.tail == responses.head && value != responses.tail) {
        asking = true;
      }
      responses.tail = value;
      break;
    default:
      return false;
  }
  return true;
}

void AcceleratorFrontendLogic::Channel::Enable() {
  enabled = true;
  requests.head = requests.tail = 0;
  responses.head = responses.tail = 0;
  abort = 0;
  events |= ACCELERATOR_FRONTEND_STATUS_ENABLED;
}

void AcceleratorFrontendLogic::Channel::Disable() {
  enabled = false;
  ready = false;
  asking = false;
  events |= ACCELERATOR_FRONTEND_STATUS_DISABLED;
}

bool AcceleratorFrontendLogic::Channel::HeldForTheHost() const {
  return enabled && !IsReleasing();
}

bool AcceleratorFrontendLogic::Channel::IsReleasing() const {
  return (events & ACCELERATOR_FRONTEND_STATUS_DISABLED) != 0;
}

AcceleratorFrontendLogic::AcceleratorFrontendLogic(Straps straps)
    : straps_(straps), data_channels_(straps.channels) {
  if (straps.boots_from_host) {
    boot_stage_ = ACCELERATOR_RINGS_BOOT_STAGE_STARTING;
  }
}

std::optional<std::size_t> AcceleratorFrontendLogic::DataChannelAt(
    std::uint64_t offset) const {
  const std::uint64_t number = offset / kChannelBytes;
  if (number == 0 || number > data_channels_.size()) return std::nullopt;
  return number - 1;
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
  const auto channel = DataChannelAt(offset);
  const auto value =
      channel
          ? data_channels_[*channel].ReadHostRegister(offset % kChannelBytes)
          : ReadCardsHostRegister(offset);
  if (!value) return false;
  StoreLittleEndian(*value, out);
  return true;
}

std::optional<std::uint32_t> AcceleratorFrontendLogic::ReadCardsHostRegister(
    std::uint64_t offset) const {
  switch (offset) {
    case ACCELERATOR_RINGS_STATUS:
      return (control_.ready ? ACCELERATOR_RINGS_STATUS_READY : 0U) |
             straps_.channels << ACCELERATOR_RINGS_STATUS_CHANNELS_SHIFT;
    case ACCELERATOR_RINGS_FORWARDER:
      return straps_.forwarder_offset;
    case ACCELERATOR_RINGS_BOOT_STATUS:
      return boot_events_;
    case ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE:
      return boot_interrupt_enable_;
    default:
      const auto boot = ReadBootRegister(offset);
      return boot ? boot : control_.ReadHostRegister(offset);
  }
}

bool AcceleratorFrontendLogic::WriteHostRegister(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  if (const auto channel = DataChannelAt(offset)) {
    return WriteHostRegisterOf(data_channels_[*channel], offset % kChannelBytes,
                               value);
  }
  switch (offset) {
    case ACCELERATOR_RINGS_CONTROL:
      WriteControl(value);
      break;
    case ACCELERATOR_RINGS_RESET:
      if ((value & ACCELERATOR_RINGS_RESET_CARD) != 0) {
        // As at power-on, but for what the board strapped.
        *this = AcceleratorFrontendLogic(straps_);
        reset_asked_ = true;
      }
      break;
    case ACCELERATOR_RINGS_BOOT_STATUS:
      boot_events_ &= ~value;
      // An acknowledgement too: what the host has not acknowledged, of the
      // boot or of the ring, makes the vector rise again.
      control_.quieted = true;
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
      return control_.WriteHostRegister(offset, value);
  }
  return true;
}

bool AcceleratorFrontendLogic::WriteHostRegisterOf(Channel& data_channel,
                                                   std::uint64_t offset,
                                                   std::uint32_t value) {
  if (offset == ACCELERATOR_RINGS_CHANNEL_CONTROL) {
    WriteControlOf(data_channel, value);
    return true;
  }
  return data_channel.WriteHostRegister(offset, value);
}

void AcceleratorFrontendLogic::WriteControl(std::uint32_t value) {
  const bool enable = (value & ACCELERATOR_RINGS_CONTROL_ENABLE) != 0;
  if (enable == control_.enabled) return;
  if (enable) {
    control_.Enable();
  } else {
    for (Channel& channel : data_channels_) WriteControlOf(channel, 0);
    control_.Disable();
  }
}

void AcceleratorFrontendLogic::WriteControlOf(Channel& data_channel,
                                              std::uint32_t value) {
  const bool enable = (value & ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE) != 0;
  if (enable == data_channel.enabled) return;
  if (enable && (!control_.ready || data_channel.IsReleasing())) return;
  if (enable) {
    data_channel.Enable();
  } else {
    // Whatever else the CPU has not seen yet was said of rings whose memory
    // the host is about to take back.
    data_channel.events = 0;
    data_channel.Disable();
  }
}

void AcceleratorFrontendLogic::OfferLoader(std::uint32_t length) {
  // Only a ROM takes a loader. An offer at any other time is dropped, so
  // that a ROM never finds one that was meant for the boot before.
  if (boot_stage_ != ACCELERATOR_RINGS_BOOT_STAGE_ROM) return;
  loader_length_ = length;
  loader_result_ = ACCELERATOR_RINGS_LOADER_RESULT_NONE;
  control_.events |= ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED;
}

void AcceleratorFrontendLogic::AnswerLoader(std::uint32_t answer) {
  // An answer to nothing is late news of the boot before a reset.
  if (image_ask_ == ACCELERATOR_RINGS_IMAGE_ASK_NOTHING) return;
  // And `NONE` is no answer: it is what the register reads as until there
  // is one, and a loader that polls for another value would wait for ever.
  if (answer == ACCELERATOR_RINGS_IMAGE_ANSWER_NONE) return;
  image_ask_ = ACCELERATOR_RINGS_IMAGE_ASK_NOTHING;
  image_answer_ = answer;
  control_.events |= ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED;
}

bool AcceleratorFrontendLogic::ReadCpuRegister(
    std::uint64_t offset, std::span<std::uint8_t> out) const {
  if (out.size() != kRegisterBytes) return false;
  const auto channel = DataChannelAt(offset);
  const auto value =
      channel ? data_channels_[*channel].ReadCpuRegister(offset % kChannelBytes)
              : ReadCardsCpuRegister(offset);
  if (!value) return false;
  StoreLittleEndian(*value, out);
  return true;
}

std::optional<std::uint32_t> AcceleratorFrontendLogic::ReadCardsCpuRegister(
    std::uint64_t offset) const {
  switch (offset) {
    case ACCELERATOR_FRONTEND_SERIAL_NUMBER:
      return straps_.serial_number;
    case ACCELERATOR_FRONTEND_MEMORY_SIZE:
      return straps_.memory_size;
    case ACCELERATOR_FRONTEND_CHANNELS:
      return straps_.channels;
    case ACCELERATOR_FRONTEND_INTERRUPTING:
      return ChannelsInterruptingTheCpu();
    default:
      const auto boot = ReadBootRegister(offset);
      return boot ? boot : control_.ReadCpuRegister(offset);
  }
}

bool AcceleratorFrontendLogic::WriteCpuRegister(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  if (const auto channel = DataChannelAt(offset)) {
    return data_channels_[*channel].WriteCpuRegister(offset % kChannelBytes,
                                                     value);
  }
  switch (offset) {
    case ACCELERATOR_FRONTEND_STATUS:
      if ((value & control_.events & ACCELERATOR_FRONTEND_STATUS_DISABLED) !=
          0) {
        // Firmware that has let go of the card has let go of its channels.
        for (Channel& channel : data_channels_) {
          channel.events &= ~ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED;
        }
      }
      return control_.WriteCpuRegister(offset, value);
    case ACCELERATOR_FRONTEND_INTERRUPT_ENABLE:
      control_.interrupt_enable = value & kCanInterrupt;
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
      control_.events &= ~ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_IMAGE_ASK;
      break;
    case ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH:
      boot_log_length_ = value;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_LOG;
      break;
    default:
      return control_.WriteCpuRegister(offset, value);
  }
  return true;
}

std::uint32_t AcceleratorFrontendLogic::ChannelsInterruptingTheCpu() const {
  std::uint32_t channels = control_.CpuInterrupting() ? 1U : 0U;
  for (std::size_t i = 0; i < data_channels_.size(); ++i) {
    if (data_channels_[i].CpuInterrupting()) channels |= 1U << (i + 1);
  }
  return channels;
}

bool AcceleratorFrontendLogic::Interrupting(std::size_t vector) const {
  if (vector > 0) {
    const Channel& channel = data_channels_[vector - 1];
    return channel.asking && !channel.quieted;
  }
  const bool booting = (boot_events_ & boot_interrupt_enable_) != 0;
  return (control_.asking || booting) && !control_.quieted;
}

bool AcceleratorFrontendLogic::Quieted() const {
  return control_.quieted ||
         std::ranges::any_of(data_channels_, &Channel::quieted);
}

void AcceleratorFrontendLogic::Rearm() {
  control_.quieted = false;
  for (Channel& channel : data_channels_) channel.quieted = false;
}

}  // namespace socpuppet
