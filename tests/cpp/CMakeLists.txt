include(GoogleTest)

# Tests of plain C++ logic. No kernel, so they can share one process.
add_executable(unit_tests
  unit/accelerator_channels_test.cpp
  unit/accelerator_errors_test.cpp
  unit/accelerator_frontend_logic_test.cpp
  unit/block_store_test.cpp
  unit/command_status_test.cpp
  unit/d2d_link_logic_test.cpp
  unit/dma_engine_logic_test.cpp
  unit/dsp_engine_mailbox_test.cpp
  unit/elf_image_test.cpp
  unit/flash_controller_logic_test.cpp
  unit/i2c_controller_logic_test.cpp
  unit/interrupt_file_test.cpp
  unit/iommu_walker_test.cpp
  unit/link_channel_test.cpp
  unit/little_endian_test.cpp
  unit/memory_error_log_logic_test.cpp
  unit/memory_store_test.cpp
  unit/nand_array_test.cpp
  unit/nvme_controller_test.cpp
  unit/nvme_frontend_logic_test.cpp
  unit/nvme_host_registers_test.cpp
  unit/pcie_endpoint_registers_test.cpp
  unit/pcie_root_port_registers_test.cpp
  unit/pciem_host_logic_test.cpp
  unit/process_bridge_frame_test.cpp
  unit/prp_test.cpp
  unit/qbox_fates_test.cpp
  unit/readable_descriptors_test.cpp
  unit/rtc_logic_test.cpp
  unit/scale_up_atomic_test.cpp
  unit/scale_up_forwarder_logic_test.cpp
  unit/scale_up_port_logic_test.cpp
  unit/scale_up_switch_logic_test.cpp
  unit/script_test.cpp
  unit/silkit_hellos_test.cpp
  unit/socket_pipe_test.cpp
  unit/spi_nor_chip_test.cpp
  unit/spin_before_sleeping_test.cpp
  unit/tensor_engine_logic_test.cpp
  unit/system_controller_logic_test.cpp
  unit/ucie_link_registers_test.cpp
  unit/ucie_link_state_test.cpp
  unit/ucie_sideband_test.cpp
  unit/virtio_9p_logic_test.cpp
  unit/virtio_console_logic_test.cpp
  unit/virtio_fs_logic_test.cpp
  unit/virtio_blk_logic_test.cpp
  unit/virtio_mmio_logic_test.cpp
  unit/virtio_net_logic_test.cpp
  unit/virtio_rng_logic_test.cpp
  unit/virtqueue_test.cpp)
# The tests write their own ELF images, with the library that reads them.
target_link_libraries(unit_tests PRIVATE
  socpuppet_core socpuppet_vpvper elfio::elfio GTest::gmock_main)
# As for the kernel tests below: "tests/cpp/support/elf_file.h".
target_include_directories(unit_tests PRIVATE ${PROJECT_SOURCE_DIR})
socpuppet_dev_checks(unit_tests)
# What every C++ test is registered with. The label lets a test run pick
# out the C++ tests (the asan preset does). The slowest C++ test takes a
# few seconds, so one that runs for two minutes has hung: it fails then,
# where with no timeout a hang holds a CI job until the runner gives up on
# it, hours later, with nothing uploaded.
set(SOCPUPPET_CPP_TEST_PROPERTIES LABELS cpp TIMEOUT 120)
gtest_discover_tests(unit_tests PROPERTIES ${SOCPUPPET_CPP_TEST_PROPERTIES})

# Tests that start the SystemC kernel. The kernel cannot be restarted, so
# gtest_discover_tests registers each test with CTest separately and CTest
# runs each one in its own process.
add_executable(kernel_tests
  kernel_test_main.cpp
  contracts/aplic_test.cpp
  contracts/bus_master_test.cpp
  contracts/dsp_core_test.cpp
  contracts/gpio_test.cpp
  contracts/interrupt_controller_test.cpp
  contracts/iommu_test.cpp
  contracts/link_test.cpp
  contracts/machine_timer_test.cpp
  contracts/memory_test.cpp
  contracts/message_controller_test.cpp
  contracts/nand_test.cpp
  contracts/nvme_test.cpp
  contracts/pcie_root_complex_test.cpp
  contracts/pcie_switch_test.cpp
  contracts/process_bridge_test.cpp
  contracts/rom_test.cpp
  contracts/scale_up_forwarder_test.cpp
  contracts/scale_up_link_test.cpp
  contracts/spi_controller_test.cpp
  contracts/uart_test.cpp
  contracts/virtio_device_test.cpp
  contracts/watchdog_test.cpp
  platform/aplic_test.cpp
  platform/bus_isolator_test.cpp
  platform/composition_test.cpp
  platform/cpu_test.cpp
  platform/d2d_link_test.cpp
  platform/dma_engine_test.cpp
  platform/flash_controller_test.cpp
  platform/i2c_controller_test.cpp
  platform/main_stack_executor_test.cpp
  platform/msi_receiver_test.cpp
  platform/ns16550_test.cpp
  platform/nvme_frontend_test.cpp
  platform/pcie_test.cpp
  platform/pciem_host_test.cpp
  platform/qbox_cpu_test.cpp
  platform/process_bridge_end_test.cpp
  platform/router_test.cpp
  platform/run_free_test.cpp
  platform/rtc_test.cpp
  platform/scripted_master_test.cpp
  platform/socket_memory_test.cpp
  platform/spi_flash_test.cpp
  platform/system_controller_test.cpp
  platform/tracer_test.cpp
  platform/virtio_console_test.cpp
  platform/virtio_net_test.cpp
  platform/tensor_engine_test.cpp
  platform/transport_test.cpp
  platform/vfio_user_host_test.cpp)
target_link_libraries(kernel_tests PRIVATE
  socpuppet_builtin_components socpuppet_models scc::components GTest::gmock)
# The tests' own headers are included by their path from the top of the
# repository: "tests/cpp/support/bus_driver.h".
target_include_directories(kernel_tests PRIVATE ${PROJECT_SOURCE_DIR})
socpuppet_dev_checks(kernel_tests)
# ⚠️ GCC 13 alone: two of its warnings are wrong about the copy of a vector
# of one byte, a wire's level in a process bridge's message, once the copy
# is inlined into a test (docs/upstream.md, under GCC): with the first off,
# the second says the same of the same line. GCC 15 and clang have no such
# complaint, and still check the tests for both.
if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU" AND
   CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 13 AND
   CMAKE_CXX_COMPILER_VERSION VERSION_LESS 14)
  target_compile_options(kernel_tests PRIVATE
    -Wno-array-bounds -Wno-stringop-overflow)
endif()
# What the CPU tests expect a CPU to run with when nothing says.
target_compile_definitions(kernel_tests PRIVATE
  SOCPUPPET_DBT_RISE_DEFAULT_BACKEND="${SOCPUPPET_DBT_RISE_DEFAULT_BACKEND}")
# The process bridge's contract over SIL Kit, in a build with it: the tests
# run a registry of their own (tests/cpp/support/silkit_registry.h).
if(SOCPUPPET_HAS_SILKIT)
  target_link_libraries(kernel_tests PRIVATE
    socpuppet_silkit_pipe SilKit::SilKit)
endif()
# The programs the DSP core's contract runs on it, one from each source in
# dsp/, in a build with the core and its compiler (cmake/DspFirmware.cmake).
# Their memory and the controller's address are dsp/scene.h's.
if(SOCPUPPET_HAS_DSP_FIRMWARE)
  foreach(_program add_vectors answer_a_letter count_in_its_own_memory
      count_interrupts count_starts reach_nowhere spin_after_interrupts
      wait_for_two_inputs watch_its_registers)
    socpuppet_dsp_firmware(dsp_${_program}
      SOURCES dsp/${_program}.c
      BASE 0x10000000 SIZE 0x8000
      INTERRUPT_CONTROLLER 0x30000000)
    add_dependencies(kernel_tests dsp_${_program})
  endforeach()
  target_compile_definitions(kernel_tests PRIVATE
    SOCPUPPET_DSP_PROGRAMS="${CMAKE_CURRENT_BINARY_DIR}")
endif()
gtest_discover_tests(kernel_tests
  PROPERTIES ${SOCPUPPET_CPP_TEST_PROPERTIES})

# The ring pciem posts the host's writes on, in a build with pciem only.
# Its test includes pciem's header, which needs C++23, and SystemC refuses
# to link with that, so it is a program of its own with no kernel.
if(SOCPUPPET_HAS_PCIEM)
  add_executable(pciem_ring_tests unit/pciem_ring_test.cpp)
  target_link_libraries(pciem_ring_tests PRIVATE
    socpuppet_pciem_device GTest::gmock_main)
  target_include_directories(pciem_ring_tests SYSTEM PRIVATE
    ${SOCPUPPET_PCIEM_DIR})
  set_target_properties(pciem_ring_tests PROPERTIES CXX_STANDARD 23)
  socpuppet_dev_checks(pciem_ring_tests)
  gtest_discover_tests(pciem_ring_tests
    PROPERTIES ${SOCPUPPET_CPP_TEST_PROPERTIES})
endif()
