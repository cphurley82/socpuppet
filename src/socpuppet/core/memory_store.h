#ifndef SOCPUPPET_CORE_MEMORY_STORE_H_
#define SOCPUPPET_CORE_MEMORY_STORE_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <span>
#include <vector>

namespace socpuppet {

// The bytes of a memory, with no simulator attached.
//
// Read() and Write() return false, and touch nothing, when the access does
// not fit inside the memory.
class MemoryStore {
 public:
  explicit MemoryStore(std::size_t size) : bytes_(size) {}

  bool Read(std::size_t offset, std::span<std::uint8_t> out) const {
    if (!Fits(offset, out.size())) return false;
    // 💡 From pointer to pointer, which the library turns into one
    // memmove: through a span's iterators GCC 13 copies a byte at a time.
    std::copy_n(bytes_.data() + offset, out.size(), out.data());
    return true;
  }

  bool Write(std::size_t offset, std::span<const std::uint8_t> in) {
    if (!Fits(offset, in.size())) return false;
    std::copy_n(in.data(), in.size(), bytes_.data() + offset);
    return true;
  }

  // The whole memory as one block, for callers that are allowed to bypass
  // Read() and Write() (direct memory access).
  std::span<std::uint8_t> Bytes() { return bytes_; }

 private:
  bool Fits(std::size_t offset, std::size_t length) const {
    return offset <= bytes_.size() && length <= bytes_.size() - offset;
  }

  std::vector<std::uint8_t> bytes_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_MEMORY_STORE_H_
