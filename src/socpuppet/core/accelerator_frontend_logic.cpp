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
static_assert(ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL ==
              ACCELERATOR_RINGS_REQUEST_TAIL);
static_assert(ACCELERATOR_RINGS_CHANNEL_RESPONSE_HEAD ==
              ACCELERATOR_RINGS_RESPONSE_HEAD);
static_assert(ACCELERATOR_RINGS_CHANNEL_ABORT == ACCELERATOR_RINGS_ABORT);
static_assert(ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD ==
              ACCELERATOR_FRONTEND_REQUEST_HEAD);
static_assert(ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL ==
              ACCELERATOR_FRONTEND_RESPONSE_TAIL);
static_assert(ACCELERATOR_FRONTEND_CHANNEL_ABORT == ACCELERATOR_FRONTEND_ABORT);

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

// What a register reads as, with `bit` set in it too if `condition` holds.
std::optional<std::uint32_t> WithBitIf(bool condition, std::uint32_t bit,
                                       std::optional<std::uint32_t> value) {
  if (value && condition) *value |= bit;
  return value;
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
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_IMAGE_ANSWERED |
    ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_WARNING_ASKED;

// The bits of the boot status register that may interrupt the host, which
// are all of them.
constexpr std::uint32_t kCanInterruptTheHost =
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE |
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOADER_RESULT |
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_IMAGE_ASK |
    ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOG;

// The counts are at the same offsets in both blocks.
static_assert(ACCELERATOR_FRONTEND_ERRORS == ACCELERATOR_RINGS_ERRORS);
static_assert(ACCELERATOR_FRONTEND_ERRORS_STRIDE ==
              ACCELERATOR_RINGS_ERRORS_STRIDE);

// The bits of the event ring's status register that may interrupt the CPU,
// which are all of them, and are where a channel's are.
constexpr std::uint32_t kEventCanInterrupt =
    ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_ENABLED |
    ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_DISABLED |
    ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_EVENTS_READ;
static_assert(ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED ==
              ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED);
static_assert(ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED ==
              ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED);
static_assert(ACCELERATOR_FRONTEND_EVENT_STATUS_EVENTS_READ ==
              ACCELERATOR_FRONTEND_CHANNEL_STATUS_RESPONSES_READ);

// The counts of a source's errors are in the order the severities are
// numbered in, a word each.
constexpr std::uint64_t CountWithin(std::uint32_t severity) {
  return (severity - 1) * kRegisterBytes;
}
static_assert(CountWithin(ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED) ==
              ACCELERATOR_RINGS_ERRORS_CORRECTED);
static_assert(CountWithin(ACCELERATOR_FRONTEND_REPORT_SEVERITY_CONTAINED) ==
              ACCELERATOR_RINGS_ERRORS_CONTAINED);
static_assert(CountWithin(ACCELERATOR_FRONTEND_REPORT_SEVERITY_FATAL) ==
              ACCELERATOR_RINGS_ERRORS_FATAL);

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
      // Until the last disabling is acknowledged the firmware may be saying
      // it of the channel as it was before.
      ready =
          (value & ACCELERATOR_FRONTEND_CONTROL_READY) != 0 && HeldForTheHost();
      break;
    case ACCELERATOR_FRONTEND_STATUS:
      events &= ~value;
      break;
    case ACCELERATOR_FRONTEND_INTERRUPT_ENABLE:
      interrupt_enable = value & kChannelCanInterrupt;
      break;
    // The rings are the host's only while it has the channel enabled, and
    // the firmware's word about them counts only once it has let go of
    // the rings it had before. A write that comes too soon is taken and
    // dropped: it is late news of a disabling, not the firmware's mistake.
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
  has_dump_room = false;
  events |= ACCELERATOR_FRONTEND_STATUS_DISABLED;
}

bool AcceleratorFrontendLogic::Channel::HeldForTheHost() const {
  return enabled && !IsReleasing();
}

bool AcceleratorFrontendLogic::Channel::IsReleasing() const {
  return (events & ACCELERATOR_FRONTEND_STATUS_DISABLED) != 0;
}

AcceleratorFrontendLogic::AcceleratorFrontendLogic(Straps straps)
    : straps_(straps),
      channels_(1 + std::size_t{straps.channels} +
                (straps.reports_errors ? 1 : 0)) {
  if (straps.boots_from_host) {
    boot_stage_ = ACCELERATOR_RINGS_BOOT_STAGE_STARTING;
  }
  if (straps.has_telemetry) telemetry_.emplace();
}

std::optional<std::size_t> AcceleratorFrontendLogic::DataChannelAt(
    std::uint64_t offset) const {
  const std::uint64_t number = offset / kChannelBytes;
  if (number == 0 || number > straps_.channels) return std::nullopt;
  return number;
}

std::optional<std::uint64_t> AcceleratorFrontendLogic::HostsEventRegister(
    std::uint64_t offset) const {
  if (!straps_.reports_errors) return std::nullopt;
  switch (offset) {
    case ACCELERATOR_RINGS_EVENT_CONTROL:
      return ACCELERATOR_RINGS_CHANNEL_CONTROL;
    case ACCELERATOR_RINGS_EVENT_STATUS:
      return ACCELERATOR_RINGS_CHANNEL_STATUS;
    case ACCELERATOR_RINGS_EVENT_BASE_LOW:
      return ACCELERATOR_RINGS_CHANNEL_RESPONSE_BASE_LOW;
    case ACCELERATOR_RINGS_EVENT_BASE_HIGH:
      return ACCELERATOR_RINGS_CHANNEL_RESPONSE_BASE_HIGH;
    case ACCELERATOR_RINGS_EVENT_SLOTS:
      return ACCELERATOR_RINGS_CHANNEL_RESPONSE_SLOTS;
    case ACCELERATOR_RINGS_EVENT_HEAD:
      return ACCELERATOR_RINGS_CHANNEL_RESPONSE_HEAD;
    case ACCELERATOR_RINGS_EVENT_TAIL:
      return ACCELERATOR_RINGS_CHANNEL_RESPONSE_TAIL;
    default:
      return std::nullopt;
  }
}

std::optional<std::uint64_t> AcceleratorFrontendLogic::CpusEventRegister(
    std::uint64_t offset) const {
  if (!straps_.reports_errors) return std::nullopt;
  switch (offset) {
    case ACCELERATOR_FRONTEND_EVENT_CONTROL:
      return ACCELERATOR_FRONTEND_CHANNEL_CONTROL;
    case ACCELERATOR_FRONTEND_EVENT_STATUS:
      return ACCELERATOR_FRONTEND_CHANNEL_STATUS;
    case ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE:
      return ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE;
    case ACCELERATOR_FRONTEND_EVENT_BASE_LOW:
      return ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_LOW;
    case ACCELERATOR_FRONTEND_EVENT_BASE_HIGH:
      return ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_HIGH;
    case ACCELERATOR_FRONTEND_EVENT_SLOTS:
      return ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_SLOTS;
    case ACCELERATOR_FRONTEND_EVENT_HEAD:
      return ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_HEAD;
    case ACCELERATOR_FRONTEND_EVENT_TAIL:
      return ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL;
    default:
      return std::nullopt;
  }
}

std::uint32_t AcceleratorFrontendLogic::TelemetryOffset() const {
  return telemetry_ ? ACCELERATOR_RINGS_SIZE : 0U;
}

std::optional<std::uint32_t> AcceleratorFrontendLogic::ReadTelemetry(
    std::uint64_t offset) const {
  return telemetry_ ? telemetry_->Read(offset) : std::nullopt;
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

std::optional<std::uint32_t> AcceleratorFrontendLogic::ReadErrorRegister(
    std::uint64_t offset) const {
  if (!straps_.reports_errors) return std::nullopt;
  if (offset == ACCELERATOR_RINGS_ERROR_SEQUENCE) return error_sequence_;
  if (offset == ACCELERATOR_RINGS_FATAL) return fatal_;
  if (offset == ACCELERATOR_RINGS_EVENTS_LOST) return events_lost_;
  if (offset < ACCELERATOR_RINGS_ERRORS) return std::nullopt;
  const std::uint64_t source =
      (offset - ACCELERATOR_RINGS_ERRORS) / ACCELERATOR_RINGS_ERRORS_STRIDE;
  const std::uint64_t within =
      (offset - ACCELERATOR_RINGS_ERRORS) % ACCELERATOR_RINGS_ERRORS_STRIDE;
  const std::uint64_t severity = within / kRegisterBytes;
  if (source >= errors_.size() || severity >= Counts{}.size() ||
      within % kRegisterBytes != 0) {
    return std::nullopt;
  }
  return errors_[source][severity];
}

bool AcceleratorFrontendLogic::ReadHostRegister(
    std::uint64_t offset, std::span<std::uint8_t> out) const {
  if (out.size() != kRegisterBytes) return false;
  const auto channel = DataChannelAt(offset);
  const auto value =
      channel ? channels_[*channel].ReadHostRegister(offset % kChannelBytes)
              : ReadCardsHostRegister(offset);
  if (!value) return false;
  StoreLittleEndian(*value, out);
  return true;
}

std::optional<std::uint32_t> AcceleratorFrontendLogic::ReadCardsHostRegister(
    std::uint64_t offset) const {
  if (offset >= ACCELERATOR_RINGS_SIZE) {
    return ReadTelemetry(offset - ACCELERATOR_RINGS_SIZE);
  }
  switch (offset) {
    case ACCELERATOR_RINGS_STATUS:
      return (Control().ready ? ACCELERATOR_RINGS_STATUS_READY : 0U) |
             straps_.channels << ACCELERATOR_RINGS_STATUS_CHANNELS_SHIFT |
             (straps_.reports_errors ? ACCELERATOR_RINGS_STATUS_ERRORS : 0U);
    case ACCELERATOR_RINGS_FORWARDER:
      return straps_.forwarder_offset;
    case ACCELERATOR_RINGS_TELEMETRY:
      return TelemetryOffset();
    case ACCELERATOR_RINGS_BOOT_STATUS:
      return boot_events_;
    case ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE:
      return boot_interrupt_enable_;
    default:
      if (const auto boot = ReadBootRegister(offset)) return boot;
      if (const auto error = ReadErrorRegister(offset)) return error;
      // The CPU may write where an error was before it reports that one,
      // and the host is told only of one the card died of.
      if (straps_.reports_errors && offset == ACCELERATOR_RINGS_FATAL_WHERE) {
        return HasDied() ? error_where_ : 0U;
      }
      // 💡 A board lists the card's vectors in this order too
      // (`interrupt_lines`, python/socpuppet/boards/accelerator_card.py).
      if (straps_.reports_errors && offset == ACCELERATOR_RINGS_EVENT_VECTOR) {
        return static_cast<std::uint32_t>(EventRingNumber()) +
               (straps_.forwarder_offset != 0 ? 1U : 0U);
      }
      if (const auto within = HostsEventRegister(offset)) {
        return WithBitIf(EventRing().has_dump_room &&
                             offset == ACCELERATOR_RINGS_EVENT_CONTROL,
                         ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM,
                         EventRing().ReadHostRegister(*within));
      }
      return Control().ReadHostRegister(offset);
  }
}

bool AcceleratorFrontendLogic::WriteHostRegister(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  const auto number = DataChannelAt(offset);
  if (!number) return WriteCardsHostRegister(offset, value);
  Channel& channel = channels_[*number];
  const std::uint64_t within = offset % kChannelBytes;
  if (within == ACCELERATOR_RINGS_CHANNEL_CONTROL) {
    SetChannelEnabled(channel,
                      (value & ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE) != 0);
    return true;
  }
  return channel.WriteHostRegister(within, value);
}

bool AcceleratorFrontendLogic::WriteCardsHostRegister(std::uint64_t offset,
                                                      std::uint32_t value) {
  if (offset >= ACCELERATOR_RINGS_SIZE) {
    if (!telemetry_ ||
        !telemetry_->WriteFromTheHost(offset - ACCELERATOR_RINGS_SIZE, value)) {
      return false;
    }
    Control().events |= ACCELERATOR_FRONTEND_STATUS_WARNING_ASKED;
    return true;
  }
  switch (offset) {
    case ACCELERATOR_RINGS_CONTROL:
      SetCardEnabled((value & ACCELERATOR_RINGS_CONTROL_ENABLE) != 0);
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
      Control().quieted = true;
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
      if (const auto within = HostsEventRegister(offset)) {
        if (offset == ACCELERATOR_RINGS_EVENT_CONTROL) {
          SetChannelEnabled(
              EventRing(),
              (value & ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE) != 0);
          if ((value & ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM) != 0 &&
              EventRing().enabled) {
            EventRing().has_dump_room = true;
          }
          return true;
        }
        if (offset == ACCELERATOR_RINGS_EVENT_HEAD) died_unseen_ = false;
        return EventRing().WriteHostRegister(*within, value);
      }
      return Control().WriteHostRegister(offset, value);
  }
  return true;
}

void AcceleratorFrontendLogic::SetCardEnabled(bool enable) {
  if (enable == Control().enabled || (enable && HasDied())) return;
  if (enable) {
    Control().Enable();
  } else {
    for (Channel& channel : OtherChannels()) {
      SetChannelEnabled(channel, false);
    }
    Control().Disable();
  }
}

void AcceleratorFrontendLogic::SetChannelEnabled(Channel& channel,
                                                 bool enable) {
  if (enable == channel.enabled) return;
  if (enable && (!Control().ready || channel.IsReleasing())) return;
  if (enable) {
    channel.Enable();
  } else {
    // Whatever else the CPU has not seen yet was said of rings whose memory
    // the host is about to take back. The control channel keeps what it had:
    // its events are the card's too, and some are of its boot.
    channel.events = 0;
    channel.Disable();
  }
}

void AcceleratorFrontendLogic::OfferLoader(std::uint32_t length) {
  // Only a ROM takes a loader. An offer at any other time is dropped, so
  // that a ROM never finds one that was meant for the boot before.
  if (boot_stage_ != ACCELERATOR_RINGS_BOOT_STAGE_ROM) return;
  loader_length_ = length;
  loader_result_ = ACCELERATOR_RINGS_LOADER_RESULT_NONE;
  Control().events |= ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED;
}

void AcceleratorFrontendLogic::AnswerLoader(std::uint32_t answer) {
  // An answer to nothing is late news of the boot before a reset.
  if (image_ask_ == ACCELERATOR_RINGS_IMAGE_ASK_NOTHING) return;
  // And `NONE` is no answer: it is what the register reads as until there
  // is one, and a loader that polls for another value would wait for ever.
  if (answer == ACCELERATOR_RINGS_IMAGE_ANSWER_NONE) return;
  image_ask_ = ACCELERATOR_RINGS_IMAGE_ASK_NOTHING;
  image_answer_ = answer;
  Control().events |= ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED;
}

bool AcceleratorFrontendLogic::ReadCpuRegister(
    std::uint64_t offset, std::span<std::uint8_t> out) const {
  if (out.size() != kRegisterBytes) return false;
  const auto channel = DataChannelAt(offset);
  const auto value =
      channel ? channels_[*channel].ReadCpuRegister(offset % kChannelBytes)
              : ReadCardsCpuRegister(offset);
  if (!value) return false;
  StoreLittleEndian(*value, out);
  return true;
}

std::optional<std::uint32_t> AcceleratorFrontendLogic::ReadCardsCpuRegister(
    std::uint64_t offset) const {
  if (offset >= ACCELERATOR_FRONTEND_SIZE) {
    return ReadTelemetry(offset - ACCELERATOR_FRONTEND_SIZE);
  }
  switch (offset) {
    case ACCELERATOR_FRONTEND_CONTROL:
      return (Control().ready ? ACCELERATOR_FRONTEND_CONTROL_READY : 0U) |
             (straps_.reports_errors ? ACCELERATOR_FRONTEND_CONTROL_ERRORS
                                     : 0U) |
             (telemetry_ ? ACCELERATOR_FRONTEND_CONTROL_TELEMETRY : 0U) |
             (straps_.engines << ACCELERATOR_FRONTEND_CONTROL_ENGINES_SHIFT);
    case ACCELERATOR_FRONTEND_SERIAL_NUMBER:
      return straps_.serial_number;
    case ACCELERATOR_FRONTEND_MEMORY_SIZE:
      return straps_.memory_size;
    case ACCELERATOR_FRONTEND_CHANNELS:
      return straps_.channels;
    case ACCELERATOR_FRONTEND_INTERRUPTING:
      return ChannelsInterruptingTheCpu();
    default:
      if (const auto boot = ReadBootRegister(offset)) return boot;
      if (const auto error = ReadErrorRegister(offset)) return error;
      if (straps_.reports_errors &&
          offset == ACCELERATOR_FRONTEND_ERROR_WHERE) {
        return error_where_;
      }
      if (straps_.reports_errors && offset == ACCELERATOR_FRONTEND_REPORT) {
        return 0U;
      }
      if (const auto within = CpusEventRegister(offset)) {
        return WithBitIf(EventRing().has_dump_room &&
                             offset == ACCELERATOR_FRONTEND_EVENT_STATUS,
                         ACCELERATOR_FRONTEND_EVENT_STATUS_DUMP_ROOM,
                         EventRing().ReadCpuRegister(*within));
      }
      return Control().ReadCpuRegister(offset);
  }
}

bool AcceleratorFrontendLogic::WriteCpuRegister(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  // What the CPU of a card that has died says is of no use to anybody, and
  // may be wrong. It is taken and dropped, if there is such a register: all
  // but the one record, or the loss of it, of what it said the card died of.
  if (HasDied()) {
    const bool is_the_last_record =
        last_record_due_ && (offset == ACCELERATOR_FRONTEND_EVENT_TAIL ||
                             offset == ACCELERATOR_FRONTEND_EVENTS_LOST);
    if (!is_the_last_record) {
      std::array<std::uint8_t, kRegisterBytes> unused{};
      return ReadCpuRegister(offset, unused);
    }
    last_record_due_ = false;
  }
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  const auto channel = DataChannelAt(offset);
  return channel ? channels_[*channel].WriteCpuRegister(offset % kChannelBytes,
                                                        value)
                 : WriteCardsCpuRegister(offset, value);
}

bool AcceleratorFrontendLogic::WriteCardsCpuRegister(std::uint64_t offset,
                                                     std::uint32_t value) {
  if (offset >= ACCELERATOR_FRONTEND_SIZE) {
    return telemetry_ && telemetry_->WriteFromTheCpu(
                             offset - ACCELERATOR_FRONTEND_SIZE, value);
  }
  switch (offset) {
    case ACCELERATOR_FRONTEND_STATUS:
      if ((value & Control().events & ACCELERATOR_FRONTEND_STATUS_DISABLED) !=
          0) {
        // Firmware that has let go of the card has let go of its channels.
        for (Channel& channel : OtherChannels()) {
          channel.events &= ~ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED;
        }
      }
      return Control().WriteCpuRegister(offset, value);
    case ACCELERATOR_FRONTEND_INTERRUPT_ENABLE:
      Control().interrupt_enable = value & kCanInterrupt;
      break;
    case ACCELERATOR_FRONTEND_ERROR_WHERE:
      if (!straps_.reports_errors) return false;
      error_where_ = value;
      break;
    case ACCELERATOR_FRONTEND_REPORT:
      return ReportError(value);
    case ACCELERATOR_FRONTEND_EVENTS_LOST:
      if (!straps_.reports_errors) return false;
      events_lost_ += value;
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
      Control().events &= ~ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_IMAGE_ASK;
      break;
    case ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH:
      boot_log_length_ = value;
      boot_events_ |= ACCELERATOR_RINGS_BOOT_STATUS_LOG;
      break;
    case ACCELERATOR_FRONTEND_EVENT_TAIL:
      if (!straps_.reports_errors) return false;
      // The room is the host's again in the write that shows it the record.
      if ((value & ACCELERATOR_FRONTEND_EVENT_TAIL_DUMP) != 0) {
        EventRing().has_dump_room = false;
      }
      return EventRing().WriteCpuRegister(
          ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL,
          value & ACCELERATOR_FRONTEND_EVENT_TAIL_SLOT_MASK);
    default:
      if (const auto within = CpusEventRegister(offset)) {
        return EventRing().WriteCpuRegister(
            *within, offset == ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE
                         ? value & kEventCanInterrupt
                         : value);
      }
      return Control().WriteCpuRegister(offset, value);
  }
  return true;
}

void AcceleratorFrontendLogic::TheWatchdogBit() {
  if (!straps_.reports_errors || HasDied()) return;
  error_where_ = 0;
  // Nobody is left to write a record of it.
  ++events_lost_;
  Count(ACCELERATOR_FRONTEND_REPORT_SOURCE_FIRMWARE,
        ACCELERATOR_FRONTEND_REPORT_SEVERITY_FATAL);
}

bool AcceleratorFrontendLogic::ReportError(std::uint32_t report) {
  const std::uint32_t source =
      (report & ACCELERATOR_FRONTEND_REPORT_SOURCE_MASK) >>
      ACCELERATOR_FRONTEND_REPORT_SOURCE_SHIFT;
  const std::uint32_t severity =
      (report & ACCELERATOR_FRONTEND_REPORT_SEVERITY_MASK) >>
      ACCELERATOR_FRONTEND_REPORT_SEVERITY_SHIFT;
  const bool has_source =
      (source >= 1 && source <= errors_.size()) ||
      (telemetry_ && source == ACCELERATOR_FRONTEND_REPORT_SOURCE_SENSOR);
  if (!straps_.reports_errors || !has_source || severity < 1 ||
      severity > Counts{}.size()) {
    return false;
  }
  Count(source, severity);
  last_record_due_ = HasDied();
  return true;
}

void AcceleratorFrontendLogic::Count(std::uint32_t source,
                                     std::uint32_t severity) {
  if (telemetry_ && source == ACCELERATOR_FRONTEND_REPORT_SOURCE_SENSOR) {
    telemetry_->CountAnError(severity);
  } else {
    ++errors_[source - 1][severity - 1];
  }
  ++error_sequence_;
  if (severity != ACCELERATOR_FRONTEND_REPORT_SEVERITY_FATAL) return;
  fatal_ = source;
  died_unseen_ = true;
  for (Channel& channel : channels_) channel.ready = false;
}

std::uint32_t AcceleratorFrontendLogic::ChannelsInterruptingTheCpu() const {
  if (HasDied()) return 0;
  std::uint32_t interrupting = 0;
  for (std::size_t channel = 0; channel < channels_.size(); ++channel) {
    if (!channels_[channel].CpuInterrupting()) continue;
    interrupting |= channel <= straps_.channels
                        ? 1U << channel
                        : ACCELERATOR_FRONTEND_INTERRUPTING_EVENTS;
  }
  return interrupting;
}

bool AcceleratorFrontendLogic::Interrupting(std::size_t vector) const {
  const Channel& channel = channels_[vector];
  // The boot's news is on the control channel's vector.
  const bool booting =
      vector == 0 && (boot_events_ & boot_interrupt_enable_) != 0;
  const bool dying = died_unseen_ && vector == EventRingNumber();
  return (channel.asking || booting || dying) && !channel.quieted;
}

bool AcceleratorFrontendLogic::Quieted() const {
  return std::ranges::any_of(channels_, &Channel::quieted);
}

void AcceleratorFrontendLogic::Rearm() {
  for (Channel& channel : channels_) channel.quieted = false;
}

}  // namespace socpuppet
