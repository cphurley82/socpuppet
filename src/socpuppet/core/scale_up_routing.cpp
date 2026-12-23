#include "socpuppet/core/scale_up_routing.h"

#include <cstddef>
#include <cstdint>
#include <utility>
#include <vector>

#include "socpuppet/regs/scale_up_switch.h"

namespace socpuppet {

namespace {

// Each register is 32 bits wide.
constexpr std::uint64_t kRegisterBytes = 4;

// The bits of the registers below, which every block that routes has alike:
// the switch's map is where they are written.
constexpr std::uint32_t kReady = SCALE_UP_SWITCH_READY_READY;
constexpr std::uint32_t kUp = SCALE_UP_SWITCH_PORT_STATUS_UP;
constexpr std::uint32_t kChanged = SCALE_UP_SWITCH_PORT_STATUS_CHANGED;
constexpr std::uint32_t kDown = SCALE_UP_SWITCH_PORT_CONTROL_DOWN;
constexpr std::uint32_t kIdMask = SCALE_UP_SWITCH_ROUTE_ID_ID_MASK;
constexpr std::uint32_t kPortMask = SCALE_UP_SWITCH_ROUTE_PORT_MASK;
constexpr std::uint32_t kValid = SCALE_UP_SWITCH_ROUTE_VALID;

// A bit for each of `ports` ports, 32 at most.
constexpr std::uint32_t PortsAsBits(std::size_t ports) {
  return static_cast<std::uint32_t>((std::uint64_t{1} << ports) - 1);
}

// The route table has a route for every ID a fabric has.
static_assert(kIdMask + 1 == kScaleUpIds);

}  // namespace

std::optional<std::uint32_t> ScaleUpRouting::PortAt(std::uint64_t offset,
                                                    std::uint64_t first) const {
  if (offset < first ||
      offset >= first + (layout_->most_ports * kRegisterBytes) ||
      (offset - first) % kRegisterBytes != 0) {
    return std::nullopt;
  }
  const auto port =
      static_cast<std::uint32_t>((offset - first) / kRegisterBytes);
  if (port >= ports_.size()) return std::nullopt;
  return port;
}

std::optional<std::uint32_t> ScaleUpRouting::ReadRegister(
    std::uint64_t offset) const {
  if (offset == layout_->ports) return Ports();
  if (offset == layout_->ready) return ready_ ? kReady : 0U;
  if (offset == layout_->route_id) return route_id_;
  if (offset == layout_->route) return routes_[route_id_];
  if (offset == layout_->interrupt_enable) return interrupt_enable_;
  if (const auto status = PortAt(offset, layout_->port_status)) {
    return (ports_[*status].up ? kUp : 0U) |
           (ports_[*status].changed ? kChanged : 0U);
  }
  if (const auto far = PortAt(offset, layout_->port_far_end)) {
    return ports_[*far].far_end;
  }
  if (const auto held = PortAt(offset, layout_->port_control)) {
    return ports_[*held].held_down ? kDown : 0U;
  }
  if (const auto reads = PortAt(offset, layout_->port_reads)) {
    return Accesses(*reads, ScaleUpAccess::kRead);
  }
  if (const auto writes = PortAt(offset, layout_->port_writes)) {
    return Accesses(*writes, ScaleUpAccess::kWrite);
  }
  if (const auto atomics = PortAt(offset, layout_->port_atomics)) {
    return Accesses(*atomics, ScaleUpAccess::kAtomic);
  }
  if (const auto bytes = PortAt(offset, layout_->port_bytes)) {
    return ports_[*bytes].bytes;
  }
  return std::nullopt;
}

bool ScaleUpRouting::WriteRegister(std::uint64_t offset, std::uint32_t value) {
  if (offset == layout_->ready) {
    ready_ = (value & kReady) != 0;
    return true;
  }
  if (offset == layout_->route_id) {
    route_id_ = value & kIdMask;
    return true;
  }
  if (offset == layout_->route) {
    // A route to a port the block has not got is no route.
    if ((value & kValid) != 0 && (value & kPortMask) >= ports_.size()) {
      return false;
    }
    routes_[route_id_] = value & (kPortMask | kValid);
    return true;
  }
  if (offset == layout_->interrupt_enable) {
    interrupt_enable_ = value & PortsAsBits(ports_.size());
    // A host that masks a change and at once enables it again is told of it
    // again: the line has to fall first.
    quieted_ = true;
    return true;
  }
  if (const auto port = PortAt(offset, layout_->port_status)) {
    if ((value & kChanged) != 0) {
      ports_[*port].changed = false;
      quieted_ = true;
    }
    return true;
  }
  if (const auto port = PortAt(offset, layout_->port_control)) {
    Control(*port, (value & kDown) != 0);
    return true;
  }
  return false;
}

bool ScaleUpRouting::Interrupting(std::size_t vector) const {
  if (vector != 0 || quieted_) return false;
  for (std::size_t port = 0; port < ports_.size(); ++port) {
    if (ports_[port].changed && ((interrupt_enable_ >> port) & 1U) != 0) {
      return true;
    }
  }
  return false;
}

void ScaleUpRouting::Control(std::uint32_t port, bool hold_down) {
  Port& held = ports_[port];
  const bool was_held_down = held.held_down;
  held.held_down = hold_down;
  if (held.held_down && held.up) {
    held.up = false;
    held.changed = true;
    taken_down_.push_back(port);
  }
  if (was_held_down && !held.held_down) let_up_.push_back(port);
}

bool ScaleUpRouting::Train(std::uint32_t port, std::uint32_t serial_number) {
  Port& training = ports_.at(port);
  if (training.held_down) return false;
  training.up = true;
  training.changed = true;
  training.far_end = serial_number;
  return true;
}

std::optional<std::uint32_t> ScaleUpRouting::RouteTo(std::uint32_t id) const {
  if (id >= kScaleUpIds) return std::nullopt;
  const std::uint32_t route = routes_[id];
  if ((route & kValid) == 0) return std::nullopt;
  return route & kPortMask;
}

std::vector<std::uint32_t> ScaleUpRouting::TakeTakenDown() {
  return std::exchange(taken_down_, {});
}

std::vector<std::uint32_t> ScaleUpRouting::TakeLetUp() {
  return std::exchange(let_up_, {});
}

void ScaleUpRouting::FarEndTookTheLinkDown(std::uint32_t port) {
  if (port >= ports_.size() || !ports_[port].up) return;
  ports_[port].up = false;
  ports_[port].changed = true;
}

void ScaleUpRouting::Count(std::uint32_t port, ScaleUpAccess kind,
                           std::uint32_t bytes) {
  Port& counted = ports_[port];
  ++counted.accesses[static_cast<std::size_t>(kind)];
  counted.bytes += bytes;
}

std::uint32_t ScaleUpRouting::Accesses(std::uint32_t port,
                                       ScaleUpAccess kind) const {
  return ports_[port].accesses[static_cast<std::size_t>(kind)];
}

}  // namespace socpuppet
