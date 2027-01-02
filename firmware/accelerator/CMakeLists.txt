# The firmware of socpuppet's accelerator card: a Zephyr application for
# the board socpuppet_accelerator. See README.md beside this file.
cmake_minimum_required(VERSION 3.20.0)

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(socpuppet_accelerator_firmware)

target_sources(app PRIVATE
  src/crash_dump.c
  src/crashes.c
  src/errors.c
  src/main.c
  src/programs.c
  src/runs.c
  src/sensors.c
  src/watchdog.c)
