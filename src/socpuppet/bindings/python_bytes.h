#ifndef SOCPUPPET_BINDINGS_PYTHON_BYTES_H_
#define SOCPUPPET_BINDINGS_PYTHON_BYTES_H_

#include <cstdint>
#include <string_view>
#include <vector>

namespace socpuppet {

// The bytes of a Python bytes object, which pybind11 hands over as chars, as
// a vector of bytes.
//
// 💡 By pointers to bytes, which is one memmove: from the chars themselves
// GCC 13 fills the vector a byte at a time (docs/upstream.md).
inline std::vector<std::uint8_t> BytesOf(std::string_view chars) {
  const auto* bytes = reinterpret_cast<const std::uint8_t*>(chars.data());
  return {bytes, bytes + chars.size()};
}

}  // namespace socpuppet

#endif  // SOCPUPPET_BINDINGS_PYTHON_BYTES_H_
