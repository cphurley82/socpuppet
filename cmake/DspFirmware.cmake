# Builds the DSP core's firmware, with the compiler tools/dsp_toolchain.py
# fetches: bare metal, C and assembly, for the core src/socpuppet/models/
# dsp_core.cpp makes.
#
#   socpuppet_dsp_firmware(<name>
#     SOURCES <file>...
#     BASE <address>                  where its memory is, on the core's bus
#     SIZE <bytes>                    and how long it is
#     INTERRUPT_CONTROLLER <address>) where the core finds its controller
#
# makes the target <name>, whose property DSP_IMAGE is the program as an ELF
# file. The start-up code (firmware/dsp/start.S) is linked into every one.
#
# SOCPUPPET_HAS_DSP_FIRMWARE says whether it can: the build has the DSP core
# and the compiler is there.
set(SOCPUPPET_DSP_TOOLCHAIN_DIR ${PROJECT_SOURCE_DIR}/build/dsp-toolchain
  CACHE PATH "The DSP core's compiler, from tools/dsp_toolchain.py")
set(_socpuppet_dsp_clang ${SOCPUPPET_DSP_TOOLCHAIN_DIR}/bin/clang)
set(_socpuppet_dsp_lld ${SOCPUPPET_DSP_TOOLCHAIN_DIR}/bin/ld.lld)
set(_socpuppet_dsp_startup ${PROJECT_SOURCE_DIR}/firmware/dsp)

if(SOCPUPPET_HAS_DSP_CORE AND EXISTS ${_socpuppet_dsp_clang})
  set(SOCPUPPET_HAS_DSP_FIRMWARE TRUE)
else()
  set(SOCPUPPET_HAS_DSP_FIRMWARE FALSE)
  if(SOCPUPPET_HAS_DSP_CORE)
    message(STATUS "socpuppet: no compiler for the DSP core in "
      "${SOCPUPPET_DSP_TOOLCHAIN_DIR}, so its firmware is not built "
      "(tools/dsp_toolchain.py fetches it)")
  endif()
endif()

# The core is the architecture's v73, the newest with everything here that
# the open QEMU has, and its vectors are 128 bytes. -mhvx-ieee-fp is an
# option of the vector unit's: ordinary floats beside its own kind. -G0
# keeps small data where the linker script puts it.
set(_socpuppet_dsp_flags
  --target=hexagon-unknown-none-elf -mv73
  -mhvx=v73 -mhvx-length=128B -mhvx-ieee-fp
  -O2 -g -ffreestanding -fno-builtin -fno-pic -G0
  -Wall -Wextra -Werror)

function(socpuppet_dsp_firmware name)
  cmake_parse_arguments(PARSE_ARGV 1 _dsp ""
    "BASE;SIZE;INTERRUPT_CONTROLLER" "SOURCES")
  set(_directory ${CMAKE_CURRENT_BINARY_DIR}/${name}.dir)
  set(_objects)
  foreach(_source ${_socpuppet_dsp_startup}/start.S ${_dsp_SOURCES})
    cmake_path(ABSOLUTE_PATH _source)
    cmake_path(GET _source FILENAME _file)
    set(_object ${_directory}/${_file}.o)
    add_custom_command(
      OUTPUT ${_object}
      COMMAND ${CMAKE_COMMAND} -E make_directory ${_directory}
      COMMAND ${_socpuppet_dsp_clang} ${_socpuppet_dsp_flags}
        -I${_socpuppet_dsp_startup}
        -DDSP_INTERRUPT_CONTROLLER=${_dsp_INTERRUPT_CONTROLLER}u
        -MD -MF ${_object}.d -c ${_source} -o ${_object}
      DEPENDS ${_source} ${_socpuppet_dsp_clang}
      DEPFILE ${_object}.d
      COMMENT "Compiling ${_file} for the DSP core"
      VERBATIM)
    list(APPEND _objects ${_object})
  endforeach()
  set(_image ${CMAKE_CURRENT_BINARY_DIR}/${name}.elf)
  # The linker by its own name: asked to link, clang looks for one that is
  # not in the toolchain.
  add_custom_command(
    OUTPUT ${_image}
    COMMAND ${_socpuppet_dsp_lld} -T ${_socpuppet_dsp_startup}/dsp.ld
      --defsym=dsp_memory_base=${_dsp_BASE}
      --defsym=dsp_memory_size=${_dsp_SIZE}
      ${_objects} -o ${_image}
    DEPENDS ${_objects} ${_socpuppet_dsp_startup}/dsp.ld
    COMMENT "Linking ${name} for the DSP core"
    VERBATIM)
  add_custom_target(${name} DEPENDS ${_image})
  set_target_properties(${name} PROPERTIES DSP_IMAGE ${_image})
endfunction()
