#ifndef SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_
#define SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_

#include <cstdint>
#include <span>

#include "socpuppet/core/pcie_configuration_space.h"

namespace socpuppet {

// The registers of a PCIe root port, with no simulator attached.
class PcieRootPortRegisters {
 public:
  // Who made the port, and which of their devices it is.
  struct Identity {
    std::uint16_t vendor_id = 0;
    std::uint16_t device_id = 0;
  };

  explicit PcieRootPortRegisters(const Identity& identity);

  // Reads from configuration space. Whatever is past its end reads as
  // zeros.
  void ReadConfiguration(std::uint64_t offset,
                         std::span<std::uint8_t> out) const;

 private:
  PcieConfigurationSpace configuration_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_
