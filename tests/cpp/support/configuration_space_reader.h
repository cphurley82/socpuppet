#ifndef TESTS_CPP_SUPPORT_CONFIGURATION_SPACE_READER_H_
#define TESTS_CPP_SUPPORT_CONFIGURATION_SPACE_READER_H_

#include <array>
#include <cstddef>
#include <cstdint>
#include <vector>

#include "socpuppet/core/little_endian.h"

// How a host reads and writes a PCIe function's configuration space, for
// the tests of a function's registers with no simulator: an endpoint's
// (PcieEndpointRegisters) or a root port's (PcieRootPortRegisters).

// Reads a little-endian value at `offset`.
template <typename Value, typename Registers>
Value ReadConfiguration(const Registers& registers, std::uint64_t offset) {
  std::array<std::uint8_t, sizeof(Value)> bytes{};
  registers.ReadConfiguration(offset, bytes);
  return socpuppet::LoadLittleEndian<Value>(bytes);
}

// Writes a little-endian value at `offset`.
template <typename Value, typename Registers>
void WriteConfiguration(Registers& registers, std::uint64_t offset,
                        Value value) {
  std::array<std::uint8_t, sizeof(Value)> bytes{};
  socpuppet::StoreLittleEndian(value, bytes);
  registers.WriteConfiguration(offset, bytes);
}

// Walks the list of capabilities as a host does, and returns their
// identifiers in the order it meets them. The list starts at the offset in
// the register at 0x34, and each capability begins with its identifier
// and the offset of the next, which is zero after the last.
template <typename Registers>
std::vector<std::uint8_t> CapabilitiesOf(const Registers& registers) {
  constexpr std::uint64_t kFirstCapability = 0x34;
  // More than fit in configuration space: a list that loops ends here.
  constexpr std::size_t kTooMany = 64;
  std::vector<std::uint8_t> identifiers;
  std::array<std::uint8_t, 1> next{};
  registers.ReadConfiguration(kFirstCapability, next);
  while (next[0] != 0 && identifiers.size() < kTooMany) {
    std::array<std::uint8_t, 2> header{};
    registers.ReadConfiguration(next[0], header);
    identifiers.push_back(header[0]);
    next[0] = header[1];
  }
  return identifiers;
}

#endif  // TESTS_CPP_SUPPORT_CONFIGURATION_SPACE_READER_H_
