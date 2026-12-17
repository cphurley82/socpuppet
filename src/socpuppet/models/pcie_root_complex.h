#ifndef SOCPUPPET_MODELS_PCIE_ROOT_COMPLEX_H_
#define SOCPUPPET_MODELS_PCIE_ROOT_COMPLEX_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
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
// each link, and the device on a link is on the bus beneath its port.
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
  sc_core::sc_vector<tlm_utils::simple_target_socket<PcieRootComplex>>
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
    for (auto& up : from_device) {
      up.register_b_transport(this, &PcieRootComplex::PassUp);
      up.register_transport_dbg(this, &PcieRootComplex::PassUpDebug);
    }
  }

 private:
  // The configuration window gives each function 4 KiB, and each device
  // room for eight functions.
  static constexpr std::uint64_t kFunctionConfigurationSize = 0x1000;
  static constexpr std::uint64_t kFunctionsPerDevice = 8;

  // Which link a configuration access goes down, if anybody is there to
  // answer it: function 0 of a device on bus 0 that has a link. The window
  // is laid out by bus, device and function in the order a requester ID
  // packs them (bus << 8 | device << 3 | function), so a function's place
  // in it, counted in 4 KiB, is who it is on the link.
  std::optional<std::size_t> LinkTo(
      const tlm::tlm_generic_payload& transaction) const {
    const std::uint64_t place =
        transaction.get_address() / kFunctionConfigurationSize;
    const std::uint64_t bus = place >> 8U;
    const std::uint64_t device = place / kFunctionsPerDevice;
    const std::uint64_t function = place % kFunctionsPerDevice;
    if (bus != 0 || function != 0 || device >= to_device.size()) {
      return std::nullopt;
    }
    return device;
  }

  // Who the device on a link is: bus 0, that device, function 0, packed as
  // a requester ID is.
  static std::uint16_t RequesterIdOfDevice(std::size_t device) {
    return static_cast<std::uint16_t>(device * kFunctionsPerDevice);
  }

  static std::uint64_t OffsetOf(const tlm::tlm_generic_payload& transaction) {
    return transaction.get_address() % kFunctionConfigurationSize;
  }

  // Nobody is there. A real bus answers a read of an empty slot with all
  // ones and lets a write fall on the floor, and that is how a host finds
  // out which slots are taken.
  static void AnswerForAnEmptySlot(tlm::tlm_generic_payload& transaction) {
    if (transaction.is_read()) {
      std::fill_n(transaction.get_data_ptr(), transaction.get_data_length(),
                  0xFF);
    }
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }

  // Which root port a configuration access is for, if it is for one:
  // function 0 of a device on bus 0 that is a root port.
  std::optional<std::size_t> RootPortAt(
      const tlm::tlm_generic_payload& transaction) const {
    const std::uint64_t place =
        transaction.get_address() / kFunctionConfigurationSize;
    const std::uint64_t bus = place >> 8U;
    const std::uint64_t device = place / kFunctionsPerDevice;
    const std::uint64_t function = place % kFunctionsPerDevice;
    if (bus != 0 || function != 0 || device >= root_ports_.size()) {
      return std::nullopt;
    }
    return device;
  }

  // A root port's registers are the root complex's own, so an access to
  // them goes down no link.
  void ConfigureRootPort(PcieRootPortRegisters& port,
                         tlm::tlm_generic_payload& transaction) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    if (transaction.is_read()) {
      port.ReadConfiguration(OffsetOf(transaction), data);
    } else {
      port.WriteConfiguration(OffsetOf(transaction), data);
    }
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }

  void Configure(tlm::tlm_generic_payload& transaction,
                 sc_core::sc_time& delay) {
    if (const std::optional<std::size_t> port = RootPortAt(transaction)) {
      ConfigureRootPort(root_ports_[*port], transaction);
      return;
    }
    const std::optional<std::size_t> link = LinkTo(transaction);
    if (!link) {
      AnswerForAnEmptySlot(transaction);
      return;
    }
    AsConfigurationAccess access{transaction, OffsetOf(transaction),
                                 RequesterIdOfDevice(*link)};
    to_device[*link]->b_transport(transaction, delay);
  }

  // Debug transport: the same, in no simulated time and with no side
  // effects, the way a debugger looks. Returns the bytes transferred.
  unsigned ConfigureDebug(tlm::tlm_generic_payload& transaction) {
    if (const std::optional<std::size_t> port = RootPortAt(transaction)) {
      ConfigureRootPort(root_ports_[*port], transaction);
      return transaction.get_data_length();
    }
    const std::optional<std::size_t> link = LinkTo(transaction);
    if (!link) {
      AnswerForAnEmptySlot(transaction);
      return transaction.get_data_length();
    }
    AsConfigurationAccess access{transaction, OffsetOf(transaction),
                                 RequesterIdOfDevice(*link)};
    return to_device[*link]->transport_dbg(transaction);
  }

  // 🎓 The root complex does not keep track of where the host put each
  // device's registers: each device knows its own BARs. So a memory access
  // is offered down each link in turn, and the first device it falls
  // inside claims it, as a device on a shared PCI bus claims an access by
  // decoding it. A device refuses an access that is not its own as
  // pcie_link.h says, and if every device does, so does the root complex.
  // ⚠️ One device's fault can hide the devices after it, since any other
  // answer claims the access. And each refusal is a round trip, which
  // costs nothing in one kernel and
  // would cost a crossing each with a device in another process. A real
  // server routes by address instead, with a root port in front of each
  // device, which this leaves out.
  void AccessMemory(tlm::tlm_generic_payload& transaction,
                    sc_core::sc_time& delay) {
    // The device compares addresses on the host's bus, and the bus handed
    // over an offset into the window.
    const AtAddress on_the_hosts_bus{transaction,
                                     mmio_base_ + transaction.get_address()};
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

  // A device a debug access is not for transfers nothing.
  unsigned AccessMemoryDebug(tlm::tlm_generic_payload& transaction) {
    const AtAddress on_the_hosts_bus{transaction,
                                     mmio_base_ + transaction.get_address()};
    for (auto& link : to_device) {
      if (const unsigned transferred = link->transport_dbg(transaction)) {
        return transferred;
      }
    }
    return 0;
  }

  void PassUp(tlm::tlm_generic_payload& transaction, sc_core::sc_time& delay) {
    dma->b_transport(transaction, delay);
  }

  unsigned PassUpDebug(tlm::tlm_generic_payload& transaction) {
    return dma->transport_dbg(transaction);
  }

  // The root ports, one for each link, by their device number on bus 0;
  // none on the flat bus.
  std::vector<PcieRootPortRegisters> root_ports_;
  std::uint64_t mmio_base_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PCIE_ROOT_COMPLEX_H_
