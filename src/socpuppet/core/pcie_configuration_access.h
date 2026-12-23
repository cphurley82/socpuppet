#ifndef SOCPUPPET_CORE_PCIE_CONFIGURATION_ACCESS_H_
#define SOCPUPPET_CORE_PCIE_CONFIGURATION_ACCESS_H_

#include <cstdint>

namespace socpuppet {

// Which function a configuration access is for: its bus, device and
// function numbers, which a requester ID packs as bus << 8 | device << 3 |
// function.
struct PcieFunctionNumbers {
  explicit PcieFunctionNumbers(std::uint16_t requester_id)
      : bus(static_cast<std::uint8_t>(std::uint32_t{requester_id} >> 8U)),
        device(static_cast<std::uint8_t>((std::uint32_t{requester_id} >> 3U) &
                                         0x1FU)),
        function(static_cast<std::uint8_t>(requester_id & 0x7U)) {}

  std::uint8_t bus;
  std::uint8_t device;
  std::uint8_t function;
};

// 🎓 What a configuration access on a link says of whose it is, as the
// packets of one do. Type 0 is for the device at the link's far end. Type 1
// is for a function on a bus further down, for a bridge to pass on; the
// bridge right above that bus makes it type 0.
enum class PcieConfigurationType : std::uint8_t { kType0 = 0, kType1 = 1 };

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PCIE_CONFIGURATION_ACCESS_H_
