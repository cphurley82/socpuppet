#ifndef SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_
#define SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_

#include "socpuppet/core/pcie_bridge_registers.h"
#include "socpuppet/core/pcie_configuration_space.h"

namespace socpuppet {

// The registers of a PCIe root port, with no simulator attached.
//
// 🎓 A root port is where one PCIe link leaves the root complex. To the
// host it is a bridge, a function on bus 0 of the root complex, and what is
// on its link is on a bus of its own beneath it.
//
//   bus 0:  root port ── its link ──▶ bus 1: the device, device 0
class PcieRootPortRegisters : public PcieBridgeRegisters {
 public:
  explicit PcieRootPortRegisters(const Identity& identity)
      : PcieBridgeRegisters(
            identity, PcieConfigurationSpace::PciExpressType::kRootPort) {}
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PCIE_ROOT_PORT_REGISTERS_H_
