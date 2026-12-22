#ifndef SOCPUPPET_CORE_SCALE_UP_LINK_H_
#define SOCPUPPET_CORE_SCALE_UP_LINK_H_

#include <cstdint>
#include <span>

namespace socpuppet {

// What every end of a scale-up link agrees on, ports and switch alike
// (docs/models/scale-up-link.md), with no simulator attached.

// How many accelerator IDs a scale-up fabric has: ten bits' worth, as
// UALink's public white paper gives its accelerators.
inline constexpr std::uint32_t kScaleUpIds = 1U << 10U;

// The atomics a card may ask of a word in a peer's memory, each done at
// the far end in one go: the word's old value is answered, and its new one
// written, with nothing between the two.
enum class ScaleUpAtomicOperation : std::uint8_t {
  // The word becomes itself plus `operand`, wrapping at 32 bits.
  kAdd = 1,
  // The word becomes `operand` if it was `compare`, and is left alone if
  // not.
  kCompareAndSwap = 2,
};

// What a word whose value was `old` becomes after `operation`.
constexpr std::uint32_t AfterAtomic(ScaleUpAtomicOperation operation,
                                    std::uint32_t old, std::uint32_t operand,
                                    std::uint32_t compare) {
  switch (operation) {
    case ScaleUpAtomicOperation::kAdd:
      return old + operand;
    case ScaleUpAtomicOperation::kCompareAndSwap:
      return old == compare ? operand : old;
  }
  return old;
}

// How an access across the link went: done, or refused, and by what.
enum class ScaleUpOutcome {
  kDone,
  // The peer's port: the access reached outside the window it opened.
  kOutsideWindow,
  // The switch, or a forwarder on the way, has no route to the peer, or one
  // that leads back or round; or this card has no ID yet.
  kNoRoute,
  // A link on the way is down.
  kLinkDown,
};

// The memory of the other cards on the link, as a device that reaches it
// through its card's port sees it: by a peer's accelerator ID and an
// address counted from the start of that peer's window. A device's logic
// is handed one, as it is a MemoryPort for its own card's memory.
class PeerMemory {
 public:
  virtual ~PeerMemory() = default;
  virtual ScaleUpOutcome Read(std::uint16_t peer, std::uint64_t address,
                              std::span<std::uint8_t> out) = 0;
  virtual ScaleUpOutcome Write(std::uint16_t peer, std::uint64_t address,
                               std::span<const std::uint8_t> in) = 0;
  // `operation` on the 32-bit word at `address`, done at the peer in one
  // go. `old` is the word's value before, if it was done.
  virtual ScaleUpOutcome Atomic(std::uint16_t peer, std::uint64_t address,
                                ScaleUpAtomicOperation operation,
                                std::uint32_t operand, std::uint32_t compare,
                                std::uint32_t& old) = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SCALE_UP_LINK_H_
