# The blade spike (milestone M40): a SystemC kernel in each of several
# processes, joined by a process bridge, against the same SoCs in one
# kernel. It is not part of socpuppet, nothing under src/, python/ or
# tests/ may depend on it, and what the decision keeps is rebuilt
# test-first in M42. See README.md here and docs/history/blade-spike.md.

# The spike's one program; run.sh runs it in every arrangement measured.
add_executable(blade_spike blade_spike.cpp)
target_link_libraries(blade_spike PRIVATE
  socpuppet_builtin_components socpuppet_models scc::components)
# Headers are included by their path from the top of the repository:
# "spikes/blade/bridge.h", "tests/cpp/support/riscv_program.h".
target_include_directories(blade_spike PRIVATE ${PROJECT_SOURCE_DIR})
socpuppet_dev_checks(blade_spike)

# SIL Kit is the first candidate to carry the bridge. It is not fetched:
# README.md says how to build it, and BLADE_SILKIT_DIR says where.
set(BLADE_SILKIT_DIR "" CACHE PATH
  "A SIL Kit install, for the blade spike's SIL Kit wire and benchmark")
if(BLADE_SILKIT_DIR)
  find_package(SilKit CONFIG REQUIRED PATHS ${BLADE_SILKIT_DIR}
    NO_DEFAULT_PATH)
  target_link_libraries(blade_spike PRIVATE SilKit::SilKit)
  target_compile_definitions(blade_spike PRIVATE BLADE_WITH_SILKIT)
  add_executable(blade_silkit_bench silkit/silkit_bench.cpp)
  target_link_libraries(blade_silkit_bench PRIVATE SilKit::SilKit)
  message(STATUS "socpuppet: the blade spike has SIL Kit from "
    "${BLADE_SILKIT_DIR}")
endif()

# The floor under every wire: a round trip between two processes with
# nothing but a socket or shared memory between them.
add_executable(blade_wire_bench wire_bench.cpp)

# How long a sleeping thread takes to wake: the price of each hand-over.
add_executable(blade_wake_bench wake_bench.cpp)
socpuppet_dev_checks(blade_wake_bench)
socpuppet_dev_checks(blade_wire_bench)
