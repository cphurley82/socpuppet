#include "socpuppet/core/scale_up_forwarder_logic.h"

#include <optional>
#include <vector>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/scale_up_switch.h"

namespace socpuppet {

namespace {

// ScaleUpRouting reads and writes the bits as the switch's map has them, so
// this map has them in the same places.
static_assert(SCALE_UP_FORWARDER_READY_READY == SCALE_UP_SWITCH_READY_READY);
static_assert(SCALE_UP_FORWARDER_PORT_STATUS_UP ==
              SCALE_UP_SWITCH_PORT_STATUS_UP);
static_assert(SCALE_UP_FORWARDER_PORT_STATUS_CHANGED ==
              SCALE_UP_SWITCH_PORT_STATUS_CHANGED);
static_assert(SCALE_UP_FORWARDER_PORT_CONTROL_DOWN ==
              SCALE_UP_SWITCH_PORT_CONTROL_DOWN);
static_assert(SCALE_UP_FORWARDER_ROUTE_ID_ID_MASK ==
              SCALE_UP_SWITCH_ROUTE_ID_ID_MASK);
static_assert(SCALE_UP_FORWARDER_ROUTE_PORT_MASK ==
              SCALE_UP_SWITCH_ROUTE_PORT_MASK);
static_assert(SCALE_UP_FORWARDER_ROUTE_VALID == SCALE_UP_SWITCH_ROUTE_VALID);

std::uint32_t ReasonOf(ScaleUpOutcome outcome) {
  switch (outcome) {
    case ScaleUpOutcome::kDone:
      return SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NONE;
    case ScaleUpOutcome::kOutsideWindow:
      return SCALE_UP_FORWARDER_PORT_REFUSED_REASON_OUTSIDE_WINDOW;
    case ScaleUpOutcome::kNoRoute:
      return SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NO_ROUTE;
    case ScaleUpOutcome::kLinkDown:
      return SCALE_UP_FORWARDER_PORT_REFUSED_REASON_LINK_DOWN;
  }
  return SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NONE;
}

}  // namespace

bool ScaleUpForwarderLogic::ReadRegister(std::uint64_t offset,
                                         std::span<std::uint8_t> out) const {
  if (out.size() != sizeof(std::uint32_t)) return false;
  std::optional<std::uint32_t> value = ScaleUpRouting::ReadRegister(offset);
  if (const auto refused = PortAt(offset, SCALE_UP_FORWARDER_PORT_REFUSED)) {
    value = refused_[*refused];
  } else if (const auto accesses =
                 PortAt(offset, SCALE_UP_FORWARDER_PORT_FORWARDED)) {
    value = forwarded_[*accesses].accesses;
  } else if (const auto bytes =
                 PortAt(offset, SCALE_UP_FORWARDER_PORT_FORWARDED_BYTES)) {
    value = forwarded_[*bytes].bytes;
  }
  if (!value) return false;
  StoreLittleEndian(*value, out);
  return true;
}

bool ScaleUpForwarderLogic::WriteRegister(std::uint64_t offset,
                                          std::span<const std::uint8_t> in) {
  return in.size() == sizeof(std::uint32_t) &&
         ScaleUpRouting::WriteRegister(offset,
                                       LoadLittleEndian<std::uint32_t>(in));
}

void ScaleUpForwarderLogic::CardAsksToTrain(std::uint32_t serial_number) {
  card_has_asked_ = true;
  serial_number_ = serial_number;
  training_asked_.assign(Ports(), true);
}

bool ScaleUpForwarderLogic::TakeTrainingAsked(std::uint32_t port) {
  const bool asked = training_asked_[port];
  training_asked_[port] = false;
  return asked;
}

bool ScaleUpForwarderLogic::StartAsking(std::uint32_t port) {
  asking_[port] = card_has_asked_ && !Up(port) && !HeldDown(port);
  return asking_[port];
}

bool ScaleUpForwarderLogic::FarEndSaidYes(std::uint32_t port,
                                          std::uint32_t serial_number) {
  const bool still_asking = asking_[port];
  asking_[port] = false;
  // The far end may have asked too, and been answered first.
  if (Up(port)) return true;
  if (still_asking && Train(port, serial_number)) return true;
  training_asked_[port] = true;
  return false;
}

void ScaleUpForwarderLogic::FarEndTookTheLinkDown(std::uint32_t port) {
  asking_[port] = false;
  ScaleUpRouting::FarEndTookTheLinkDown(port);
}

std::vector<std::uint32_t> ScaleUpForwarderLogic::Reset() {
  std::vector<std::uint32_t> were_up;
  for (std::uint32_t port = kOwnPort + 1; port < Ports(); ++port) {
    if (Up(port)) were_up.push_back(port);
  }
  *this = ScaleUpForwarderLogic(Ports());
  return were_up;
}

ScaleUpForwarderLogic::Way ScaleUpForwarderLogic::WayFor(
    std::uint32_t from, std::uint32_t id, std::uint8_t forwards) const {
  if (!Up(from)) return {.outcome = ScaleUpOutcome::kLinkDown, .port = from};
  const std::optional<std::uint32_t> to = RouteTo(id);
  if (!to) return {.outcome = ScaleUpOutcome::kNoRoute, .port = 0};
  // A route that leads back the way the access came, or round, is none.
  if (Forwards(from, *to) && (*to == from || forwards >= kMostForwards)) {
    return {.outcome = ScaleUpOutcome::kNoRoute, .port = *to};
  }
  if (!Up(*to)) return {.outcome = ScaleUpOutcome::kLinkDown, .port = *to};
  return {.outcome = ScaleUpOutcome::kDone, .port = *to};
}

void ScaleUpForwarderLogic::CountSent(std::uint32_t from, std::uint32_t to,
                                      ScaleUpAccess kind, std::uint32_t bytes) {
  Count(to, kind, bytes);
  if (!Forwards(from, to)) return;
  ++forwarded_[to].accesses;
  forwarded_[to].bytes += bytes;
}

void ScaleUpForwarderLogic::NoteRefusal(std::uint32_t from, std::uint32_t id,
                                        std::uint32_t port, ScaleUpOutcome why,
                                        Where where) {
  refused_[from] =
      (id & SCALE_UP_FORWARDER_PORT_REFUSED_ID_MASK) |
      (port << SCALE_UP_FORWARDER_PORT_REFUSED_PORT_SHIFT) |
      (ReasonOf(why) << SCALE_UP_FORWARDER_PORT_REFUSED_REASON_SHIFT) |
      (where == Where::kBeyond ? SCALE_UP_FORWARDER_PORT_REFUSED_BEYOND : 0U);
}

}  // namespace socpuppet
