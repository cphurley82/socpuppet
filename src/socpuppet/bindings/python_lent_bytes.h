#ifndef SOCPUPPET_BINDINGS_PYTHON_LENT_BYTES_H_
#define SOCPUPPET_BINDINGS_PYTHON_LENT_BYTES_H_

#include <cstdint>
#include <span>
#include <utility>
#include <vector>

#include <pybind11/pybind11.h>

namespace socpuppet {

// 🧵 Bytes of C++'s that Python is lent while one call lasts, with no copy
// made: each as a read-only memoryview of the bytes where they lie. Lend()
// each before the call and TakeBack() after it, which says whether Python
// kept any. Made, used and destroyed with the GIL held.
//
// 🎓 A memoryview made of bare memory (PyMemoryView_FromMemory) cannot say
// who else looks at its bytes: a part of it and a numpy array made from it
// refer to the bytes and not to it. So each is made of an object that
// shows the bytes by the buffer protocol, Lender below, to which whatever
// looks at the bytes holds a reference, as the protocol has it: a count of
// those says whether anything still does.
//
// ⚠️ It is a count of references at the moment the loan ends, so a view
// that only garbage in a cycle still refers to counts as kept until
// Python's collector has run.
class LentBytes {
 public:
  // Tells Python of the type behind each view, `_Lender`: once, as the
  // module is made.
  static void Bind(pybind11::module_& module) {
    pybind11::class_<Lender>(module, "_Lender", pybind11::buffer_protocol())
        .def_buffer([](const Lender& lender) {
          return pybind11::buffer_info(
              lender.bytes.data(),
              static_cast<pybind11::ssize_t>(lender.bytes.size()));
        });
  }

  LentBytes() = default;
  LentBytes(const LentBytes&) = delete;
  LentBytes& operator=(const LentBytes&) = delete;
  // Ends every loan not yet ended, as when the call raised.
  ~LentBytes() { TakeBack(); }

  // A read-only memoryview of `bytes`, which are to stay where they are
  // until the loan ends.
  pybind11::memoryview Lend(std::span<const std::uint8_t> bytes) {
    pybind11::object lender = pybind11::cast(Lender{bytes});
    pybind11::memoryview view{lender};
    lent_.emplace_back(std::move(lender), view);
    return view;
  }

  // Ends every loan: a view Python still has can no longer be read. Returns
  // whether Python kept one, or anything that looks at one's bytes (a part
  // of it, a numpy array made from it), ⚠️ which may still be read, and
  // must not be. Call it once nothing of the caller's own holds a view.
  bool TakeBack() noexcept {
    bool kept = false;
    for (const auto& [lender, view] : lent_) {
      kept |= view.ref_count() > 1;
      try {
        view.attr("release")();
      } catch (...) {
        // A view that something has a buffer of will not be released.
        kept = true;
      }
      kept |= lender.ref_count() > 1;
    }
    lent_.clear();
    return kept;
  }

 private:
  // What shows a span of bytes to Python by the buffer protocol.
  struct Lender {
    std::span<const std::uint8_t> bytes;
  };

  // Each loan: what shows the bytes, and the view handed to Python.
  std::vector<std::pair<pybind11::object, pybind11::memoryview>> lent_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_BINDINGS_PYTHON_LENT_BYTES_H_
