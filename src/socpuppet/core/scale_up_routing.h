#ifndef SOCPUPPET_CORE_SCALE_UP_ROUTING_H_
#define SOCPUPPET_CORE_SCALE_UP_ROUTING_H_

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <vector>

#include "socpuppet/core/interrupt_requests.h"
#include "socpuppet/core/scale_up_link.h"

namespace socpuppet {

// The kinds of access a card sends across the link, as a block that routes
// them counts them.
enum class ScaleUpAccess : std::uint8_t { kRead, kWrite, kAtomic };
// How many kinds there are.
inline constexpr std::size_t kScaleUpAccessKinds = 3;

// What a block that routes scale-up accesses among several ports knows, with no
// simulator attached: how each port's link is, what said it was at the far end
// of each, which port each accelerator ID leaves by, and what each port has
// carried; the host's mark that the fabric is ready; and the registers the host
// reads and writes it all through. Two blocks do: 🎭 the switch
// (core/scale_up_switch_logic.h) and a card's forwarder
// (core/scale_up_forwarder_logic.h). Each has its registers where its own map
// says.
//
// It asks for the host's attention, on its one vector, while the link of a
// port whose interrupt the host has enabled has changed.
class ScaleUpRouting : public InterruptRequests {
 public:
  bool Interrupting(std::size_t vector) const override;
  bool Quieted() const override { return quieted_; }
  void Rearm() override { quieted_ = false; }

  // The far end of `port`, which said it is `serial_number`, asks to bring
  // the link up. Returns whether it comes up: not while the host holds the
  // port down.
  bool Train(std::uint32_t port, std::uint32_t serial_number);
  bool Up(std::uint32_t port) const { return ports_.at(port).up; }

  std::uint32_t Ports() const {
    return static_cast<std::uint32_t>(ports_.size());
  }

  // Which port an access for accelerator ID `id` goes out of, if it has a
  // route.
  std::optional<std::uint32_t> RouteTo(std::uint32_t id) const;

  // The ports the host has taken down since this was last asked, whose far
  // ends are to be told.
  std::vector<std::uint32_t> TakeTakenDown();
  // The ports the host has let up again since this was last asked, whose
  // far ends are to be told that they may train.
  std::vector<std::uint32_t> TakeLetUp();
  // The far end of `port` has taken its link down: its card was reset.
  // Virtual, because a block that knows more of a port than this does has
  // more to forget.
  virtual void FarEndTookTheLinkDown(std::uint32_t port);

  // Counts an access of `kind`, carrying `bytes` of data, against `port`.
  void Count(std::uint32_t port, ScaleUpAccess kind, std::uint32_t bytes);

 protected:
  // Where a block's register map has the registers this answers, as offsets:
  // the mark that the fabric is ready, the two of the route table, which
  // ports interrupt, and the first of each per-port array, which have a word
  // for each of `most_ports` ports.
  struct Layout {
    std::uint32_t most_ports;
    std::uint64_t ports;
    std::uint64_t ready;
    std::uint64_t route_id;
    std::uint64_t route;
    std::uint64_t interrupt_enable;
    std::uint64_t port_status;
    std::uint64_t port_far_end;
    std::uint64_t port_control;
    std::uint64_t port_reads;
    std::uint64_t port_writes;
    std::uint64_t port_atomics;
    std::uint64_t port_bytes;
  };

  // `layout` outlives this. `ports` is 1 to its most.
  ScaleUpRouting(const Layout& layout, std::uint32_t ports)
      : layout_(&layout), ports_(ports) {}

  // Reads and writes of those registers, by the host. Each returns nothing,
  // or false, and touches nothing, if the access is refused.
  std::optional<std::uint32_t> ReadRegister(std::uint64_t offset) const;
  bool WriteRegister(std::uint64_t offset, std::uint32_t value);

  // Which port's register `offset` is, if it is in the per-port array that
  // starts at `first` and the block has that port.
  std::optional<std::uint32_t> PortAt(std::uint64_t offset,
                                      std::uint64_t first) const;

  bool HeldDown(std::uint32_t port) const { return ports_.at(port).held_down; }

 private:
  struct Port {
    bool up = false;
    // Whether the link has come up or gone down since the host last
    // cleared the port's CHANGED.
    bool changed = false;
    bool held_down = false;
    std::uint32_t far_end = 0;
    // What was counted against it: reads, writes and atomics, by
    // ScaleUpAccess, and their bytes. Each wraps at 32 bits.
    std::array<std::uint32_t, kScaleUpAccessKinds> accesses{};
    std::uint32_t bytes = 0;
  };

  // What the host writes to `port`'s control register: hold it down, or let
  // it up.
  void Control(std::uint32_t port, bool hold_down);
  std::uint32_t Accesses(std::uint32_t port, ScaleUpAccess kind) const;

  const Layout* layout_;
  std::vector<Port> ports_;
  // The host's mark that the fabric is ready, which changes nothing here.
  bool ready_ = false;
  // The route for each accelerator ID: a port's number and VALID, as the
  // ROUTE register has them.
  std::array<std::uint32_t, kScaleUpIds> routes_{};
  std::uint32_t route_id_ = 0;
  // Which ports' links interrupt the host as they change, a bit each.
  std::uint32_t interrupt_enable_ = 0;
  // Whether the host has cleared a change, or written which ports interrupt,
  // since the last Rearm().
  bool quieted_ = false;
  std::vector<std::uint32_t> taken_down_;
  std::vector<std::uint32_t> let_up_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SCALE_UP_ROUTING_H_
