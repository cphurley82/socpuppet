#ifndef SOCPUPPET_MODELS_SCALE_UP_ROUTING_H_
#define SOCPUPPET_MODELS_SCALE_UP_ROUTING_H_

#include <cstdint>
#include <span>

#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_routing.h"
#include "socpuppet/models/scale_up_link.h"

namespace socpuppet {

// What the SystemC shells around a ScaleUpRouting share: what they do with a
// transaction, whichever block it is. Each shell says which ports it has and
// where an access goes.

// The host's access to the registers of `logic`, a block's own. Returns
// whether it was done.
template <typename Logic>
bool AccessRegisters(Logic& logic, tlm::tlm_generic_payload& transaction) {
  const std::span data{transaction.get_data_ptr(),
                       transaction.get_data_length()};
  const bool ok = transaction.is_read()
                      ? logic.ReadRegister(transaction.get_address(), data)
                      : logic.WriteRegister(transaction.get_address(), data);
  transaction.set_response_status(ok ? tlm::TLM_OK_RESPONSE
                                     : tlm::TLM_ADDRESS_ERROR_RESPONSE);
  return ok;
}

// A debugger's: it may look at the registers, and not touch them. Returns
// how many bytes it was given.
template <typename Logic>
unsigned LookAtRegisters(const Logic& logic,
                         tlm::tlm_generic_payload& transaction) {
  const std::span data{transaction.get_data_ptr(),
                       transaction.get_data_length()};
  return transaction.is_read() &&
                 logic.ReadRegister(transaction.get_address(), data)
             ? transaction.get_data_length()
             : 0;
}

// Which kind of access `transaction` is, as the counters have them.
inline ScaleUpAccess KindOf(const tlm::tlm_generic_payload& transaction) {
  if (transaction.get_extension<ScaleUpAtomic>() != nullptr) {
    return ScaleUpAccess::kAtomic;
  }
  return transaction.is_read() ? ScaleUpAccess::kRead : ScaleUpAccess::kWrite;
}

// The far end of `port` asks to bring the link up, and is answered with the
// number of the port it is on.
inline void AnswerTraining(ScaleUpRouting& routing, std::uint32_t port,
                           const ScaleUpLinkControl& control,
                           tlm::tlm_generic_payload& transaction) {
  if (transaction.get_data_length() != 4 ||
      !routing.Train(port, control.serial_number)) {
    transaction.set_response_status(StatusOf(ScaleUpOutcome::kLinkDown));
    return;
  }
  StoreLittleEndian(port, std::span{transaction.get_data_ptr(), 4});
  transaction.set_response_status(tlm::TLM_OK_RESPONSE);
}

// Tells the far end of each port the host has taken down, or let up again,
// that it has. `to_port` are the sockets that lead to them. Telling one may
// wait, so this is for a process of the block's own.
template <typename Sockets>
void TellTheFarEnds(ScaleUpRouting& routing, Sockets& to_port) {
  for (const std::uint32_t port : routing.TakeTakenDown()) {
    Tell(to_port[port], ScaleUpLinkMessage::kDown);
  }
  for (const std::uint32_t port : routing.TakeLetUp()) {
    Tell(to_port[port], ScaleUpLinkMessage::kUp);
  }
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_SCALE_UP_ROUTING_H_
