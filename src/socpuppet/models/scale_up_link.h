#ifndef SOCPUPPET_MODELS_SCALE_UP_LINK_H_
#define SOCPUPPET_MODELS_SCALE_UP_LINK_H_

#include <array>
#include <cstdint>
#include <optional>
#include <span>

#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/models/process_bridge_extensions.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

// What a scale-up link's transactions carry beyond address and bytes
// (docs/models/scale-up-link.md). Each is a TLM extension that a process
// bridge can carry too (ScaleUpLinkExtensions() below), so that a bridge
// may stand where a link is.

// Who an access across the link is from and who it is for, by accelerator
// ID. The card's tensor engine says who it is for; the card's port says
// who it is from.
struct ScaleUpRoute : tlm::tlm_extension<ScaleUpRoute> {
  ScaleUpRoute(std::uint16_t from, std::uint16_t to)
      : source(from), destination(to) {}
  tlm::tlm_extension_base* clone() const override {
    return new ScaleUpRoute(*this);
  }
  void copy_from(const tlm::tlm_extension_base& other) override {
    *this = static_cast<const ScaleUpRoute&>(other);
  }
  std::uint16_t source;
  std::uint16_t destination;
};

// An atomic: a read of one 32-bit word, which the far end answers with the
// word's old value, having written its new one (AfterAtomic) in the same
// go.
struct ScaleUpAtomic : tlm::tlm_extension<ScaleUpAtomic> {
  ScaleUpAtomic(ScaleUpAtomicOperation what, std::uint32_t with,
                std::uint32_t if_it_was)
      : operation(what), operand(with), compare(if_it_was) {}
  tlm::tlm_extension_base* clone() const override {
    return new ScaleUpAtomic(*this);
  }
  void copy_from(const tlm::tlm_extension_base& other) override {
    *this = static_cast<const ScaleUpAtomic&>(other);
  }
  ScaleUpAtomicOperation operation;
  std::uint32_t operand;
  std::uint32_t compare;
};

// What a port and a switch's port say to each other about the link itself.
enum class ScaleUpLinkMessage : std::uint8_t {
  // A card's port asks to bring the link up. It is a read of four bytes,
  // which the switch answers with the number of its port.
  kTrain = 1,
  // The switch has taken the link down, or a card's port has, as its
  // card was reset.
  kDown = 2,
  // The switch has let its port up again: the far end may train the link.
  kUp = 3,
};

struct ScaleUpLinkControl : tlm::tlm_extension<ScaleUpLinkControl> {
  ScaleUpLinkControl(ScaleUpLinkMessage said, std::uint32_t serial)
      : message(said), serial_number(serial) {}
  tlm::tlm_extension_base* clone() const override {
    return new ScaleUpLinkControl(*this);
  }
  void copy_from(const tlm::tlm_extension_base& other) override {
    *this = static_cast<const ScaleUpLinkControl&>(other);
  }
  ScaleUpLinkMessage message;
  // A training port's: what it says it is, the card's serial number.
  std::uint32_t serial_number;
};

// Sends a control message out of `socket`, as a transaction that carries
// it: a `command` of `data`. Returns whether the far end took it. `Socket`
// is an initiator socket, whichever kind.
template <typename Socket>
bool SendControl(Socket& socket, const ScaleUpLinkControl& control,
                 tlm::tlm_command command, std::span<std::uint8_t> data) {
  tlm::tlm_generic_payload transaction;
  SetUpAccess(transaction, command, 0, data);
  ScaleUpLinkControl carried = control;
  transaction.set_extension(&carried);
  sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
  socket->b_transport(transaction, delay);
  transaction.clear_extension(&carried);
  return transaction.is_response_ok();
}

// Tells the far end of `socket` `message`, which is not a training: a write
// of nothing.
template <typename Socket>
void Tell(Socket& socket, ScaleUpLinkMessage message) {
  std::array<std::uint8_t, 4> nothing{};
  SendControl(socket, ScaleUpLinkControl(message, 0), tlm::TLM_WRITE_COMMAND,
              nothing);
}

// Asks the switch at the far end of `socket` to train the link, saying the
// card's `serial_number`: a read, which the switch answers with the number
// of its port. Nothing if it refused.
template <typename Socket>
std::optional<std::uint32_t> AskToTrain(Socket& socket,
                                        std::uint32_t serial_number) {
  std::array<std::uint8_t, 4> port{};
  if (!SendControl(
          socket, ScaleUpLinkControl(ScaleUpLinkMessage::kTrain, serial_number),
          tlm::TLM_READ_COMMAND, port)) {
    return std::nullopt;
  }
  return LoadLittleEndian<std::uint32_t>(port);
}

// How an access across the link went (ScaleUpOutcome) is its TLM response
// status. A refusal crosses as a status of its own, since that is all a
// process bridge carries back: a peer's window refuses as an address
// error, a switch with no route as a command error, and a link that is
// down as a generic error, which is also what a bridge whose far end has
// gone answers.

inline tlm::tlm_response_status StatusOf(ScaleUpOutcome outcome) {
  switch (outcome) {
    case ScaleUpOutcome::kDone:
      return tlm::TLM_OK_RESPONSE;
    case ScaleUpOutcome::kOutsideWindow:
      return tlm::TLM_ADDRESS_ERROR_RESPONSE;
    case ScaleUpOutcome::kNoRoute:
      return tlm::TLM_COMMAND_ERROR_RESPONSE;
    case ScaleUpOutcome::kLinkDown:
      return tlm::TLM_GENERIC_ERROR_RESPONSE;
  }
  return tlm::TLM_GENERIC_ERROR_RESPONSE;
}

inline ScaleUpOutcome OutcomeOf(tlm::tlm_response_status status) {
  switch (status) {
    case tlm::TLM_OK_RESPONSE:
      return ScaleUpOutcome::kDone;
    case tlm::TLM_ADDRESS_ERROR_RESPONSE:
      return ScaleUpOutcome::kOutsideWindow;
    case tlm::TLM_COMMAND_ERROR_RESPONSE:
      return ScaleUpOutcome::kNoRoute;
    default:
      return ScaleUpOutcome::kLinkDown;
  }
}

// The link's extensions, for a process bridge in its place.
inline ProcessBridgeExtensions ScaleUpLinkExtensions() {
  ProcessBridgeExtensions extensions;
  extensions.Carry<ScaleUpRoute>(
      4,
      [](const ScaleUpRoute& route, std::span<std::uint8_t> bytes) {
        StoreLittleEndian(route.source, bytes.first(2));
        StoreLittleEndian(route.destination, bytes.subspan(2));
      },
      [](std::span<const std::uint8_t> bytes) {
        return ScaleUpRoute(LoadLittleEndian<std::uint16_t>(bytes.first(2)),
                            LoadLittleEndian<std::uint16_t>(bytes.subspan(2)));
      });
  extensions.Carry<ScaleUpAtomic>(
      9,
      [](const ScaleUpAtomic& atomic, std::span<std::uint8_t> bytes) {
        bytes[0] = static_cast<std::uint8_t>(atomic.operation);
        StoreLittleEndian(atomic.operand, bytes.subspan(1, 4));
        StoreLittleEndian(atomic.compare, bytes.subspan(5));
      },
      [](std::span<const std::uint8_t> bytes) {
        return ScaleUpAtomic(
            static_cast<ScaleUpAtomicOperation>(bytes[0]),
            LoadLittleEndian<std::uint32_t>(bytes.subspan(1, 4)),
            LoadLittleEndian<std::uint32_t>(bytes.subspan(5)));
      });
  extensions.Carry<ScaleUpLinkControl>(
      5,
      [](const ScaleUpLinkControl& control, std::span<std::uint8_t> bytes) {
        bytes[0] = static_cast<std::uint8_t>(control.message);
        StoreLittleEndian(control.serial_number, bytes.subspan(1));
      },
      [](std::span<const std::uint8_t> bytes) {
        return ScaleUpLinkControl(
            static_cast<ScaleUpLinkMessage>(bytes[0]),
            LoadLittleEndian<std::uint32_t>(bytes.subspan(1)));
      });
  return extensions;
}

// The other cards' memory behind a device's initiator socket that leads to
// its card's scale-up port, as the device's logic reaches it: each access
// is one blocking transaction, with a ScaleUpRoute that names the peer, and
// a ScaleUpAtomic if it is one.
template <typename Socket>
class SocketPeers final : public PeerMemory {
 public:
  explicit SocketPeers(Socket& socket) : socket_(socket) {}

  ScaleUpOutcome Read(std::uint16_t peer, std::uint64_t address,
                      std::span<std::uint8_t> out) override {
    return Send(tlm::TLM_READ_COMMAND, peer, address, out, nullptr);
  }
  ScaleUpOutcome Write(std::uint16_t peer, std::uint64_t address,
                       std::span<const std::uint8_t> in) override {
    return Send(tlm::TLM_WRITE_COMMAND, peer, address, WriteData(in), nullptr);
  }
  ScaleUpOutcome Atomic(std::uint16_t peer, std::uint64_t address,
                        ScaleUpAtomicOperation operation, std::uint32_t operand,
                        std::uint32_t compare, std::uint32_t& old) override {
    ScaleUpAtomic atomic(operation, operand, compare);
    std::array<std::uint8_t, 4> was{};
    const ScaleUpOutcome outcome =
        Send(tlm::TLM_READ_COMMAND, peer, address, was, &atomic);
    old = LoadLittleEndian<std::uint32_t>(was);
    return outcome;
  }

 private:
  ScaleUpOutcome Send(tlm::tlm_command command, std::uint16_t peer,
                      std::uint64_t address, std::span<std::uint8_t> data,
                      ScaleUpAtomic* atomic) {
    tlm::tlm_generic_payload transaction;
    SetUpAccess(transaction, command, address, data);
    // The card's port says who it is from.
    ScaleUpRoute route(0, peer);
    transaction.set_extension(&route);
    if (atomic != nullptr) transaction.set_extension(atomic);
    sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
    socket_->b_transport(transaction, delay);
    transaction.clear_extension(&route);
    if (atomic != nullptr) transaction.clear_extension(atomic);
    return OutcomeOf(transaction.get_response_status());
  }

  Socket& socket_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_SCALE_UP_LINK_H_
