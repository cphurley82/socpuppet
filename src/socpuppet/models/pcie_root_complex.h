#ifndef SOCPUPPET_MODELS_PCIE_ROOT_COMPLEX_H_
#define SOCPUPPET_MODELS_PCIE_ROOT_COMPLEX_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <variant>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/pcie_root_port_registers.h"
#include "socpuppet/models/pcie_link.h"

namespace socpuppet {

// A PCIe root complex: where a host's memory-mapped bus meets PCIe links,
// one for each device on its bus.
//
//   host bus                                  the links
//   ecam ─────▶ configuration accesses ─┐
//   mmio ─────▶ memory accesses ────────┴──▶ to_device[0], [1], ...
//   dma  ◀───── the devices' own accesses ◀── from_device[0], [1], ...
//
// The host reaches the devices through two windows in its address map.
// `ecam` is the configuration window: 4 KiB of configuration space for
// each function, laid out by bus, device and function number. `mmio` is
// the memory window, in which the host places the devices' registers.
// Whatever a device sends up its link (DMA, and interrupts as MSI-X
// messages) goes out of `dma`, onto the host's bus.
//
// On the flat bus the devices are on bus 0, device 0 on the first link,
// device 1 on the second, and so on, and each is function 0 of its device.
// With root ports, devices 0, 1 and so on of bus 0 are root ports, one for
// each link, and the device on a link is on the bus beneath its port:
//
//   bus 0:  root port 0 ══ to_device[0] ══▶ bus 1 (as the host numbers it)
//           root port 1 ══ to_device[1] ══▶ bus 2
class PcieRootComplex : public sc_core::sc_module {
 public:
  // How many devices a bus has room for.
  static constexpr std::size_t kMostDevices = 32;
  // How the devices are arranged: all on the root complex's own bus, or
  // each beneath a root port of its own.
  enum class Topology { kFlat, kRootPorts };
  // What the root ports say they are: socpuppet's ("SP"), and its root
  // port ("RP").
  static constexpr PcieRootPortRegisters::Identity kRootPortIdentity{
      .vendor_id = 0x5350,
      .device_id = 0x5250,
  };

  tlm_utils::simple_target_socket<PcieRootComplex> ecam{"ecam"};
  tlm_utils::simple_target_socket<PcieRootComplex> mmio{"mmio"};
  tlm_utils::simple_initiator_socket<PcieRootComplex> dma{"dma"};
  // The links, one for each device, by its device number: down to it, and
  // up from it.
  sc_core::sc_vector<tlm_utils::simple_initiator_socket<PcieRootComplex>>
      to_device;
  sc_core::sc_vector<tlm_utils::simple_target_socket_tagged<PcieRootComplex>>
      from_device;

  // `mmio_base` is where the memory window is on the host's bus. A bus
  // hands a target the offset of an access into its window, and a device
  // compares addresses on the host's bus, so the root complex has to know
  // what to add back. `devices` is how many devices it has links for, 1 to
  // kMostDevices, and `topology` whether each is beneath a root port.
  PcieRootComplex(const sc_core::sc_module_name& name, std::uint64_t mmio_base,
                  std::size_t devices, Topology topology = Topology::kFlat)
      : sc_module(name),
        to_device("to_device", devices),
        from_device("from_device", devices),
        root_ports_(topology == Topology::kRootPorts ? devices : 0,
                    PcieRootPortRegisters{kRootPortIdentity}),
        mmio_base_(mmio_base) {
    ecam.register_b_transport(this, &PcieRootComplex::Configure);
    ecam.register_transport_dbg(this, &PcieRootComplex::ConfigureDebug);
    mmio.register_b_transport(this, &PcieRootComplex::AccessMemory);
    mmio.register_transport_dbg(this, &PcieRootComplex::AccessMemoryDebug);
    // Each link's way up is told apart by its number, which is its root
    // port's.
    for (std::size_t link = 0; link < from_device.size(); ++link) {
      const int tag = static_cast<int>(link);
      from_device[link].register_b_transport(this, &PcieRootComplex::PassUp,
                                             tag);
      from_device[link].register_transport_dbg(
          this, &PcieRootComplex::PassUpDebug, tag);
    }
  }

 private:
  // The configuration window gives each function 4 KiB, and each device
  // room for eight functions.
  static constexpr std::uint64_t kFunctionConfigurationSize = 0x1000;
  static constexpr std::uint64_t kFunctionsPerDevice = 8;

  // Who a configuration access is for: a function's bus, device and
  // function numbers. The window is laid out by them in the order a
  // requester ID packs them (bus << 8 | device << 3 | function), so a
  // function's place in it, counted in 4 KiB, is who it is: its requester
  // ID.
  struct Function {
    std::uint16_t requester_id = 0;
    std::uint64_t bus = 0;
    std::uint64_t device = 0;
    std::uint64_t function = 0;
  };
  static Function FunctionAt(const tlm::tlm_generic_payload& transaction) {
    const std::uint64_t place =
        transaction.get_address() / kFunctionConfigurationSize;
    return {
        .requester_id = static_cast<std::uint16_t>(place),
        .bus = place >> 8U,
        .device = (place / kFunctionsPerDevice) % kMostDevices,
        .function = place % kFunctionsPerDevice,
    };
  }

  // Where a configuration access goes: nowhere, to a root port's own
  // registers, or down a link to the function with that requester ID.
  struct Nobody {};
  struct ToARootPort {
    std::size_t port = 0;
  };
  struct DownALink {
    std::size_t link = 0;
    std::uint16_t requester_id = 0;
  };
  using ConfigurationDestination = std::variant<Nobody, ToARootPort, DownALink>;

  // Only function 0 of a device is ever there, since each device is one
  // function. On the flat bus, the devices are on bus 0, a link each. With
  // root ports, the ports are on bus 0, and the one device on a port's link
  // is device 0 of the bus beneath it, which the host numbered.
  ConfigurationDestination RouteConfiguration(
      const tlm::tlm_generic_payload& transaction) const {
    const Function to = FunctionAt(transaction);
    if (to.function != 0) return Nobody{};
    if (IsFlat()) {
      if (to.bus != 0 || to.device >= to_device.size()) return Nobody{};
      return DownALink{.link = to.device, .requester_id = to.requester_id};
    }
    if (to.bus == 0) {
      if (to.device >= root_ports_.size()) return Nobody{};
      return ToARootPort{.port = to.device};
    }
    if (to.device != 0) return Nobody{};
    for (std::size_t port = 0; port < root_ports_.size(); ++port) {
      if (root_ports_[port].SecondaryBus() == to.bus) {
        return DownALink{.link = port, .requester_id = to.requester_id};
      }
    }
    return Nobody{};
  }

  // Whether the devices are all on bus 0, with no root ports.
  bool IsFlat() const { return root_ports_.empty(); }

  // 🎓 A root complex ends the host's access and makes a transaction of its
  // own on the link, as a real one makes a TLP: the access's command,
  // address, bytes, byte enables and streaming width, and none of what the
  // host's side put on it for its own bus (DBT-RISE puts its hart's
  // number), which a PCIe link does not carry. `on_the_link` is new, and
  // goes to `address`. The device's response is the access's.
  static void MakeTheTransactionOnTheLink(
      const tlm::tlm_generic_payload& access, std::uint64_t address,
      tlm::tlm_generic_payload& on_the_link) {
    on_the_link.set_command(access.get_command());
    on_the_link.set_address(address);
    on_the_link.set_data_ptr(access.get_data_ptr());
    on_the_link.set_data_length(access.get_data_length());
    on_the_link.set_byte_enable_ptr(access.get_byte_enable_ptr());
    on_the_link.set_byte_enable_length(access.get_byte_enable_length());
    on_the_link.set_streaming_width(access.get_streaming_width());
    on_the_link.set_response_status(tlm::TLM_INCOMPLETE_RESPONSE);
  }

  static std::uint64_t OffsetOf(const tlm::tlm_generic_payload& transaction) {
    return transaction.get_address() % kFunctionConfigurationSize;
  }

  // Answers a configuration access that goes down no link: a root port's
  // registers are the root complex's own, and an empty slot is nobody's. A
  // real bus answers a read of an empty slot with all ones and lets a
  // write fall on the floor, and that is how a host finds out which slots
  // are taken.
  void AnswerHere(const ConfigurationDestination& destination,
                  tlm::tlm_generic_payload& transaction) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    if (const auto* port = std::get_if<ToARootPort>(&destination)) {
      if (transaction.is_read()) {
        root_ports_[port->port].ReadConfiguration(OffsetOf(transaction), data);
      } else {
        root_ports_[port->port].WriteConfiguration(OffsetOf(transaction), data);
      }
    } else if (transaction.is_read()) {
      std::ranges::fill(data, std::uint8_t{0xFF});
    }
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }

  void Configure(tlm::tlm_generic_payload& transaction,
                 sc_core::sc_time& delay) {
    const ConfigurationDestination destination =
        RouteConfiguration(transaction);
    if (const auto* down = std::get_if<DownALink>(&destination)) {
      tlm::tlm_generic_payload on_the_link;
      MakeTheTransactionOnTheLink(transaction, transaction.get_address(),
                                  on_the_link);
      AsConfigurationAccess access{on_the_link, OffsetOf(transaction),
                                   down->requester_id};
      to_device[down->link]->b_transport(on_the_link, delay);
      transaction.set_response_status(on_the_link.get_response_status());
      return;
    }
    AnswerHere(destination, transaction);
  }

  // Debug transport: the same, in no simulated time and with no side
  // effects, the way a debugger looks. Returns the bytes transferred.
  unsigned ConfigureDebug(tlm::tlm_generic_payload& transaction) {
    const ConfigurationDestination destination =
        RouteConfiguration(transaction);
    if (const auto* down = std::get_if<DownALink>(&destination)) {
      tlm::tlm_generic_payload on_the_link;
      MakeTheTransactionOnTheLink(transaction, transaction.get_address(),
                                  on_the_link);
      AsConfigurationAccess access{on_the_link, OffsetOf(transaction),
                                   down->requester_id};
      return to_device[down->link]->transport_dbg(on_the_link);
    }
    AnswerHere(destination, transaction);
    return transaction.get_data_length();
  }

  // Which link a memory access goes down, with root ports: the one whose
  // port's window holds the whole of it, if any does.
  std::optional<std::size_t> LinkWhoseWindowHolds(
      const tlm::tlm_generic_payload& transaction) const {
    for (std::size_t port = 0; port < root_ports_.size(); ++port) {
      if (root_ports_[port].ForwardsMemory(transaction.get_address(),
                                           transaction.get_data_length())) {
        return port;
      }
    }
    return std::nullopt;
  }

  // A memory access from the host, which goes down a link as the root
  // complex's own transaction. The ports and the devices compare addresses
  // on the host's bus, and the bus handed over an offset into the window,
  // so the window's base is added back first.
  void AccessMemory(tlm::tlm_generic_payload& transaction,
                    sc_core::sc_time& delay) {
    tlm::tlm_generic_payload on_the_link;
    MakeTheTransactionOnTheLink(
        transaction, mmio_base_ + transaction.get_address(), on_the_link);
    if (IsFlat()) {
      OfferRoundEveryLink(on_the_link, delay);
    } else {
      SendDownTheLinkWhoseWindowHoldsIt(on_the_link, delay);
    }
    transaction.set_response_status(on_the_link.get_response_status());
  }

  // 🎓 With root ports, the root complex reads each port's window and
  // sends a memory access down the one link whose port holds it, as a
  // server does. One no port holds is answered here, with an address
  // error, and goes down no link.
  void SendDownTheLinkWhoseWindowHoldsIt(tlm::tlm_generic_payload& transaction,
                                         sc_core::sc_time& delay) {
    if (const std::optional<std::size_t> link =
            LinkWhoseWindowHolds(transaction)) {
      to_device[*link]->b_transport(transaction, delay);
    } else {
      transaction.set_response_status(tlm::TLM_ADDRESS_ERROR_RESPONSE);
    }
  }

  // 🎓 On the flat bus the root complex keeps no copy of where the host
  // put each device's registers: each device knows its own BARs. So a
  // memory access is offered down each link in turn, and the first device
  // it falls inside claims it, as a device on a shared PCI bus claims an
  // access by decoding it. A device refuses an access that is not its own
  // as pcie_link.h says, and if every device does, so does the root
  // complex. ⚠️ One device's fault can hide the devices after it, since any
  // other answer claims the access. And each refusal is a round trip, which
  // costs nothing in one kernel and would cost a crossing each with a
  // device in another process.
  void OfferRoundEveryLink(tlm::tlm_generic_payload& transaction,
                           sc_core::sc_time& delay) {
    for (auto& link : to_device) {
      // Each device is offered the access unanswered, marked incomplete as
      // TLM-2.0 has an initiator send it, and not still carrying the last
      // device's refusal.
      transaction.set_response_status(tlm::TLM_INCOMPLETE_RESPONSE);
      link->b_transport(transaction, delay);
      if (transaction.get_response_status() !=
          tlm::TLM_ADDRESS_ERROR_RESPONSE) {
        return;
      }
    }
  }

  // Debug transport: the same, in no simulated time and with no side
  // effects. A device a debug access is not for transfers nothing.
  unsigned AccessMemoryDebug(tlm::tlm_generic_payload& transaction) {
    tlm::tlm_generic_payload on_the_link;
    MakeTheTransactionOnTheLink(
        transaction, mmio_base_ + transaction.get_address(), on_the_link);
    if (!IsFlat()) {
      const std::optional<std::size_t> link = LinkWhoseWindowHolds(on_the_link);
      return link ? to_device[*link]->transport_dbg(on_the_link) : 0;
    }
    for (auto& link : to_device) {
      if (const unsigned transferred = link->transport_dbg(on_the_link)) {
        return transferred;
      }
    }
    return 0;
  }

  // What a device sends up goes out of `dma` as it came, marked with who
  // sent it. With root ports, only once the host has let the device's port
  // be a bus master, as an endpoint sends nothing until it is one itself.
  void PassUp(int link, tlm::tlm_generic_payload& transaction,
              sc_core::sc_time& delay) {
    if (!IsFlat() &&
        !root_ports_[static_cast<std::size_t>(link)].IsBusMaster()) {
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    dma->b_transport(transaction, delay);
  }

  // A debugger looking up a link is not the device being a bus master, so
  // it is not held back by the port.
  unsigned PassUpDebug(int /*link*/, tlm::tlm_generic_payload& transaction) {
    return dma->transport_dbg(transaction);
  }

  // The root ports, one for each link, by their device number on bus 0;
  // none on the flat bus.
  std::vector<PcieRootPortRegisters> root_ports_;
  std::uint64_t mmio_base_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PCIE_ROOT_COMPLEX_H_
