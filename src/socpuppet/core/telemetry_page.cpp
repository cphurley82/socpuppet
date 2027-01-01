#include "socpuppet/core/telemetry_page.h"

#include "socpuppet/regs/accelerator_frontend.h"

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
  if (!HasWordAt(offset) || IsTheHosts(offset) || IsACount(offset)) {
    return false;
  }
  words_[offset / kWordBytes] = value;
  return true;
}

void TelemetryPage::CountAnError(std::uint32_t severity) {
  ++words_[(ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CORRECTED / kWordBytes) +
           severity - ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED];
}

bool TelemetryPage::HasWordAt(std::uint64_t offset) {
  if (offset % kWordBytes != 0) return false;
  return offset == ACCELERATOR_TELEMETRY_LOOKS ||
         offset == ACCELERATOR_TELEMETRY_LOOK_EVERY || IsACount(offset) ||
         (offset >= ACCELERATOR_TELEMETRY_SENSOR && offset < kSensorsEnd);
}

bool TelemetryPage::IsTheHosts(std::uint64_t offset) {
  return offset >= ACCELERATOR_TELEMETRY_SENSOR &&
         (offset - ACCELERATOR_TELEMETRY_SENSOR) %
                 ACCELERATOR_TELEMETRY_SENSOR_STRIDE ==
             ACCELERATOR_TELEMETRY_SENSOR_WARNING_ASKED;
}

bool TelemetryPage::IsACount(std::uint64_t offset) {
  return offset >= ACCELERATOR_TELEMETRY_SENSOR_ERRORS_CORRECTED &&
         offset <= ACCELERATOR_TELEMETRY_SENSOR_ERRORS_FATAL;
}

}  // namespace socpuppet
