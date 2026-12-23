#ifndef SOCPUPPET_CORE_SCALE_UP_FORWARDER_LOGIC_H_
#define SOCPUPPET_CORE_SCALE_UP_FORWARDER_LOGIC_H_

#include <cstdint>
#include <span>
#include <vector>

#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/core/scale_up_routing.h"
#include "socpuppet/regs/scale_up_forwarder.h"

namespace socpuppet {

// What an accelerator card's scale-up forwarder is, with no simulator
// attached (docs/models/scale-up-forwarder.md): the ports, the routes and
// the counters every block that routes has (ScaleUpRouting), each access
// counted against the port it leaves by; which links are to be trained; and
// what was refused, and where. All of it is behind the registers the host
// reaches through the card's PCIe function (regs/scale_up_forwarder.rdl).
// Its SystemC shell, models/scale_up_forwarder.h, carries the accesses.
//
// Port 0 is the card's own scale-up port, and each other a neighbour's.
class ScaleUpForwarderLogic : public ScaleUpRouting {
 public:
  static constexpr std::uint32_t kOwnPort = 0;
  // The most ports a forwarder has, its card's own among them: as many as
  // its register map has room for, a word each.
  static constexpr std::uint32_t kMostPorts =
      SCALE_UP_FORWARDER_PORT_STATUS_SIZE / sizeof(std::uint32_t);
  // How many cards may forward one access. A way in a grid of rows and
  // columns has one card in the middle, and a detour a few; tables that go
  // round would have it forwarded for ever.
  static constexpr std::uint8_t kMostForwards = 8;

  // A forwarder of `ports` ports, 2 to kMostPorts.
  explicit ScaleUpForwarderLogic(std::uint32_t ports)
      : ScaleUpRouting(kLayout, ports),
        training_asked_(ports),
        asking_(ports),
        refused_(ports),
        forwarded_(ports) {}

  // Reads and writes of the registers, by the host. Each returns false, and
  // touches nothing, if the access is refused.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in);

  // The card has been reset: the forwarder is as at power-on. Returns the
  // neighbours' ports that were up, whose far ends are to be told. The
  // card's own port is reset with it, and needs no telling.
  std::vector<std::uint32_t> Reset();

  // ---- Training the neighbours' links.

  // The card's firmware has asked its own port to train, saying the card's
  // `serial_number`: every neighbour's link is to be trained with it.
  void CardAsksToTrain(std::uint32_t serial_number);
  // Whether the card's firmware has asked, since the reset: until it has,
  // no neighbour's link comes up.
  bool CardHasAsked() const { return card_has_asked_; }
  std::uint32_t SerialNumber() const { return serial_number_; }
  // The far end of `port` has let it up again.
  void FarEndIsReady(std::uint32_t port) { training_asked_[port] = true; }
  // Whether `port` has been asked to train since this was last asked.
  bool TakeTrainingAsked(std::uint32_t port);
  // Whether the far end of `port` is to be asked to bring the link up: not
  // if it is up, or held down, or the card's firmware has not asked. If so,
  // it is being asked from now on, which may take a while.
  bool StartAsking(std::uint32_t port);
  // The far end of `port`, asked, said yes, and that it is `serial_number`.
  // Returns whether the link is up at this end too. It is not if meanwhile
  // the host held the port down, the card was reset or the far end took the
  // link down: the far end is then to be told that it is down, and the port
  // is to be trained again.
  bool FarEndSaidYes(std::uint32_t port, std::uint32_t serial_number);
  void FarEndTookTheLinkDown(std::uint32_t port) override;

  // ---- Forwarding.

  // Where an access goes: out of `port`, if the outcome is kDone. Otherwise
  // it is refused here, and `port` is what its route names, or 0 if it has
  // none; or the port it came in by, if that is the one whose link is down.
  struct Way {
    ScaleUpOutcome outcome;
    std::uint32_t port;
  };
  // Where an access that came in by `from` for accelerator ID `id`, and has
  // been forwarded `forwards` times so far, goes.
  Way WayFor(std::uint32_t from, std::uint32_t id, std::uint8_t forwards) const;

  // Whether an access from port `from` to port `to` is forwarded: another
  // card's, for another.
  static bool Forwards(std::uint32_t from, std::uint32_t to) {
    return from != kOwnPort && to != kOwnPort;
  }

  // Counts an access of `kind`, carrying `bytes` of data, that came in by
  // `from` and leaves by `to`.
  void CountSent(std::uint32_t from, std::uint32_t to, ScaleUpAccess kind,
                 std::uint32_t bytes);

  // Where an access was refused: by this forwarder, or further on.
  enum class Where : std::uint8_t { kHere, kBeyond };
  // Notes that an access for `id` that came in by `from`, and was to leave by
  // `port`, was refused, and why.
  void NoteRefusal(std::uint32_t from, std::uint32_t id, std::uint32_t port,
                   ScaleUpOutcome why, Where where);

 private:
  // CountSent() is what counts: it counts what was forwarded too.
  using ScaleUpRouting::Count;

  static constexpr Layout kLayout{
      .most_ports = kMostPorts,
      .ports = SCALE_UP_FORWARDER_PORTS,
      .ready = SCALE_UP_FORWARDER_READY,
      .route_id = SCALE_UP_FORWARDER_ROUTE_ID,
      .route = SCALE_UP_FORWARDER_ROUTE,
      .interrupt_enable = SCALE_UP_FORWARDER_INTERRUPT_ENABLE,
      .port_status = SCALE_UP_FORWARDER_PORT_STATUS,
      .port_far_end = SCALE_UP_FORWARDER_PORT_FAR_END,
      .port_control = SCALE_UP_FORWARDER_PORT_CONTROL,
      .port_reads = SCALE_UP_FORWARDER_PORT_READS,
      .port_writes = SCALE_UP_FORWARDER_PORT_WRITES,
      .port_atomics = SCALE_UP_FORWARDER_PORT_ATOMICS,
      .port_bytes = SCALE_UP_FORWARDER_PORT_BYTES,
  };

  // What of a port's traffic was forwarded. Each wraps at 32 bits.
  struct Forwarded {
    std::uint32_t accesses = 0;
    std::uint32_t bytes = 0;
  };

  bool card_has_asked_ = false;
  std::uint32_t serial_number_ = 0;
  std::vector<bool> training_asked_;
  // Whether each port's far end is being asked to bring its link up, and
  // nothing has happened since that makes its yes out of date.
  std::vector<bool> asking_;
  // Each port's PORT_REFUSED, as the register has it.
  std::vector<std::uint32_t> refused_;
  std::vector<Forwarded> forwarded_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SCALE_UP_FORWARDER_LOGIC_H_
