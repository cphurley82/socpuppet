#ifndef TESTS_CPP_SUPPORT_SCALE_UP_CARD_H_
#define TESTS_CPP_SUPPORT_SCALE_UP_CARD_H_

#include <array>
#include <cstdint>
#include <span>

#include <systemc>
#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/regs/scale_up_port.h"
#include "tests/cpp/support/bus_driver.h"

// A card on a scale-up link as the link's contracts have it: a bus driver in
// the place of its CPU and its tensor engine, with its memory, its port and
// its peers each at a place on its bus. These are where, and what such a
// driver does as the card's firmware and as its engine.

namespace scale_up_contract {

using socpuppet::ScaleUpOutcome;

inline constexpr std::uint64_t kMemoryBase = 0x0;
inline constexpr std::uint64_t kMemorySize = 0x1000;
inline constexpr std::uint64_t kPortBase = 0x1000'0000;
inline constexpr std::uint64_t kPeers = 0x2000'0000;
inline constexpr std::uint64_t kPeersSize = 0x1000'0000;
// Each card's window: a piece in the middle of its memory, so that an
// access that lands from the wrong base finds the wrong bytes.
inline constexpr std::uint32_t kWindowBase = 0x400;
inline constexpr std::uint32_t kWindowLength = 0x100;

// How long a driver waits between looks at a register it is waiting on.
inline sc_core::sc_time AMoment() { return {100, sc_core::SC_NS}; }

// Waits, a moment at a time, until `flag` is set: by another driver's
// script, which runs while this one waits. 💡 A function, and not a loop in
// each script, because clang-tidy takes `while (!flag) bus.WaitFor(...)` in
// a lambda that captured `flag` by reference for a loop that nothing ends
// (docs/upstream.md).
inline void WaitUntil(BusDriver& bus, const bool& flag) {
  while (!flag) bus.WaitFor(AMoment());
}

// Accesses to a peer, as a card's tensor engine makes them.
inline ScaleUpOutcome PeerRead(BusDriver& bus, std::uint16_t peer,
                               std::uint64_t address,
                               std::span<std::uint8_t> data) {
  socpuppet::ScaleUpRoute route(0, peer);
  return socpuppet::OutcomeOf(bus.ReadShaped(
      kPeers + address, data,
      [&](tlm::tlm_generic_payload& access) { access.set_extension(&route); }));
}

inline ScaleUpOutcome PeerWrite(BusDriver& bus, std::uint16_t peer,
                                std::uint64_t address,
                                std::span<const std::uint8_t> data) {
  socpuppet::ScaleUpRoute route(0, peer);
  return socpuppet::OutcomeOf(bus.WriteShaped(
      kPeers + address, data,
      [&](tlm::tlm_generic_payload& access) { access.set_extension(&route); }));
}

// An atomic on the word at `address` of `peer`'s window. Gives how it went,
// and puts the word's old value in `old`.
inline ScaleUpOutcome PeerAtomic(BusDriver& bus, std::uint16_t peer,
                                 std::uint64_t address,
                                 socpuppet::ScaleUpAtomicOperation operation,
                                 std::uint32_t operand, std::uint32_t compare,
                                 std::uint32_t& old) {
  socpuppet::ScaleUpRoute route(0, peer);
  socpuppet::ScaleUpAtomic atomic(operation, operand, compare);
  std::array<std::uint8_t, 4> was{};
  const ScaleUpOutcome outcome = socpuppet::OutcomeOf(bus.ReadShaped(
      kPeers + address, was, [&](tlm::tlm_generic_payload& access) {
        access.set_extension(&route);
        access.set_extension(&atomic);
      }));
  old = socpuppet::LoadLittleEndian<std::uint32_t>(was);
  return outcome;
}

// The firmware's part: brings the card's link up, and returns once
// training is over, up or not.
inline void TrainTheLink(BusDriver& bus, std::uint32_t serial) {
  bus.Write32(kPortBase + SCALE_UP_PORT_SERIAL_NUMBER, serial);
  bus.Write32(kPortBase + SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  while ((bus.Read32(kPortBase + SCALE_UP_PORT_STATUS) &
          SCALE_UP_PORT_STATUS_CHANGED) == 0) {
    bus.WaitFor(AMoment());
  }
}

inline bool LinkIsUp(BusDriver& bus) {
  return (bus.Read32(kPortBase + SCALE_UP_PORT_STATUS) &
          SCALE_UP_PORT_STATUS_UP) != 0;
}

// The rest of a card's bringing up, as the host's request has its
// firmware do it: its ID, and its window.
inline void TakeIdAndOpenTheWindow(BusDriver& bus, std::uint16_t id) {
  bus.Write32(kPortBase + SCALE_UP_PORT_ACCELERATOR_ID,
              id | SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED);
  bus.Write32(kPortBase + SCALE_UP_PORT_WINDOW_BASE, kMemoryBase + kWindowBase);
  bus.Write32(kPortBase + SCALE_UP_PORT_WINDOW_LENGTH, kWindowLength);
  bus.Write32(kPortBase + SCALE_UP_PORT_WINDOW_CONTROL,
              SCALE_UP_PORT_WINDOW_CONTROL_ENABLED);
}

}  // namespace scale_up_contract

#endif  // TESTS_CPP_SUPPORT_SCALE_UP_CARD_H_
