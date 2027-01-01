#include "socpuppet/models/dsp_engine.h"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <format>
#include <span>
#include <stdexcept>
#include <vector>

#include <systemc>
#include <tlm>

#include "socpuppet/core/dsp_engine_mailbox.h"
#include "socpuppet/core/elf_image.h"

namespace socpuppet {

namespace {

// Where the core finds what is the engine's own, for which its firmware is
// built too (cmake/DspFirmware.cmake).
constexpr std::uint32_t kProgram = SOCPUPPET_DSP_ENGINE_PROGRAM;
constexpr std::uint32_t kProgramSize = SOCPUPPET_DSP_ENGINE_PROGRAM_SIZE;
constexpr std::uint32_t kMailbox = SOCPUPPET_DSP_ENGINE_MAILBOX;
constexpr std::uint32_t kInterruptController =
    SOCPUPPET_DSP_ENGINE_INTERRUPT_CONTROLLER;
// The first address past all of that.
constexpr std::uint32_t kFirstOfTheCards =
    SOCPUPPET_DSP_ENGINE_FIRST_OF_THE_CARDS;
// The smallest page the core's MMU has. The mailbox is in one of its own,
// with nothing after it.
constexpr std::uint32_t kPage = 0x1000;

DspEngineMemory Checked(const DspEngineMemory& memory) {
  const std::uint64_t end = std::uint64_t{memory.address} + memory.length;
  if (memory.address < kFirstOfTheCards || end > (std::uint64_t{1} << 32U)) {
    throw std::invalid_argument(std::format(
        "A dsp_engine cannot be given the {:#x} bytes of memory at {:#x}: its "
        "core has the engine's own memory and registers below {:#x}, and no "
        "addresses past 4 GiB. Give it memory between the two.",
        memory.length, memory.address, kFirstOfTheCards));
  }
  if (memory.length == 0 || memory.address % kPage != 0 ||
      memory.length % kPage != 0) {
    throw std::invalid_argument(std::format(
        "A dsp_engine cannot be given the {:#x} bytes of memory at {:#x}: its "
        "core's MMU maps whole pages of {:#x} bytes. Make its start and its "
        "length multiples of that, and the length more than 0.",
        memory.length, memory.address, kPage));
  }
  return memory;
}

bool IsIn(std::uint64_t address, std::uint32_t base, std::uint32_t size) {
  return address >= base && address - base < size;
}

}  // namespace

DspEngine::DspEngine(const sc_core::sc_module_name& name,
                     const DspEngineMemory& memory)
    : CommandDevice(name, mailbox_),
      mailbox_(Checked(memory), *this, *this),
      program_("program", kProgramSize),
      core_("core", DspCoreConfig{
                        .reset_vector = kProgram,
                        .interrupt_controller = kInterruptController,
                    }) {
  from_core_.register_b_transport(this, &DspEngine::FromCore);
  from_core_.register_transport_dbg(this, &DspEngine::FromCoreDebug);
  from_core_.register_get_direct_mem_ptr(this, &DspEngine::FromCoreDirect);
  local.register_invalidate_direct_mem_ptr(this, &DspEngine::TakeBackDirect);
  core_.socket.bind(from_core_);
  to_program_.bind(program_.socket);
  core_.irq[0].bind(doorbell_);
  core_.reset.bind(core_reset_);
  SC_METHOD(DriveTheDoorbell);
  sensitive << rung_;
  dont_initialize();
  SC_METHOD(DriveTheCoresReset);
  sensitive << reset << loaded_ << reset_asked_ << core_.InResetChanged();
}

void DspEngine::before_end_of_elaboration() {
  TieLowIfUnconnected(reset, tied_low_);
}

void DspEngine::LoadFirmware(const ElfImage& firmware) {
  bool fits = firmware.entry == kProgram;
  for (const ElfImage::Segment& each : firmware.segments) {
    fits = fits && IsIn(each.address, kProgram, kProgramSize) &&
           each.bytes.size() <= kProgram + kProgramSize - each.address;
  }
  if (!fits) {
    throw std::invalid_argument(std::format(
        "This is no firmware for a dsp_engine, whose core starts at {:#x} and "
        "has {:#x} bytes of memory there. Link it for that, as "
        "socpuppet_dsp_engine_firmware does (cmake/DspFirmware.cmake).",
        kProgram, kProgramSize));
  }
  for (const ElfImage::Segment& each : firmware.segments) {
    std::vector<std::byte> bytes = each.bytes;
    tlm::tlm_generic_payload transaction;
    transaction.set_command(tlm::TLM_WRITE_COMMAND);
    transaction.set_address(each.address - kProgram);
    transaction.set_data_ptr(reinterpret_cast<unsigned char*>(bytes.data()));
    transaction.set_data_length(static_cast<unsigned>(bytes.size()));
    transaction.set_streaming_width(static_cast<unsigned>(bytes.size()));
    to_program_->transport_dbg(transaction);
  }
  has_firmware_ = true;
  loaded_.notify(sc_core::SC_ZERO_TIME);
}

void DspEngine::FromCore(tlm::tlm_generic_payload& transaction,
                         sc_core::sc_time& delay) {
  const std::uint64_t address = transaction.get_address();
  if (IsIn(address, kProgram, kProgramSize)) {
    transaction.set_address(address - kProgram);
    to_program_->b_transport(transaction, delay);
    transaction.set_address(address);
    return;
  }
  if (IsOfBeforeTheReset()) {
    std::fill_n(transaction.get_data_ptr(),
                transaction.is_read() ? transaction.get_data_length() : 0U,
                std::uint8_t{0});
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
    return;
  }
  if (!IsIn(address, kMailbox, kPage)) {
    local->b_transport(transaction, delay);
    return;
  }
  const std::span data{transaction.get_data_ptr(),
                       transaction.get_data_length()};
  const std::uint64_t offset = address - kMailbox;
  const bool ok = transaction.is_read()
                      ? mailbox_.ReadFirmwareRegister(offset, data)
                      : mailbox_.WriteFirmwareRegister(offset, data);
  transaction.set_response_status(ok ? tlm::TLM_OK_RESPONSE
                                     : tlm::TLM_ADDRESS_ERROR_RESPONSE);
  if (transaction.is_write()) LineMayHaveChanged();
}

// A look at memory from outside, such as a debugger's, which finds no
// mailbox.
unsigned DspEngine::FromCoreDebug(tlm::tlm_generic_payload& transaction) {
  const std::uint64_t address = transaction.get_address();
  if (IsIn(address, kMailbox, kPage)) return 0;
  if (!IsIn(address, kProgram, kProgramSize)) {
    return local->transport_dbg(transaction);
  }
  transaction.set_address(address - kProgram);
  const unsigned moved = to_program_->transport_dbg(transaction);
  transaction.set_address(address);
  return moved;
}

// A pointer straight to a memory's bytes, which makes the core fast.
bool DspEngine::FromCoreDirect(tlm::tlm_generic_payload& transaction,
                               tlm::tlm_dmi& dmi) {
  const std::uint64_t address = transaction.get_address();
  if (IsIn(address, kMailbox, kPage)) {
    dmi.set_start_address(kMailbox);
    dmi.set_end_address(kMailbox + kPage - 1);
    return false;
  }
  if (!IsIn(address, kProgram, kProgramSize)) {
    const bool granted = local->get_direct_mem_ptr(transaction, dmi);
    // ⚠️ A memory of the card's answers for all of its bytes, and it may
    // begin at addresses where the core has the engine's own.
    if (dmi.get_start_address() < kFirstOfTheCards) {
      if (granted) {
        dmi.set_dmi_ptr(dmi.get_dmi_ptr() +
                        (kFirstOfTheCards - dmi.get_start_address()));
      }
      dmi.set_start_address(kFirstOfTheCards);
    }
    return granted;
  }
  transaction.set_address(address - kProgram);
  const bool granted = to_program_->get_direct_mem_ptr(transaction, dmi);
  transaction.set_address(address);
  dmi.set_start_address(dmi.get_start_address() + kProgram);
  dmi.set_end_address(dmi.get_end_address() + kProgram);
  return granted;
}

void DspEngine::TakeBackDirect(sc_dt::uint64 start, sc_dt::uint64 end) {
  from_core_->invalidate_direct_mem_ptr(start, end);
}

void DspEngine::Ring() {
  ring_ = true;
  rung_.notify();
}

std::uint64_t DspEngine::Milliseconds() const {
  return sc_core::sc_time_stamp().value() /
         sc_core::sc_time(1, sc_core::SC_MS).value();
}

// The line's only driver. Each ring is a rise of its own, even one that
// comes as the last has not fallen yet: the core may be done with a list,
// and the CPU give the next, at one moment of simulated time.
void DspEngine::DriveTheDoorbell() {
  if (doorbell_.read()) {
    doorbell_.write(false);
  } else if (ring_) {
    ring_ = false;
    doorbell_.write(true);
  } else {
    return;
  }
  next_trigger(sc_core::SC_ZERO_TIME);
}

void DspEngine::Reset() {
  reset_due_ = true;
  reset_asked_.notify();
}

void DspEngine::LetGo() { reset_asked_.notify(); }

// ⚠️ The CPU may let the core go in the same instant that it resets it, and
// the core takes a while to hear of either. So its line stays high until the
// core is in reset, however short the reset was.
void DspEngine::DriveTheCoresReset() {
  if (reset.posedge()) {
    mailbox_.Reset();
    reset_due_ = true;
    LineMayHaveChanged();
  }
  if (core_.InReset()) reset_due_ = false;
  // With no program, the core would run whatever its memory has.
  core_reset_.write(reset.read() || mailbox_.HeldInReset() || reset_due_ ||
                    !has_firmware_);
}

// An access the core had begun may arrive after the CPU's reset, and end the
// list that the CPU has given since. In the program's memory it may do as it
// likes: the start-up code sets what the next start relies on.
bool DspEngine::IsOfBeforeTheReset() const {
  return reset_due_ || core_.InReset();
}

}  // namespace socpuppet
