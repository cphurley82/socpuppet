#ifndef SOCPUPPET_BINDINGS_PYTHON_TENSOR_OPERATIONS_H_
#define SOCPUPPET_BINDINGS_PYTHON_TENSOR_OPERATIONS_H_

#include <cstdint>
#include <map>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <pybind11/pybind11.h>

#include "socpuppet/bindings/python_bytes.h"
#include "socpuppet/bindings/python_executor.h"
#include "socpuppet/bindings/python_lent_bytes.h"
#include "socpuppet/core/tensor_operations.h"

namespace socpuppet {

// 🧵 The tensor engine's operations as a table of Python callables, by
// number. Each is called as `operation(operands, parameters)`: the operands
// a list of read-only memoryviews, one for each, and the step's four
// parameters a tuple of ints. It returns its result as anything with the
// buffer protocol (bytes, a numpy array), whose bytes are the result, or
// None to say the step cannot be carried out: operands that are not the
// shapes its parameters say, say. Or it returns a member of `failures`, the
// package's EngineFailure, to have the engine itself fail in that way.
//
// An operand is lent (python_lent_bytes.h): the view is of the bytes where
// the engine has them, with no copy made, and an operation that still has
// it when it returns stops the simulation, as one that raises does.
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
                         pybind11::object failures, PythonExecutor& executor)
      : table_(std::move(table)),
        failures_(std::move(failures)),
        executor_(executor) {}

  std::optional<std::vector<std::uint8_t>> Perform(
      std::uint32_t operation,
      std::span<const std::span<const std::uint8_t>> operands,
      std::span<const std::uint32_t> parameters) override {
    failure_.reset();
    const auto found = table_.find(operation);
    if (found == table_.end()) return std::nullopt;
    std::optional<std::vector<std::uint8_t>> result;
    executor_.Run([&] {
      namespace py = pybind11;
      LentBytes lent;
      {
        // In a block of its own: the list and the answer hold the views,
        // and must be gone before the views are taken back.
        py::list given;
        for (const std::span<const std::uint8_t> operand : operands) {
          given.append(lent.Lend(operand));
        }
        py::tuple told(parameters.size());
        for (std::size_t index = 0; index < parameters.size(); ++index) {
          told[index] = parameters[index];
        }
        if (const py::object answered = found->second(given, told);
            py::isinstance(answered, failures_)) {
          failure_ = static_cast<EngineFailure>(
              answered.attr("value").cast<std::uint8_t>());
        } else if (!answered.is_none()) {
          // Through a memoryview, which lays out any buffer's bytes in
          // order, a numpy array's that is not contiguous among them.
          const py::bytes bytes = py::memoryview(answered).attr("tobytes")();
          result = BytesOf(std::string_view{bytes});
        }
      }
      if (lent.TakeBack()) {
        throw py::buffer_error(
            "Operation " + std::to_string(operation) +
            " kept one of its operands past its return, or something made "
            "of one: a part of it, a numpy array of its bytes. An operand "
            "is lent, a view of the bytes where the engine has them with "
            "no copy made, and is good only while the operation runs: what "
            "was kept must not be read. Keep a copy instead: "
            "bytes(operand), or numpy's copy().");
      }
    });
    return result;
  }

  std::optional<EngineFailure> Failure() const override { return failure_; }

 private:
  std::map<std::uint32_t, pybind11::object> table_;
  pybind11::object failures_;
  PythonExecutor& executor_;
  // What the last operation returned, if it was one of `failures_`.
  std::optional<EngineFailure> failure_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_BINDINGS_PYTHON_TENSOR_OPERATIONS_H_
