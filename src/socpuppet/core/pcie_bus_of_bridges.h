#ifndef SOCPUPPET_CORE_PCIE_BUS_OF_BRIDGES_H_
#define SOCPUPPET_CORE_PCIE_BUS_OF_BRIDGES_H_

#include <cstddef>
#include <cstdint>
#include <optional>
#include <variant>
#include <vector>

#include "socpuppet/core/pcie_bridge_registers.h"

namespace socpuppet {

// Which function a configuration access is for: its bus, device and
// function numbers, which a requester ID packs as bus << 8 | device << 3 |
// function.
struct PcieFunctionNumbers {
  explicit PcieFunctionNumbers(std::uint16_t requester_id)
      : bus(static_cast<std::uint8_t>(requester_id >> 8U)),
        device(static_cast<std::uint8_t>((requester_id >> 3U) & 0x1FU)),
        function(static_cast<std::uint8_t>(requester_id & 0x7U)) {}

  std::uint8_t bus;
  std::uint8_t device;
  std::uint8_t function;
};

// Where a configuration access goes: nowhere, to a bridge's own registers,
// or down a link.
struct PcieNobody {};
struct PcieToABridge {
  std::size_t bridge = 0;
};
struct PcieDownALink {
  std::size_t link = 0;
};
using PcieConfigurationDestination =
    std::variant<PcieNobody, PcieToABridge, PcieDownALink>;

// A bus with nothing on it but bridges, each with a link of its own beneath
// it, and no simulator attached: a root complex's bus 0, with its root
// ports. It decides, by what the host wrote into the bridges, which link an
// access goes down.
//
//   the bus:  bridge 0 ── link 0 ──▶ the bus beneath bridge 0
//             bridge 1 ── link 1 ──▶ the bus beneath bridge 1
class PcieBusOfBridges {
 public:
  // How many devices a bus has room for.
  static constexpr std::size_t kMostDevices = 32;

  // `bridges` of them, devices 0, 1 and on of the bus, each as `made`.
  PcieBusOfBridges(std::size_t bridges, const PcieBridgeRegisters& made)
      : bridges_(bridges, made) {}

  bool IsEmpty() const { return bridges_.empty(); }
  PcieBridgeRegisters& operator[](std::size_t bridge) {
    return bridges_[bridge];
  }

  // Where a configuration access to the function `to` goes, when this bus is
  // number `number`. Each bridge is function 0 of its device, and a link has
  // one device at its far end: device 0 of the bus beneath the bridge.
  PcieConfigurationDestination RouteConfiguration(
      std::uint8_t number, const PcieFunctionNumbers& to) const {
    if (to.function != 0) return PcieNobody{};
    if (to.bus == number) {
      if (to.device >= bridges_.size()) return PcieNobody{};
      return PcieToABridge{.bridge = to.device};
    }
    if (to.device != 0) return PcieNobody{};
    for (std::size_t link = 0; link < bridges_.size(); ++link) {
      if (bridges_[link].SecondaryBus() == to.bus) {
        return PcieDownALink{.link = link};
      }
    }
    return PcieNobody{};
  }

  // Which link a memory access of `length` bytes at `address` goes down:
  // the one beneath the bridge whose window holds the whole of it, if any
  // does.
  std::optional<std::size_t> LinkWhoseWindowHolds(std::uint64_t address,
                                                  std::size_t length) const {
    for (std::size_t link = 0; link < bridges_.size(); ++link) {
      if (bridges_[link].ForwardsMemory(address, length)) return link;
    }
    return std::nullopt;
  }

 private:
  // By their device number on the bus.
  std::vector<PcieBridgeRegisters> bridges_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PCIE_BUS_OF_BRIDGES_H_
