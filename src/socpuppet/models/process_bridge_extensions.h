#ifndef SOCPUPPET_MODELS_PROCESS_BRIDGE_EXTENSIONS_H_
#define SOCPUPPET_MODELS_PROCESS_BRIDGE_EXTENSIONS_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <format>
#include <functional>
#include <optional>
#include <span>
#include <stdexcept>
#include <utility>
#include <vector>

#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/process_bridge_message.h"

namespace socpuppet {

// What the transactions of a link carry beyond their command, address and
// bytes, for a process bridge that stands in for the link: TLM extensions,
// each of which crosses as bytes the link says how to write and read back.
// The link gives the same to both ends of the bridge. A transaction with an
// extension the link does not carry is refused, never sent without it.
//
// 🎓 A PCIe link's configuration access says which function it is for, and
// a packet up the link says which function sent it:
// models/pcie_link_extensions.h gives PcieLinkExtensions() for a bridge in
// a PCIe link's place, and models/scale_up_link.h ScaleUpLinkExtensions()
// for one in a scale-up link's. The bridge itself knows no link.
//
// On the way, a transaction's extensions are records, one after another:
//
//   bytes  what
//       1  which extension: its place in the order Carry() was called
//       2  how many bytes it takes, little-endian
//       n  its bytes, as the link wrote them
class ProcessBridgeExtensions {
 public:
  // Carries the extension `Extension` as `size` bytes: `to_bytes` writes
  // them into the span it is given, and `from_bytes` makes the extension
  // from them. ⚠️ Throws `std::logic_error` if the extension is carried
  // already, or if the list could then make more bytes than a frame
  // carries or name more extensions than a record can.
  template <typename Extension>
  ProcessBridgeExtensions& Carry(
      std::uint16_t size,
      std::function<void(const Extension&, std::span<std::uint8_t>)> to_bytes,
      std::function<Extension(std::span<const std::uint8_t>)> from_bytes) {
    if (WhichCarries(Extension::ID)) {
      throw std::logic_error(
          "A process bridge's list of a link's extensions carries one of "
          "them twice: carry each once.");
    }
    if (carried_.size() > kLargestWhich) {
      throw std::logic_error(std::format(
          "A process bridge's list of a link's extensions can name {} of "
          "them, and is given more.",
          kLargestWhich + 1));
    }
    if (most_bytes_ + kRecordHeaderSize + size >
        kLargestProcessBridgeExtensions) {
      throw std::logic_error(std::format(
          "A process bridge's list of a link's extensions could make {} "
          "bytes of them for one transaction, more than the {} a frame "
          "carries: carry fewer, or smaller.",
          most_bytes_ + kRecordHeaderSize + size,
          kLargestProcessBridgeExtensions));
    }
    most_bytes_ += kRecordHeaderSize + size;
    carried_.push_back({.id = Extension::ID,
                        .size = size,
                        .to_bytes =
                            [to_bytes = std::move(to_bytes)](
                                const tlm::tlm_extension_base& extension,
                                std::span<std::uint8_t> bytes) {
                              to_bytes(static_cast<const Extension&>(extension),
                                       bytes);
                            },
                        .from_bytes = [from_bytes = std::move(from_bytes)](
                                          std::span<const std::uint8_t> bytes)
                            -> tlm::tlm_extension_base* {
                          return new Extension(from_bytes(bytes));
                        }});
    return *this;
  }

  // The bytes of `transaction`'s extensions, or nothing if it has one this
  // link does not carry.
  std::optional<std::vector<std::uint8_t>> BytesOf(
      const tlm::tlm_generic_payload& transaction) const {
    std::vector<std::uint8_t> bytes;
    for (unsigned id = 0; id < tlm::max_num_extensions(); ++id) {
      const tlm::tlm_extension_base* extension = transaction.get_extension(id);
      if (extension == nullptr) continue;
      const std::optional<std::size_t> which = WhichCarries(id);
      if (!which) return std::nullopt;
      const Carried& carried = carried_[*which];
      bytes.push_back(static_cast<std::uint8_t>(*which));
      const auto size = LittleEndianBytes(carried.size);
      bytes.insert(bytes.end(), size.begin(), size.end());
      bytes.resize(bytes.size() + carried.size);
      carried.to_bytes(*extension, std::span{bytes}.last(carried.size));
    }
    return bytes;
  }

  // Puts the extensions `bytes` say on `transaction`, which frees them with
  // itself. False, having put none, if the bytes name an extension this link
  // does not carry, name one twice, or are not as long as they say.
  bool PutOn(std::span<const std::uint8_t> bytes,
             tlm::tlm_generic_payload& transaction) const {
    std::vector<std::pair<unsigned, tlm::tlm_extension_base*>> made;
    while (!bytes.empty()) {
      if (bytes.size() < kRecordHeaderSize) return Discard(made);
      const std::size_t which = bytes[0];
      const auto size = LoadLittleEndian<std::uint16_t>(bytes.subspan(1));
      bytes = bytes.subspan(kRecordHeaderSize);
      if (which >= carried_.size() || size != carried_[which].size ||
          bytes.size() < size) {
        return Discard(made);
      }
      const auto named_before = [&](const auto& extension) {
        return extension.first == carried_[which].id;
      };
      if (std::ranges::any_of(made, named_before)) return Discard(made);
      made.emplace_back(carried_[which].id,
                        carried_[which].from_bytes(bytes.first(size)));
      bytes = bytes.subspan(size);
    }
    for (const auto& [id, extension] : made) {
      transaction.set_extension(id, extension);
    }
    return true;
  }

 private:
  // A record's which and size, before its bytes.
  static constexpr std::size_t kRecordHeaderSize = 3;
  // The most a record's one byte of which can name.
  static constexpr std::size_t kLargestWhich = 255;

  struct Carried {
    unsigned id;
    std::uint16_t size;
    std::function<void(const tlm::tlm_extension_base&, std::span<std::uint8_t>)>
        to_bytes;
    std::function<tlm::tlm_extension_base*(std::span<const std::uint8_t>)>
        from_bytes;
  };

  std::optional<std::size_t> WhichCarries(unsigned id) const {
    for (std::size_t which = 0; which < carried_.size(); ++which) {
      if (carried_[which].id == id) return which;
    }
    return std::nullopt;
  }

  static bool Discard(
      const std::vector<std::pair<unsigned, tlm::tlm_extension_base*>>& made) {
    for (const auto& [id, extension] : made) extension->free();
    return false;
  }

  std::vector<Carried> carried_;
  // The most bytes the list makes for one transaction: every extension.
  std::size_t most_bytes_ = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PROCESS_BRIDGE_EXTENSIONS_H_
