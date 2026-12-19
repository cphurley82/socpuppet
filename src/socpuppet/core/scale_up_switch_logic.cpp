#include "socpuppet/core/scale_up_switch_logic.h"

#include <cstddef>
#include <utility>
#include <vector>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/scale_up_switch.h"

namespace socpuppet {

namespace {

// Each register is 32 bits wide.
constexpr std::size_t kRegisterBytes = 4;

// The route table has a route for every ID a fabric has.
static_assert(SCALE_UP_SWITCH_ROUTE_ID_ID_MASK + 1 == kScaleUpIds);

}  // namespace

std::optional<std::uint32_t> ScaleUpSwitchLogic::PortAt(
    std::uint64_t offset, std::uint64_t first) const {
  if (offset < first || offset >= first + kMostPorts * kRegisterBytes ||
      (offset - first) % kRegisterBytes != 0) {
    return std::nullopt;
  }
  const auto port =
      static_cast<std::uint32_t>((offset - first) / kRegisterBytes);
  if (port >= ports_.size()) return std::nullopt;
  return port;
}

bool ScaleUpSwitchLogic::ReadRegister(std::uint64_t offset,
                                      std::span<std::uint8_t> out) const {
  if (out.size() != kRegisterBytes) return false;
  std::uint32_t value = 0;
  if (const auto status = PortAt(offset, SCALE_UP_SWITCH_PORT_STATUS)) {
    value =
        (ports_[*status].up ? SCALE_UP_SWITCH_PORT_STATUS_UP : 0U) |
        (ports_[*status].changed ? SCALE_UP_SWITCH_PORT_STATUS_CHANGED : 0U);
  } else if (const auto far = PortAt(offset, SCALE_UP_SWITCH_PORT_FAR_END)) {
    value = ports_[*far].far_end;
  } else if (const auto held = PortAt(offset, SCALE_UP_SWITCH_PORT_CONTROL)) {
    value = ports_[*held].held_down ? SCALE_UP_SWITCH_PORT_CONTROL_DOWN : 0U;
  } else if (const auto reads = PortAt(offset, SCALE_UP_SWITCH_PORT_READS)) {
    value = Accesses(*reads, ScaleUpAccess::kRead);
  } else if (const auto writes = PortAt(offset, SCALE_UP_SWITCH_PORT_WRITES)) {
    value = Accesses(*writes, ScaleUpAccess::kWrite);
  } else if (const auto atomics =
                 PortAt(offset, SCALE_UP_SWITCH_PORT_ATOMICS)) {
    value = Accesses(*atomics, ScaleUpAccess::kAtomic);
  } else if (const auto bytes = PortAt(offset, SCALE_UP_SWITCH_PORT_BYTES)) {
    value = ports_[*bytes].bytes;
  } else {
    switch (offset) {
      case SCALE_UP_SWITCH_PORTS:
        value = Ports();
        break;
      case SCALE_UP_SWITCH_READY:
        value = ready_ ? SCALE_UP_SWITCH_READY_READY : 0U;
        break;
      case SCALE_UP_SWITCH_ROUTE_ID:
        value = route_id_;
        break;
      case SCALE_UP_SWITCH_ROUTE:
        value = routes_[route_id_];
        break;
      default:
        return false;
    }
  }
  StoreLittleEndian(value, out);
  return true;
}

bool ScaleUpSwitchLogic::WriteRegister(std::uint64_t offset,
                                       std::span<const std::uint8_t> in) {
  if (in.size() != kRegisterBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  if (const auto port = PortAt(offset, SCALE_UP_SWITCH_PORT_STATUS)) {
    if ((value & SCALE_UP_SWITCH_PORT_STATUS_CHANGED) != 0) {
      ports_[*port].changed = false;
    }
    return true;
  }
  if (const auto port = PortAt(offset, SCALE_UP_SWITCH_PORT_CONTROL)) {
    Port& held = ports_[*port];
    const bool was_held_down = held.held_down;
    held.held_down = (value & SCALE_UP_SWITCH_PORT_CONTROL_DOWN) != 0;
    if (held.held_down && held.up) {
      held.up = false;
      held.changed = true;
      taken_down_.push_back(*port);
    }
    if (was_held_down && !held.held_down) let_up_.push_back(*port);
    return true;
  }
  switch (offset) {
    case SCALE_UP_SWITCH_READY:
      ready_ = (value & SCALE_UP_SWITCH_READY_READY) != 0;
      return true;
    case SCALE_UP_SWITCH_ROUTE_ID:
      route_id_ = value & SCALE_UP_SWITCH_ROUTE_ID_ID_MASK;
      return true;
    case SCALE_UP_SWITCH_ROUTE:
      // A route to a port the switch has not got is no route.
      if ((value & SCALE_UP_SWITCH_ROUTE_VALID) != 0 &&
          (value & SCALE_UP_SWITCH_ROUTE_PORT_MASK) >= ports_.size()) {
        return false;
      }
      routes_[route_id_] = value & (SCALE_UP_SWITCH_ROUTE_PORT_MASK |
                                    SCALE_UP_SWITCH_ROUTE_VALID);
      return true;
    default:
      return false;
  }
}

bool ScaleUpSwitchLogic::Train(std::uint32_t port,
                               std::uint32_t serial_number) {
  Port& training = ports_.at(port);
  if (training.held_down) return false;
  training.up = true;
  training.changed = true;
  training.far_end = serial_number;
  return true;
}

std::optional<std::uint32_t> ScaleUpSwitchLogic::RouteTo(
    std::uint32_t id) const {
  if (id >= kScaleUpIds) return std::nullopt;
  const std::uint32_t route = routes_[id];
  if ((route & SCALE_UP_SWITCH_ROUTE_VALID) == 0) return std::nullopt;
  return route & SCALE_UP_SWITCH_ROUTE_PORT_MASK;
}

std::vector<std::uint32_t> ScaleUpSwitchLogic::TakeTakenDown() {
  return std::exchange(taken_down_, {});
}

void ScaleUpSwitchLogic::FarEndTookTheLinkDown(std::uint32_t port) {
  if (port >= ports_.size() || !ports_[port].up) return;
  ports_[port].up = false;
  ports_[port].changed = true;
}

std::vector<std::uint32_t> ScaleUpSwitchLogic::TakeLetUp() {
  return std::exchange(let_up_, {});
}

void ScaleUpSwitchLogic::Count(std::uint32_t port, ScaleUpAccess kind,
                               std::uint32_t bytes) {
  Port& counted = ports_[port];
  ++counted.accesses[static_cast<std::size_t>(kind)];
  counted.bytes += bytes;
}

std::uint32_t ScaleUpSwitchLogic::Accesses(std::uint32_t port,
                                           ScaleUpAccess kind) const {
  return ports_[port].accesses[static_cast<std::size_t>(kind)];
}

}  // namespace socpuppet
