#ifndef SOCPUPPET_CORE_PCIE_CONFIGURATION_SPACE_H_
#define SOCPUPPET_CORE_PCIE_CONFIGURATION_SPACE_H_

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>

#include "socpuppet/core/little_endian.h"

namespace socpuppet {

// The 4 KiB of configuration space every PCIe function has, with no
// simulator attached: the bytes, which of their bits the host may change,
// and the list of capabilities.
//
// 🎓 Two kinds of function share it. An endpoint, such as a drive, has a
// type 0 header (PcieEndpointRegisters); a bridge, such as a root port,
// has a type 1 header (PcieRootPortRegisters). The two headers lay out
// the first 64 bytes differently, and agree on the rest: who made the
// function and what it is at the start, the command and status registers,
// and where the list of capabilities begins.
class PcieConfigurationSpace {
 public:
  // Reads from configuration space. Whatever is past its end reads as
  // zeros.
  void Read(std::uint64_t offset, std::span<std::uint8_t> out) const;

  // Writes to configuration space. Only the bits the host is allowed to
  // change take the new value, and a write past the end changes nothing.
  void Write(std::uint64_t offset, std::span<const std::uint8_t> in);

  // Stores a little-endian value, whatever the host may change.
  template <typename Value>
  void Store(std::size_t offset, Value value) {
    StoreLittleEndian(value, std::span{bytes_}.subspan(offset));
  }

  template <typename Value>
  Value Load(std::size_t offset) const {
    return LoadLittleEndian<Value>(std::span{bytes_}.subspan(offset));
  }

  // Marks the bits of a register that a write from the host changes.
  template <typename Value>
  void LetTheHostWrite(std::size_t offset, Value bits) {
    StoreLittleEndian(bits, std::span{writable_}.subspan(offset));
  }

  // Gives the function one more capability, which the host finds at the
  // end of the list. 🎓 Features beyond the basics are capabilities, in a
  // linked list that a host walks: a status bit says there is one, a
  // register says where the first is, and each starts with its identifier
  // and the offset of the next.
  //
  // `registers` is what follows that two-byte header. The host can read it
  // and cannot change it, unless told otherwise with LetTheHostWrite().
  // Returns the capability's offset in configuration space.
  std::size_t AddCapability(std::uint8_t identifier,
                            std::span<const std::uint8_t> registers);

 private:
  std::array<std::uint8_t, 0x1000> bytes_{};
  // Which bits of configuration space the host can change. The rest are
  // read-only.
  std::array<std::uint8_t, 0x1000> writable_{};
  // Where the last capability in the list is, and where the next one
  // would go. They start straight after the standard part of
  // configuration space.
  std::size_t last_capability_ = 0;
  std::size_t next_capability_ = 0x40;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PCIE_CONFIGURATION_SPACE_H_
