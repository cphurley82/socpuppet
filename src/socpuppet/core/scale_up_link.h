#ifndef SOCPUPPET_CORE_SCALE_UP_LINK_H_
#define SOCPUPPET_CORE_SCALE_UP_LINK_H_

#include <cstdint>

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

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_SCALE_UP_LINK_H_
