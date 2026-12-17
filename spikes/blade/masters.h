#ifndef SPIKES_BLADE_MASTERS_H_
#define SPIKES_BLADE_MASTERS_H_

#include <chrono>
#include <cstdint>
#include <cstring>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "tests/cpp/support/riscv_program.h"

// The spike's bus masters and its one piece of glue (milestone M40).
namespace blade {

// 🎭 A DMA engine that never rests: it writes a word into the far
// process's memory and reads it back, `count` times, each a transaction
// of its own. It stands in for a device writing into the host's memory
// while the host's CPU reads the device, which is what must not deadlock.
class Hammer : public sc_core::sc_module {
 public:
  tlm_utils::simple_initiator_socket<Hammer> socket{"socket"};

  Hammer(const sc_core::sc_module_name& name, std::uint64_t at,
         std::uint64_t count)
      : sc_module(name), at_(at), count_(count) {
    SC_THREAD(Work);
  }

  bool Done() const { return done_; }
  std::uint64_t Wrong() const { return wrong_; }

 private:
  void Work() {
    for (std::uint64_t i = 1; i <= count_; ++i) {
      const std::uint64_t address = at_ + ((i % 1024) * 4);
      auto value = static_cast<std::uint32_t>(i);
      Access(tlm::TLM_WRITE_COMMAND, address, &value);
      std::uint32_t back = 0;
      Access(tlm::TLM_READ_COMMAND, address, &back);
      if (back != value) ++wrong_;
    }
    done_ = true;
  }

  void Access(tlm::tlm_command command, std::uint64_t address,
              std::uint32_t* value) {
    tlm::tlm_generic_payload transaction;
    transaction.set_command(command);
    transaction.set_address(address);
    transaction.set_data_ptr(reinterpret_cast<unsigned char*>(value));
    transaction.set_data_length(4);
    transaction.set_streaming_width(4);
    transaction.set_response_status(tlm::TLM_INCOMPLETE_RESPONSE);
    sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
    socket->b_transport(transaction, delay);
    if (!transaction.is_response_ok()) ++wrong_;
  }

  std::uint64_t at_;
  std::uint64_t count_;
  bool done_ = false;
  std::uint64_t wrong_ = 0;
};

// A DMA engine that moves a block: `count` times, `size` bytes written
// into the far memory in one transaction and read back in another, each
// timed on the wall.
class Bulk : public sc_core::sc_module {
 public:
  tlm_utils::simple_initiator_socket<Bulk> socket{"socket"};

  Bulk(const sc_core::sc_module_name& name, std::uint64_t at,
       std::uint64_t size, std::uint64_t count)
      : sc_module(name), at_(at), out_(size), in_(size), count_(count) {
    SC_THREAD(Work);
  }

  bool Done() const { return done_; }
  std::uint64_t Wrong() const { return wrong_; }
  // Wall microseconds each write and read back took together.
  const std::vector<double>& Took() const { return took_; }

 private:
  void Work() {
    for (std::uint64_t i = 0; i < count_; ++i) {
      for (std::size_t at = 0; at < out_.size(); ++at) {
        out_[at] = static_cast<std::uint8_t>(at + i);
      }
      const auto from = std::chrono::steady_clock::now();
      Access(tlm::TLM_WRITE_COMMAND, out_);
      Access(tlm::TLM_READ_COMMAND, in_);
      took_.push_back(std::chrono::duration<double, std::micro>(
                          std::chrono::steady_clock::now() - from)
                          .count());
      if (in_ != out_) ++wrong_;
    }
    done_ = true;
  }

  void Access(tlm::tlm_command command, std::vector<std::uint8_t>& bytes) {
    tlm::tlm_generic_payload transaction;
    transaction.set_command(command);
    transaction.set_address(at_);
    transaction.set_data_ptr(bytes.data());
    transaction.set_data_length(static_cast<unsigned>(bytes.size()));
    transaction.set_streaming_width(static_cast<unsigned>(bytes.size()));
    transaction.set_response_status(tlm::TLM_INCOMPLETE_RESPONSE);
    sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
    socket->b_transport(transaction, delay);
    if (!transaction.is_response_ok()) ++wrong_;
  }

  std::uint64_t at_;
  std::vector<std::uint8_t> out_;
  std::vector<std::uint8_t> in_;
  std::uint64_t count_;
  bool done_ = false;
  std::uint64_t wrong_ = 0;
  std::vector<double> took_;
};

// What the bridge does to an address, in one kernel: a window's offset
// becomes an address on the far bus. The reference run's stand-in for a
// bridge, with nothing between the two buses but this.
class Rebase : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<Rebase> in{"in"};
  tlm_utils::simple_initiator_socket<Rebase> out{"out"};

  Rebase(const sc_core::sc_module_name& name, std::uint64_t base)
      : sc_module(name), base_(base) {
    in.register_b_transport(this, &Rebase::b_transport);
    in.register_transport_dbg(this, &Rebase::transport_dbg);
  }

 private:
  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& delay) {
    const std::uint64_t address = transaction.get_address();
    transaction.set_address(address + base_);
    out->b_transport(transaction, delay);
    transaction.set_address(address);
    // As across a bridge: no DMI through it.
    transaction.set_dmi_allowed(false);
  }
  unsigned transport_dbg(tlm::tlm_generic_payload& transaction) {
    transaction.set_address(transaction.get_address() + base_);
    return out->transport_dbg(transaction);
  }

  std::uint64_t base_;
};

// The CPU's program: `rounds` times, count down from `every` (the work
// between two crossings, two instructions a time round, none if 0), then
// write the round's number to `far` and read it back. Stores 1 at
// kResultOffset past its first instruction when every read matched, 2 at
// the first that did not, and sleeps.
inline riscv::Program Talk(std::uint64_t far, std::uint64_t rounds,
                           std::uint64_t every) {
  using riscv::Addi, riscv::AppendSleepForEver, riscv::Assembler, riscv::Auipc,
      riscv::Bne, riscv::kResultOffset, riscv::kT0, riscv::kT1, riscv::kT2,
      riscv::kT3, riscv::kT4, riscv::kT5, riscv::kT6, riscv::kZero, riscv::Li,
      riscv::Lw, riscv::Sw;
  Assembler program;
  program.Emit(Auipc(kT0, 0));
  program.Load(kT3, far);
  program.Load(kT4, rounds);
  program.Load(kT6, every);
  const std::uint64_t round_at = program.Here();
  if (every > 0) {
    program.Emit(Addi(kT2, kT6, 0));
    const std::uint64_t count_at = program.Here();
    program.Emit(Addi(kT2, kT2, -1));
    program.Emit(Bne(kT2, kZero,
                     static_cast<std::int32_t>(count_at) -
                         static_cast<std::int32_t>(program.Here())));
  }
  program.Emit({Sw(kT4, kT3, 0), Lw(kT5, kT3, 0)});
  const std::uint64_t check_at = program.Here();
  program.Emit(0);  // The branch to `wrong`, once it is known where.
  program.Emit(Addi(kT4, kT4, -1));
  program.Emit(Bne(kT4, kZero,
                   static_cast<std::int32_t>(round_at) -
                       static_cast<std::int32_t>(program.Here())));
  program.Emit({Li(kT1, 1), Sw(kT1, kT0, kResultOffset)});
  AppendSleepForEver(program);
  const std::uint64_t wrong_at = program.Here();
  program.Emit({Li(kT1, 2), Sw(kT1, kT0, kResultOffset)});
  AppendSleepForEver(program);
  riscv::Program code = program.Assemble();
  code[check_at / 4] =
      Bne(kT5, kT4, static_cast<std::int32_t>(wrong_at - check_at));
  return code;
}

// A CPU that only computes and never crosses: a countdown from 2^64 - 1,
// the far end a crossing finds busy.
inline riscv::Program Busy() {
  riscv::Assembler program;
  program.Emit(riscv::Addi(riscv::kT2, riscv::kZero, -1));
  const std::uint64_t count_at = program.Here();
  program.Emit(riscv::Addi(riscv::kT2, riscv::kT2, -1));
  program.Emit(riscv::Bne(riscv::kT2, riscv::kZero,
                          static_cast<std::int32_t>(count_at) -
                              static_cast<std::int32_t>(program.Here())));
  return program.Assemble();
}

}  // namespace blade

#endif  // SPIKES_BLADE_MASTERS_H_
