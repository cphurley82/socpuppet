#ifndef SOCPUPPET_CORE_TENSOR_OPERATIONS_H_
#define SOCPUPPET_CORE_TENSOR_OPERATIONS_H_

#include <cstdint>
#include <optional>
#include <span>
#include <vector>

namespace socpuppet {

// The arithmetic of the tensor engine, apart from everything else it
// models: a table of operations by number. The engine knows a tensor only
// as bytes in memory, and what the bytes mean (their type, their shape) is
// the operation's, told by the step's parameters.
//
// 🧵 The engine's own table is Python's (bindings/python_tensor_operations.h),
// set from the strings, so that the arithmetic is numpy's or torch's or a
// learner's, and never fixed in C++.
class TensorOperations {
 public:
  virtual ~TensorOperations() = default;

  // Carries out operation number `operation` on `operands`, handing it the
  // step's `parameters` as they are. Returns its result, or nothing if the
  // table has no such operation.
  virtual std::optional<std::vector<std::uint8_t>> Perform(
      std::uint32_t operation,
      std::span<const std::span<const std::uint8_t>> operands,
      std::span<const std::uint32_t> parameters) = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_TENSOR_OPERATIONS_H_
