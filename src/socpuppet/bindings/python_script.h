#ifndef SOCPUPPET_BINDINGS_PYTHON_SCRIPT_H_
#define SOCPUPPET_BINDINGS_PYTHON_SCRIPT_H_

#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <variant>
#include <vector>

#include <pybind11/pybind11.h>

#include "socpuppet/bindings/python_bytes.h"
#include "socpuppet/bindings/python_executor.h"
#include "socpuppet/core/script.h"
#include "socpuppet/core/time.h"

namespace socpuppet {

// A Python generator function, played as a bus master's script.
//
// Every touch of a Python object happens inside a job on the PythonExecutor,
// on the main stack with the GIL held. That includes dropping references:
// this object is owned by the Python-side platform and is destroyed from
// Python, never from a SystemC thread.
class PythonScript {
 public:
  PythonScript(pybind11::object generator_function, PythonExecutor& executor)
      : generator_function_(std::move(generator_function)),
        to_native_(
            pybind11::module_::import("socpuppet.ops").attr("to_native")),
        executor_(executor) {}

  // Starts the Python script from the top and plays it to the end. Stops
  // early if Python raises; the exception then comes out of Run().
  Script Play() {
    if (!executor_.Run([this] { generator_ = generator_function_(); })) {
      co_return;
    }
    Result given_back;
    while (std::optional<Op> op = Next(given_back)) {
      given_back = co_await *op;
    }
  }

 private:
  // Advances the generator, sending it what the last read gave back, and
  // returns the op it yields. Returns nothing when the script has finished
  // or has failed.
  std::optional<Op> Next(const Result& given_back) {
    std::optional<Op> op;
    executor_.Run([&] {
      namespace py = pybind11;
      try {
        op = ToOp(to_native_(generator_.attr("send")(ToPython(given_back))));
      } catch (py::error_already_set& error) {
        if (!error.matches(PyExc_StopIteration)) throw;
      }
    });
    return op;
  }

  // What the script is sent: a number, bytes, or None. A time is a number, of
  // picoseconds.
  static pybind11::object ToPython(const Result& given_back) {
    namespace py = pybind11;
    if (const auto* value = std::get_if<std::uint32_t>(&given_back)) {
      return py::int_(*value);
    }
    if (const auto* time = std::get_if<Picoseconds>(&given_back)) {
      return py::int_(time->count());
    }
    if (const auto* bytes =
            std::get_if<std::vector<std::uint8_t>>(&given_back)) {
      return py::bytes(reinterpret_cast<const char*>(bytes->data()),
                       bytes->size());
    }
    return py::none();
  }

  static Op ToOp(const pybind11::tuple& native) {
    const auto kind = native[0].cast<std::string>();
    const auto number = [&](std::size_t index) {
      return native[index].cast<std::uint64_t>();
    };
    if (kind == "read32") return Read32{number(1)};
    if (kind == "write32") {
      return Write32{
          .address = number(1),
          .value = static_cast<std::uint32_t>(number(2)),
      };
    }
    if (kind == "read") {
      return Read{.address = number(1), .length = number(2)};
    }
    if (kind == "write") {
      return Write{
          .address = number(1),
          .data = BytesOf(native[2].cast<std::string>()),
      };
    }
    if (kind == "expect32") {
      return Expect32{
          .address = number(1),
          .value = static_cast<std::uint32_t>(number(2)),
      };
    }
    if (kind == "wait") return Wait{Picoseconds{number(1)}};
    if (kind == "wait_irq") {
      if (native.size() < 2) return WaitIrq{};
      return WaitIrq{.timeout = Picoseconds{number(1)}};
    }
    if (kind == "now") return Now{};
    throw std::invalid_argument(
        "socpuppet.ops produced an operation of unknown kind \"" + kind +
        "\".");
  }

  pybind11::object generator_function_;
  pybind11::object to_native_;
  pybind11::object generator_;
  PythonExecutor& executor_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_BINDINGS_PYTHON_SCRIPT_H_
