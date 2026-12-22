#ifndef SOCPUPPET_MODELS_PCIE_SWITCH_H_
#define SOCPUPPET_MODELS_PCIE_SWITCH_H_

#include <cstddef>
#include <cstdint>
#include <optional>
#include <variant>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/pcie_bridge_registers.h"
#include "socpuppet/core/pcie_bus_of_bridges.h"
#include "socpuppet/core/pcie_configuration_access.h"
#include "socpuppet/core/pcie_configuration_space.h"
#include "socpuppet/models/pcie_link.h"

namespace socpuppet {

// A PCIe switch: one link towards the host, and one for each device beneath
// it (docs/models/pcie-switch.md).
//
//   the link up                                         the links down
//   from_host ─▶ upstream ─▶ the bus ─┬─ downstream port 0 ─▶ to_device[0]
//                port        inside   └─ downstream port 1 ─▶ to_device[1]
//   to_host   ◀─ what the devices send, by both bridges ◀─ from_device[n]
//
// 🎓 It is made of bridges like a root port and nothing else: the upstream
// port, and a downstream port for each link, which are the devices of a bus
// inside the switch. An access goes down through two of them, and each
// passes on only what the host has told it is beneath it.
//
// Its place is beneath a root port, or a downstream port of another switch:
// a flat root complex has no bridge, and sends nothing down for a bus
// beneath. What a device sends always goes up, a sibling's address too: no
// access crosses from one downstream port to another.
class PcieSwitch : public sc_core::sc_module {
 public:
  // How many downstream ports there can be: the devices the bus inside the
  // switch has room for.
  static constexpr std::size_t kMostDevices = PcieBusOfBridges::kMostDevices;
  // What its ports say they are: socpuppet's ("SP"), and a switch's
  // upstream ("SU") or downstream ("SD") port.
  static constexpr PcieBridgeRegisters::Identity kUpstreamPortIdentity{
      .vendor_id = 0x5350,
      .device_id = 0x5355,
  };
  static constexpr PcieBridgeRegisters::Identity kDownstreamPortIdentity{
      .vendor_id = 0x5350,
      .device_id = 0x5344,
  };

  // The link to the host, or to a switch above.
  tlm_utils::simple_target_socket<PcieSwitch> from_host{"from_host"};
  tlm_utils::simple_initiator_socket<PcieSwitch> to_host{"to_host"};
  // The links to the devices, one beneath each downstream port.
  sc_core::sc_vector<tlm_utils::simple_initiator_socket<PcieSwitch>> to_device;
  sc_core::sc_vector<tlm_utils::simple_target_socket_tagged<PcieSwitch>>
      from_device;

  // `devices` is how many downstream ports it has, 1 to kMostDevices.
  PcieSwitch(const sc_core::sc_module_name& name, std::size_t devices)
      : sc_module(name),
        to_device("to_device", devices),
        from_device("from_device", devices),
        upstream_port_(kUpstreamPortIdentity,
                       PcieConfigurationSpace::PciExpressType::kUpstreamPort),
        downstream_ports_(
            devices,
            PcieBridgeRegisters{
                kDownstreamPortIdentity,
                PcieConfigurationSpace::PciExpressType::kDownstreamPort}) {
    from_host.register_b_transport(this, &PcieSwitch::FromHost);
    from_host.register_transport_dbg(this, &PcieSwitch::FromHostDebug);
    for (std::size_t link = 0; link < from_device.size(); ++link) {
      const int tag = static_cast<int>(link);
      from_device[link].register_b_transport(this, &PcieSwitch::PassUp, tag);
      from_device[link].register_transport_dbg(this, &PcieSwitch::PassUpDebug,
                                               tag);
    }
  }

 private:
  void FromHost(tlm::tlm_generic_payload& transaction,
                sc_core::sc_time& delay) {
    AnswerOrPassDown(transaction, [&](std::size_t link) {
      to_device[link]->b_transport(transaction, delay);
    });
  }

  // Debug transport: the same, in no simulated time, the way a debugger
  // looks. Returns the bytes transferred, none if nobody answers.
  unsigned FromHostDebug(tlm::tlm_generic_payload& transaction) {
    std::optional<unsigned> beneath;
    AnswerOrPassDown(transaction, [&](std::size_t link) {
      beneath = to_device[link]->transport_dbg(transaction);
    });
    if (beneath) return *beneath;
    return transaction.is_response_ok() ? transaction.get_data_length() : 0;
  }

  // Does what an access from the host asks: answers it, if it is for one of
  // the switch's own ports or for nobody, and otherwise has `pass_down` send
  // it down the link it is given.
  void AnswerOrPassDown(tlm::tlm_generic_payload& transaction,
                        const auto& pass_down) {
    if (const PcieConfigurationAccess* access =
            ConfigurationAccessOf(transaction)) {
      Configure(*access, transaction, pass_down);
      return;
    }
    if (const std::optional<std::size_t> link =
            LinkWhoseWindowHolds(transaction)) {
      pass_down(*link);
    } else {
      transaction.set_response_status(tlm::TLM_ADDRESS_ERROR_RESPONSE);
    }
  }

  // A configuration access of type 0 is to the upstream port, which is the
  // device at the far end of the link from the host. One of type 1 is to a
  // downstream port or to something beneath one, if it is to a bus the host
  // has said is beneath the upstream port.
  void Configure(const PcieConfigurationAccess& access,
                 tlm::tlm_generic_payload& transaction, const auto& pass_down) {
    const std::uint64_t offset = transaction.get_address();
    if (access.type == PcieConfigurationType::kType0) {
      AccessConfiguration(upstream_port_, offset, transaction);
      return;
    }
    const PcieFunctionNumbers to{access.to};
    const PcieConfigurationDestination destination =
        upstream_port_.ForwardsConfiguration(to.bus)
            ? downstream_ports_.RouteConfiguration(
                  upstream_port_.SecondaryBus(), to)
            : PcieNobody{};
    if (const auto* port = std::get_if<PcieToABridge>(&destination)) {
      AccessConfiguration(downstream_ports_[port->bridge], offset, transaction);
    } else if (const auto* down = std::get_if<PcieDownALink>(&destination)) {
      const AsConfigurationAccess further{transaction, offset, access.to,
                                          down->type};
      pass_down(down->link);
    } else {
      transaction.set_response_status(tlm::TLM_ADDRESS_ERROR_RESPONSE);
    }
  }

  // Which link a memory access goes down: the one whose downstream port's
  // window holds it, if the upstream port's holds it too.
  std::optional<std::size_t> LinkWhoseWindowHolds(
      const tlm::tlm_generic_payload& transaction) const {
    const std::uint64_t address = transaction.get_address();
    const std::size_t length = transaction.get_data_length();
    if (!upstream_port_.ForwardsMemory(address, length)) return std::nullopt;
    return downstream_ports_.LinkWhoseWindowHolds(address, length);
  }

  // What a device sends up goes out of `to_host` as it came, marked with who
  // sent it, once the host has let both bridges on its way be bus masters.
  void PassUp(int link, tlm::tlm_generic_payload& transaction,
              sc_core::sc_time& delay) {
    if (!downstream_ports_[static_cast<std::size_t>(link)].IsBusMaster() ||
        !upstream_port_.IsBusMaster()) {
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    to_host->b_transport(transaction, delay);
  }

  // A debugger looking up a link is not the device being a bus master, so
  // it is not held back by the ports.
  unsigned PassUpDebug(int /*link*/, tlm::tlm_generic_payload& transaction) {
    return to_host->transport_dbg(transaction);
  }

  PcieBridgeRegisters upstream_port_;
  // The devices of the bus inside the switch, one for each link.
  PcieBusOfBridges downstream_ports_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PCIE_SWITCH_H_
