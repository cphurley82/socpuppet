#ifndef SOCPUPPET_BINDINGS_PYTHON_TENSOR_OPERATIONS_H_
#define SOCPUPPET_BINDINGS_PYTHON_TENSOR_OPERATIONS_H_

#include <cstdint>
#include <map>
#include <optional>
#include <span>
#include <string_view>
#include <utility>
#include <vector>

#include <pybind11/pybind11.h>

#include "socpuppet/bindings/python_executor.h"
#include "socpuppet/core/tensor_operations.h"

namespace socpuppet {

// 🧵 The tensor engine's operations as a table of Python callables, by
// number. Each is called as `operation(operands, parameters)`: the operands
// a list of `bytes`, one for each, and the step's four parameters a tuple
// of ints. It returns its result as anything with the buffer protocol
// (bytes, a numpy array), whose bytes are the result, or None to say the
// step cannot be carried out: operands that are not the shapes its
// parameters say, say.
//
// The engine calls it from its own thread process, so each call goes
// through the executor, which runs Python on the main stack. An operation
// that raises stops the simulation with its exception, as a script that
// raises does: a bug in the arithmetic is not something for the firmware
// to hear about as an error status, where a step the firmware got wrong
// is, as None.
class PythonTensorOperations : public TensorOperations {
 public:
  // Dropped by whoever holds this, with the GIL held.
  PythonTensorOperations(std::map<std::uint32_t, pybind11::object> table,
                         PythonExecutor& executor)
      : table_(std::move(table)), executor_(executor) {}

  std::optional<std::vector<std::uint8_t>> Perform(
      std::uint32_t operation,
      std::span<const std::vector<std::uint8_t>> operands,
      std::span<const std::uint32_t> parameters) override {
    const auto found = table_.find(operation);
    if (found == table_.end()) return std::nullopt;
    std::optional<std::vector<std::uint8_t>> result;
    executor_.Run([&] {
      namespace py = pybind11;
      py::list given;
      for (const std::vector<std::uint8_t>& operand : operands) {
        given.append(py::bytes(reinterpret_cast<const char*>(operand.data()),
                               operand.size()));
      }
      py::tuple told(parameters.size());
      for (std::size_t index = 0; index < parameters.size(); ++index) {
        told[index] = parameters[index];
      }
      const py::object answered = found->second(given, told);
      if (answered.is_none()) return;
      // Through a memoryview, which lays out any buffer's bytes in order,
      // a numpy array's that is not contiguous among them.
      const py::bytes bytes = py::memoryview(answered).attr("tobytes")();
      const std::string_view laid_out{bytes};
      result.emplace(laid_out.begin(), laid_out.end());
    });
    return result;
  }

 private:
  std::map<std::uint32_t, pybind11::object> table_;
  PythonExecutor& executor_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_BINDINGS_PYTHON_TENSOR_OPERATIONS_H_
