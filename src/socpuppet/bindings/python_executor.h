#ifndef SOCPUPPET_BINDINGS_PYTHON_EXECUTOR_H_
#define SOCPUPPET_BINDINGS_PYTHON_EXECUTOR_H_

#include <pybind11/pybind11.h>

#include "socpuppet/platform/main_stack_executor.h"

namespace socpuppet {

// The one place where the simulation calls into Python.
//
// CPython assumes it runs on the operating system thread's real stack: it
// measures that stack to detect runaway recursion, and debuggers and
// profilers walk it. A SystemC thread process runs on a small private stack
// of its own, and calling Python from there breaks those assumptions. So a
// thread that needs Python hands the job to this executor, which runs it on
// the stack of whoever called sc_start(), which is Python's own
// (platform/main_stack_executor.h).
//
// sc_start() runs with the GIL released; the executor takes it back for
// each job.
using PythonExecutor = MainStackExecutor<pybind11::gil_scoped_acquire>;

}  // namespace socpuppet

#endif  // SOCPUPPET_BINDINGS_PYTHON_EXECUTOR_H_
