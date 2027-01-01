#include "socpuppet/core/telemetry_page.h"

namespace socpuppet {

std::optional<std::uint32_t> TelemetryPage::Read(std::uint64_t offset) const {
  if (!HasWordAt(offset)) return std::nullopt;
  return words_[offset / kWordBytes];
}

bool TelemetryPage::WriteFromTheHost(std::uint64_t offset,
                                     std::uint32_t value) {
  if (!HasWordAt(offset) || !IsTheHosts(offset)) return false;
  words_[offset / kWordBytes] = value;
  return true;
}

bool TelemetryPage::WriteFromTheCpu(std::uint64_t offset, std::uint32_t value) {
  if (!HasWordAt(offset) || IsTheHosts(offset)) return false;
  words_[offset / kWordBytes] = value;
  return true;
}

bool TelemetryPage::HasWordAt(std::uint64_t offset) {
  if (offset % kWordBytes != 0) return false;
  return offset == ACCELERATOR_TELEMETRY_LOOKS ||
         offset == ACCELERATOR_TELEMETRY_LOOK_EVERY ||
         (offset >= ACCELERATOR_TELEMETRY_SENSOR && offset < kSensorsEnd);
}

bool TelemetryPage::IsTheHosts(std::uint64_t offset) {
  return offset >= ACCELERATOR_TELEMETRY_SENSOR &&
         (offset - ACCELERATOR_TELEMETRY_SENSOR) %
                 ACCELERATOR_TELEMETRY_SENSOR_STRIDE ==
             ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED;
}

}  // namespace socpuppet
