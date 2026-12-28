#ifndef SOCPUPPET_CORE_MEMORY_ERROR_LOG_LOGIC_H_
#define SOCPUPPET_CORE_MEMORY_ERROR_LOG_LOGIC_H_

#include <cstddef>
#include <cstdint>
#include <deque>
#include <optional>
#include <span>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/memory_error_log.h"

namespace socpuppet {

// What a memory's error log does, with no simulator attached: the registers
// its CPU reads (regs/memory_error_log.rdl), and the errors in it.
//
// The errors come from outside: this is 🎭 a stand-in for a memory's error
// detection, and whoever holds it says what that has found, and when. An
// error found while the log is full is counted, and where it was is lost.
class MemoryErrorLogLogic {
 public:
  // How many errors the log has room for.
  static constexpr std::size_t kDepth = 8;

  // Reads and writes of the register block, by the CPU. Each returns
  // false, and changes nothing, if the access is refused: it is not of one
  // whole register, or it writes a register that is only read.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const {
    const auto value = Read(offset);
    if (out.size() != kRegisterBytes || !value) return false;
    StoreLittleEndian(*value, out);
    return true;
  }

  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in) {
    if (in.size() != kRegisterBytes) return false;
    const auto value = LoadLittleEndian<std::uint32_t>(in);
    switch (offset) {
      case MEMORY_ERROR_LOG_STATUS:
        if ((value & MEMORY_ERROR_LOG_STATUS_LOST) != 0) has_lost_ = false;
        return true;
      case MEMORY_ERROR_LOG_INTERRUPT_ENABLE:
        interrupt_enable_ = value & kCanInterrupt;
        return true;
      case MEMORY_ERROR_LOG_TAKE:
        if ((value & MEMORY_ERROR_LOG_TAKE_OLDEST) != 0 && !errors_.empty()) {
          errors_.pop_front();
        }
        return true;
      default:
        return false;
    }
  }

  // The memory's error detection has found an error `address` bytes from
  // the memory's start, and has put it right or not.
  void Found(std::uint32_t address, bool corrected) {
    if (errors_.size() < kDepth) {
      errors_.push_back({.address = address, .corrected = corrected});
      return;
    }
    ++(corrected ? lost_corrected_ : lost_uncorrected_);
    has_lost_ = true;
  }

  // Whether the log is asking for the CPU's attention.
  bool Interrupting() const { return (Status() & interrupt_enable_) != 0; }

  // The log is as at power-on.
  void Reset() { *this = MemoryErrorLogLogic(); }

 private:
  // Each register is 32 bits wide.
  static constexpr std::size_t kRegisterBytes = 4;
  // The bits of the status register that may interrupt the CPU, which are
  // all of them.
  static constexpr std::uint32_t kCanInterrupt =
      MEMORY_ERROR_LOG_INTERRUPT_ENABLE_PENDING |
      MEMORY_ERROR_LOG_INTERRUPT_ENABLE_LOST;

  struct Error {
    std::uint32_t address;
    bool corrected;
  };

  std::uint32_t Status() const {
    return (errors_.empty() ? 0U : MEMORY_ERROR_LOG_STATUS_PENDING) |
           (has_lost_ ? MEMORY_ERROR_LOG_STATUS_LOST : 0U);
  }

  std::uint32_t Kind() const {
    if (errors_.empty()) return MEMORY_ERROR_LOG_KIND_NONE;
    return errors_.front().corrected ? MEMORY_ERROR_LOG_KIND_CORRECTED
                                     : MEMORY_ERROR_LOG_KIND_UNCORRECTED;
  }

  std::optional<std::uint32_t> Read(std::uint64_t offset) const {
    switch (offset) {
      case MEMORY_ERROR_LOG_STATUS:
        return Status();
      case MEMORY_ERROR_LOG_INTERRUPT_ENABLE:
        return interrupt_enable_;
      case MEMORY_ERROR_LOG_KIND:
        return Kind();
      case MEMORY_ERROR_LOG_ADDRESS:
        return errors_.empty() ? 0U : errors_.front().address;
      case MEMORY_ERROR_LOG_TAKE:
        return 0U;
      case MEMORY_ERROR_LOG_LOST_CORRECTED:
        return lost_corrected_;
      case MEMORY_ERROR_LOG_LOST_UNCORRECTED:
        return lost_uncorrected_;
      default:
        return std::nullopt;
    }
  }

  // What has been found and the CPU has not taken, oldest first.
  std::deque<Error> errors_;
  std::uint32_t interrupt_enable_ = 0;
  // Whether any have been lost since the CPU last acknowledged that.
  bool has_lost_ = false;
  std::uint32_t lost_corrected_ = 0;
  std::uint32_t lost_uncorrected_ = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_MEMORY_ERROR_LOG_LOGIC_H_
