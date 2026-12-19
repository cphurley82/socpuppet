#ifndef SOCPUPPET_CORE_SCALE_UP_SWITCH_LOGIC_H_
#define SOCPUPPET_CORE_SCALE_UP_SWITCH_LOGIC_H_

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <vector>

#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/regs/scale_up_switch.h"

namespace socpuppet {

// The kinds of access a card sends across the link, as the switch counts
// them.
enum class ScaleUpAccess : std::uint8_t { kRead, kWrite, kAtomic };
// How many kinds there are.
inline constexpr std::size_t kScaleUpAccessKinds = 3;

// What socpuppet's 🎭 scale-up switch stand-in is, with no simulator
// attached (docs/models/scale-up-switch.md): how each of its ports' links
// is, what said it was at the far end of each, its routes from accelerator
// ID to port, what each port's card has sent, and the registers the host
// manages it through
// (regs/scale_up_switch.rdl). Its SystemC shell, models/scale_up_switch.h,
// carries the accesses.
class ScaleUpSwitchLogic {
 public:
  // The most ports a switch has: as many as its register map has room
  // for, a word each.
  static constexpr std::uint32_t kMostPorts =
      SCALE_UP_SWITCH_PORT_STATUS_SIZE / sizeof(std::uint32_t);

  // A switch of `ports` ports, 1 to kMostPorts.
  explicit ScaleUpSwitchLogic(std::uint32_t ports) : ports_(ports) {}

  // Reads and writes of the management registers, by the host. Each returns
  // false, and touches nothing, if the access is refused.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in);

  std::uint32_t Ports() const {
    return static_cast<std::uint32_t>(ports_.size());
  }

  // The far end of `port`, which said it is `serial_number`, asks to bring
  // the link up. Returns whether it comes up: not while the host holds the
  // port down.
  bool Train(std::uint32_t port, std::uint32_t serial_number);
  bool Up(std::uint32_t port) const { return ports_.at(port).up; }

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
  void FarEndTookTheLinkDown(std::uint32_t port);

  // Counts an access of `kind`, carrying `bytes` of data, that came in on
  // `port` and that the switch passed on.
  void Count(std::uint32_t port, ScaleUpAccess kind, std::uint32_t bytes);

 private:
  struct Port {
    bool up = false;
    // Whether the link has come up or gone down since the host last
    // cleared the port's CHANGED.
    bool changed = false;
    bool held_down = false;
    std::uint32_t far_end = 0;
    // What its card has sent that the switch passed on: reads, writes and
    // atomics, by ScaleUpAccess, and their bytes. Each wraps at 32 bits.
    std::array<std::uint32_t, kScaleUpAccessKinds> accesses{};
    std::uint32_t bytes = 0;
  };
  // A port's register in one of the per-port arrays, if `offset` is in
  // the array that starts at `first` and the switch has that port.
  std::optional<std::uint32_t> PortAt(std::uint64_t offset,
                                      std::uint64_t first) const;
  // How many accesses of `kind` the switch has passed on from `port`.
  std::uint32_t Accesses(std::uint32_t port, ScaleUpAccess kind) const;

  std::vector<Port> ports_;
  // The route for each accelerator ID: a port's number and VALID, as the
  // ROUTE register has them.
  std::array<std::uint32_t, kScaleUpIds> routes_{};
  std::uint32_t route_id_ = 0;
  bool ready_ = false;
  std::vector<std::uint32_t> taken_down_;
  std::vector<std::uint32_t> let_up_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SCALE_UP_SWITCH_LOGIC_H_
