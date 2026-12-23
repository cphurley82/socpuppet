#ifndef SOCPUPPET_CORE_SCALE_UP_SWITCH_LOGIC_H_
#define SOCPUPPET_CORE_SCALE_UP_SWITCH_LOGIC_H_

#include <cstdint>
#include <span>

#include "socpuppet/core/scale_up_routing.h"
#include "socpuppet/regs/scale_up_switch.h"

namespace socpuppet {

// What socpuppet's 🎭 scale-up switch stand-in is, with no simulator
// attached (docs/models/scale-up-switch.md): the ports, the routes, the
// counters and the fabric manager's mark every block that routes has
// (ScaleUpRouting), each access counted against the port it came in on;
// all of it behind the registers the host manages it through
// (regs/scale_up_switch.rdl). Its SystemC shell, models/scale_up_switch.h,
// carries the accesses.
class ScaleUpSwitchLogic : public ScaleUpRouting {
 public:
  // The most ports a switch has: as many as its register map has room
  // for, a word each.
  static constexpr std::uint32_t kMostPorts =
      SCALE_UP_SWITCH_PORT_STATUS_SIZE / sizeof(std::uint32_t);

  // A switch of `ports` ports, 1 to kMostPorts.
  explicit ScaleUpSwitchLogic(std::uint32_t ports)
      : ScaleUpRouting(kLayout, ports) {}

  // Reads and writes of the management registers, by the host. Each returns
  // false, and touches nothing, if the access is refused.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in);

 private:
  static constexpr Layout kLayout{
      .most_ports = kMostPorts,
      .ports = SCALE_UP_SWITCH_PORTS,
      .ready = SCALE_UP_SWITCH_READY,
      .route_id = SCALE_UP_SWITCH_ROUTE_ID,
      .route = SCALE_UP_SWITCH_ROUTE,
      .interrupt_enable = SCALE_UP_SWITCH_INTERRUPT_ENABLE,
      .port_status = SCALE_UP_SWITCH_PORT_STATUS,
      .port_far_end = SCALE_UP_SWITCH_PORT_FAR_END,
      .port_control = SCALE_UP_SWITCH_PORT_CONTROL,
      .port_reads = SCALE_UP_SWITCH_PORT_READS,
      .port_writes = SCALE_UP_SWITCH_PORT_WRITES,
      .port_atomics = SCALE_UP_SWITCH_PORT_ATOMICS,
      .port_bytes = SCALE_UP_SWITCH_PORT_BYTES,
  };
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SCALE_UP_SWITCH_LOGIC_H_
