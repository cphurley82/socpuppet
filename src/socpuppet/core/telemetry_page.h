#ifndef SOCPUPPET_CORE_TELEMETRY_PAGE_H_
#define SOCPUPPET_CORE_TELEMETRY_PAGE_H_

#include <array>
#include <cstdint>
#include <optional>

#include "socpuppet/regs/accelerator_telemetry.h"

namespace socpuppet {

// The telemetry page of an accelerator card's frontend: what the card's
// firmware says of its sensors, and the warning limit the host wants for each
// (docs/models/card-telemetry.md). It keeps the words, each written by one
// side and read by both, and makes nothing of them. The counts of the
// sensors' errors are its own, and neither side writes them.
//
// Its map is regs/accelerator_telemetry.rdl, and offsets here count from the
// start of the page.
class TelemetryPage {
 public:
  // What either side reads at `offset`. Nothing if there is no word there.
  std::optional<std::uint32_t> Read(std::uint64_t offset) const;

  // A write by the host, which has the warning limits it asks for, or by the
  // card's CPU, which has every other word. False, with nothing touched, if
  // there is no word of that side's at `offset`.
  bool WriteFromTheHost(std::uint64_t offset, std::uint32_t value);
  bool WriteFromTheCpu(std::uint64_t offset, std::uint32_t value);

  // Counts an error whose source is a sensor, of a severity as `REPORT` has
  // it, from ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED up.
  void CountAnError(std::uint32_t severity);

 private:
  static constexpr std::uint64_t kWordBytes = 4;
  static constexpr std::uint64_t kSensorsEnd =
      ACCELERATOR_TELEMETRY_SENSOR + (ACCELERATOR_TELEMETRY_SENSOR_COUNT *
                                      ACCELERATOR_TELEMETRY_SENSOR_STRIDE);

  // Whether there is a word at `offset`, and whether it is the host's.
  static bool HasWordAt(std::uint64_t offset);
  static bool IsTheHosts(std::uint64_t offset);
  // Whether the word there is a count, which the page itself writes.
  static bool IsACount(std::uint64_t offset);

  // Every word up to the last sensor's, those there are not among them.
  std::array<std::uint32_t, kSensorsEnd / kWordBytes> words_{};
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_TELEMETRY_PAGE_H_
