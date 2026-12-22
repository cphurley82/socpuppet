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
// has a type 1 header (PcieBridgeRegisters). The two headers lay out
// the first 64 bytes differently, and agree on the rest: who made the
// function and what it is at the start, the command and status registers,
// and where the list of capabilities begins.
class PcieConfigurationSpace {
 public:
  // What both kinds of header start with.
  struct Header {
    // Who made the function, and which of their devices it is.
    std::uint16_t vendor_id = 0;
    std::uint16_t device_id = 0;
    // What kind of function it is, as three bytes: class, subclass and
    // programming interface. An NVMe drive is 01, 08, 02.
    std::uint32_t class_code = 0;
    // Which layout the rest of the first 64 bytes has: 0 for an endpoint,
    // 1 for a bridge.
    std::uint8_t header_type = 0;
  };

  explicit PcieConfigurationSpace(const Header& header);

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

  // What kind of function the PCI Express capability says it is.
  enum class PciExpressType : std::uint8_t {
    kEndpoint = 0x0,
    kRootPort = 0x4,
    kUpstreamPort = 0x5,
    kDownstreamPort = 0x6,
  };

  // Gives the function the PCI Express capability, as version 2 of it
  // lays it out, with every register zero and read-only. 🎓 It is how
  // Linux tells a PCI Express function from a conventional PCI one, and
  // where it finds the link's speed and width. Returns the capability's
  // offset, for the caller to fill in what its kind of function says.
  std::size_t AddPciExpressCapability(PciExpressType type);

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
