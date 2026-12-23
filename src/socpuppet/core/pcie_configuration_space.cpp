#include "socpuppet/core/pcie_configuration_space.h"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <span>
#include <stdexcept>

namespace socpuppet {

namespace {

// Offsets in configuration space that both kinds of header share.
constexpr std::size_t kVendorId = 0x00;
constexpr std::size_t kDeviceId = 0x02;
constexpr std::size_t kStatus = 0x06;
constexpr std::uint16_t kHasCapabilities = 1U << 4U;
constexpr std::size_t kRevisionAndClass = 0x08;
constexpr std::size_t kHeaderType = 0x0E;
constexpr std::size_t kFirstCapability = 0x34;
// Capabilities end before the extended part of configuration space, which
// is laid out differently.
constexpr std::size_t kEndOfCapabilities = 0x100;
// A capability starts with its identifier and the offset of the next.
constexpr std::size_t kCapabilityHeader = 2;
constexpr std::size_t kNextCapability = 1;

}  // namespace

PcieConfigurationSpace::PcieConfigurationSpace(const Header& header) {
  Store(kVendorId, header.vendor_id);
  Store(kDeviceId, header.device_id);
  // The class code is the three bytes above the revision.
  Store(kRevisionAndClass, header.class_code << 8U);
  Store(kHeaderType, header.header_type);
}

void PcieConfigurationSpace::Read(std::uint64_t offset,
                                  std::span<std::uint8_t> out) const {
  std::ranges::fill(out, std::uint8_t{0});
  if (offset >= bytes_.size()) return;
  const std::size_t length =
      std::min<std::uint64_t>(out.size(), bytes_.size() - offset);
  std::ranges::copy(std::span{bytes_}.subspan(offset, length), out.begin());
}

void PcieConfigurationSpace::Write(std::uint64_t offset,
                                   std::span<const std::uint8_t> in) {
  for (std::size_t index = 0;
       index < in.size() && offset + index < bytes_.size(); ++index) {
    std::uint8_t& byte = bytes_[offset + index];
    const std::uint32_t writable = writable_[offset + index];
    byte =
        static_cast<std::uint8_t>((byte & ~writable) | (in[index] & writable));
  }
}

std::size_t PcieConfigurationSpace::AddCapability(
    std::uint8_t identifier, std::span<const std::uint8_t> registers) {
  const std::size_t offset = next_capability_;
  if (offset + kCapabilityHeader + registers.size() > kEndOfCapabilities) {
    throw std::length_error(
        "There is no room in configuration space for another capability: "
        "they have to fit between 0x40 and 0x100.");
  }
  // The list is found through a status bit and the offset of its first
  // capability, and each capability names the next.
  if (last_capability_ == 0) {
    Store(kStatus, static_cast<std::uint16_t>(Load<std::uint16_t>(kStatus) |
                                              kHasCapabilities));
    Store(kFirstCapability, static_cast<std::uint8_t>(offset));
  } else {
    Store(last_capability_ + kNextCapability,
          static_cast<std::uint8_t>(offset));
  }
  Store(offset, identifier);
  std::ranges::copy(
      registers, std::span{bytes_}.subspan(offset + kCapabilityHeader).begin());
  last_capability_ = offset;
  // Capabilities start on a multiple of four bytes.
  next_capability_ =
      (offset + kCapabilityHeader + registers.size() + 3) / 4 * 4;
  return offset;
}

std::size_t PcieConfigurationSpace::AddPciExpressCapability(
    PciExpressType type) {
  // Its identifier, and how long it is after its header, as version 2 of
  // it lays it out.
  constexpr std::uint8_t kIdentifier = 0x10;
  constexpr std::size_t kRegisters = 0x3A;
  // Its first register says which version it is, in bits 3 to 0, and what
  // kind of function, in bits 7 to 4.
  constexpr std::uint8_t kVersion2 = 0x2;
  std::array<std::uint8_t, kRegisters> registers{};
  registers[0] = static_cast<std::uint8_t>(
      kVersion2 | (static_cast<std::uint32_t>(type) << 4U));
  return AddCapability(kIdentifier, registers);
}

}  // namespace socpuppet
