#ifndef SOCPUPPET_MODELS_SOCKET_MEMORY_H_
#define SOCPUPPET_MODELS_SOCKET_MEMORY_H_

#include <cstddef>
#include <cstdint>
#include <span>

#include <tlm>

#include "socpuppet/core/memory_port.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

// The memory behind one of a model's initiator sockets, as the model's
// logic reaches it: each read and write is one blocking access through the
// socket, and is taken if the response is OK. What the target lets an
// initiator reach directly, it shows where it lies (View). A model has one
// of these as a member for each socket its logic does DMA through.
template <typename Socket>
class SocketMemory final : public MemoryPort {
 public:
  explicit SocketMemory(Socket& socket) : socket_(socket) {}

  bool Read(std::uint64_t address, std::span<std::uint8_t> out) override {
    return Transport(socket_, tlm::TLM_READ_COMMAND, address, out) ==
           tlm::TLM_OK_RESPONSE;
  }
  bool Write(std::uint64_t address, std::span<const std::uint8_t> in) override {
    return Transport(socket_, tlm::TLM_WRITE_COMMAND, address, WriteData(in)) ==
           tlm::TLM_OK_RESPONSE;
  }
  // By the target's direct memory interface (DMI), asked for each time: no
  // pointer is kept here that the target might take back.
  std::span<const std::uint8_t> View(std::uint64_t address,
                                     std::size_t length) override {
    tlm::tlm_generic_payload transaction;
    transaction.set_command(tlm::TLM_READ_COMMAND);
    transaction.set_address(address);
    tlm::tlm_dmi direct;
    // ⚠️ The range a target hands out need not hold the address asked
    // about: a RAM hands out the whole of itself whatever it is asked.
    // 💡 No bytes are refused too, or are an empty span: `length - 1` wraps.
    if (!socket_->get_direct_mem_ptr(transaction, direct) ||
        !direct.is_read_allowed() || address < direct.get_start_address() ||
        address > direct.get_end_address() ||
        length - 1 > direct.get_end_address() - address) {
      return {};
    }
    return {direct.get_dmi_ptr() + (address - direct.get_start_address()),
            length};
  }

 private:
  Socket& socket_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_SOCKET_MEMORY_H_
