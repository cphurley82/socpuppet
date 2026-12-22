#ifndef SOCPUPPET_MODELS_PCIE_LINK_EXTENSIONS_H_
#define SOCPUPPET_MODELS_PCIE_LINK_EXTENSIONS_H_

#include <cstdint>
#include <span>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/models/pcie_link.h"
#include "socpuppet/models/process_bridge_extensions.h"

namespace socpuppet {

// What a PCIe link's transactions carry beyond address and bytes, for a
// process bridge standing in for the link (models/process_bridge_end.h):
// down it, which function a configuration access is to, a requester ID of
// two bytes, and of which type it is, in one; and up it, which function sent
// a transaction, a requester ID.
inline ProcessBridgeExtensions PcieLinkExtensions() {
  ProcessBridgeExtensions extensions;
  extensions.Carry<PcieConfigurationAccess>(
      3,
      [](const PcieConfigurationAccess& access, std::span<std::uint8_t> bytes) {
        StoreLittleEndian(access.to, bytes);
        bytes[2] = static_cast<std::uint8_t>(access.type);
      },
      [](std::span<const std::uint8_t> bytes) {
        return PcieConfigurationAccess(
            LoadLittleEndian<std::uint16_t>(bytes),
            static_cast<PcieConfigurationType>(bytes[2]));
      });
  extensions.Carry<PcieRequesterId>(
      2,
      [](const PcieRequesterId& requester, std::span<std::uint8_t> bytes) {
        StoreLittleEndian(requester.id, bytes);
      },
      [](std::span<const std::uint8_t> bytes) {
        return PcieRequesterId(LoadLittleEndian<std::uint16_t>(bytes));
      });
  return extensions;
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PCIE_LINK_EXTENSIONS_H_
