# The Hexagon engine spike (milestone M78): QBox's Hexagon behind the
# card's tensor engine contract. It needs a QBox with a Hexagon in it
# (build_qbox.py here), so it is built in the `qbox` preset's tree, and a
# clang that compiles for the core. README.md has the command lines.
if(NOT EXISTS ${SOCPUPPET_QBOX_DIR}/lib/qemu_cpu_hexagon.so
    OR NOT EXISTS ${SOCPUPPET_QBOX_DIR}/lib/libqemu-system-hexagon.so)
  message(STATUS "socpuppet: no QBox with a Hexagon, so the Hexagon engine "
    "spike is not built (spikes/hexagon-engine/README.md)")
  return()
endif()

# ---- What runs on the core -------------------------------------------------
set(SPIKE_HEXAGON_TOOLCHAIN "" CACHE PATH
  "The bin directory of a clang with Hexagon in it, its lld and its llvm-objcopy")
find_program(_hexagon_clang clang PATHS ${SPIKE_HEXAGON_TOOLCHAIN}
  NO_DEFAULT_PATH NO_CACHE REQUIRED)
set(_firmware ${CMAKE_CURRENT_LIST_DIR}/firmware)
# -mhvx-ieee-fp: HVX's IEEE float instructions, which are an option of the
# architecture. No library and no operating system.
set(_hexagon_flags --target=hexagon-unknown-none-elf -mv73 -mhvx=v73
  -mhvx-length=128B -mhvx-ieee-fp -O3 -ffp-contract=off -ffreestanding
  -fno-builtin -fno-pic -G0 -Wall -Wextra -Werror
  -I${CMAKE_CURRENT_LIST_DIR}
  -I${PROJECT_SOURCE_DIR}/python/socpuppet/zephyr_module/include)
add_custom_command(
  OUTPUT engine.bin
  COMMAND ${_hexagon_clang} ${_hexagon_flags} -c
    ${_firmware}/start.S ${_firmware}/engine.c ${_firmware}/kernels.c
  COMMAND ${SPIKE_HEXAGON_TOOLCHAIN}/ld.lld -T ${_firmware}/engine.ld
    -o engine.elf start.o engine.o kernels.o
  COMMAND ${SPIKE_HEXAGON_TOOLCHAIN}/llvm-objcopy -O binary engine.elf
    engine.bin
  DEPENDS ${_firmware}/start.S ${_firmware}/engine.c ${_firmware}/kernels.c
    ${_firmware}/kernels.h ${_firmware}/engine.ld operations.h
  COMMENT "Compiling the engine's firmware for Hexagon"
  VERBATIM)
add_custom_target(spike_hexagon_firmware DEPENDS engine.bin)

# ---- The engine, and its bench ---------------------------------------------
# The one source file that sees QBox's headers.
add_library(spike_hexagon_engine STATIC hexagon_engine.cpp hexagon_engine.h)
target_include_directories(spike_hexagon_engine PRIVATE ${PROJECT_SOURCE_DIR})
file(GLOB_RECURSE _hexagon_headers
  ${SOCPUPPET_QBOX_DIR}/qemu-components/*hexagon*.h)
# Not libqemu-cxx/target/hexagon.h, which would hide the CPU component's own.
list(FILTER _hexagon_headers EXCLUDE REGEX "/common/")
foreach(_header ${_hexagon_headers})
  cmake_path(GET _header PARENT_PATH _directory)
  target_include_directories(spike_hexagon_engine SYSTEM PRIVATE ${_directory})
endforeach()
foreach(_plugin qemu_cpu_hexagon hexagon_globalreg hexagon_tlb hexagon_l2vic)
  target_link_libraries(spike_hexagon_engine PRIVATE
    ${SOCPUPPET_QBOX_DIR}/lib/${_plugin}.so)
endforeach()
target_link_libraries(spike_hexagon_engine
  PUBLIC SystemC::systemc
  PRIVATE socpuppet_core socpuppet_qbox)

add_executable(hexagon_engine_bench bench.cpp)
add_dependencies(hexagon_engine_bench spike_hexagon_firmware)
target_include_directories(hexagon_engine_bench PRIVATE ${PROJECT_SOURCE_DIR})
target_link_libraries(hexagon_engine_bench PRIVATE
  spike_hexagon_engine socpuppet_builtin_components socpuppet_models
  scc::components)
