#ifndef SOCPUPPET_MODELS_PCIE_ENDPOINT_H_
#define SOCPUPPET_MODELS_PCIE_ENDPOINT_H_

#include <array>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <span>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/pcie_endpoint_registers.h"
#include "socpuppet/models/pcie_link.h"
#include "socpuppet/models/tie_low.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

// A PCIe endpoint: what stands between a PCIe link and a function, such as
// an NVMe controller, that knows nothing about PCIe. This is the SystemC
// wrapper, and the registers are in PcieEndpointRegisters.
//
//   the link                                     the function
//   from_host ──▶ configuration space
//             ──▶ memory accesses ─────────────▶ bar0
//   to_host   ◀── the function's DMA ◀────────── dma
//             ◀── interrupts, as messages ◀───── irq
class PcieEndpoint : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<PcieEndpoint> from_host{"from_host"};
  tlm_utils::simple_initiator_socket<PcieEndpoint> to_host{"to_host"};
  // The function's side: its register block, its DMA, and one interrupt
  // line for each vector.
  tlm_utils::simple_initiator_socket<PcieEndpoint> bar0{"bar0"};
  tlm_utils::simple_target_socket<PcieEndpoint> dma{"dma"};
  sc_core::sc_vector<sc_core::sc_in<bool>> irq;

  // `function_size` is how many bytes the function's register block takes,
  // and `vectors` how many interrupt lines it has.
  PcieEndpoint(const sc_core::sc_module_name& name,
               const PcieEndpointRegisters::Identity& identity,
               std::uint64_t function_size, std::size_t vectors)
      : sc_module(name),
        irq("irq", vectors),
        registers_(identity, function_size, vectors) {
    from_host.register_b_transport(this, &PcieEndpoint::FromHost);
    from_host.register_transport_dbg(this, &PcieEndpoint::FromHostDebug);
    dma.register_b_transport(this, &PcieEndpoint::FromFunction);
    dma.register_transport_dbg(this, &PcieEndpoint::FromFunctionDebug);
    SC_METHOD(NoticeRisingLines);
    for (sc_core::sc_in<bool>& line : irq) sensitive << line.pos();
    dont_initialize();
    SC_THREAD(SendMessages);
  }

  // An interrupt line that nothing is connected to is tied low.
  void before_end_of_elaboration() override {
    TieLowIfUnconnected(irq, tied_low_);
  }

 private:
  // Whether a configuration access is for a bus beneath whatever is here. An
  // endpoint has none, so nobody answers for it.
  static bool IsForFurtherDown(const PcieConfigurationAccess& access) {
    return access.type == PcieConfigurationType::kType1;
  }

  void FromHost(tlm::tlm_generic_payload& transaction,
                sc_core::sc_time& delay) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    if (const PcieConfigurationAccess* access =
            ConfigurationAccessOf(transaction)) {
      if (IsForFurtherDown(*access)) {
        transaction.set_response_status(tlm::TLM_ADDRESS_ERROR_RESPONSE);
        return;
      }
      AccessConfiguration(registers_, transaction.get_address(), transaction);
      if (transaction.is_write()) {
        // A function learns its bus and device numbers from the
        // configuration writes addressed to it, as PCIe's do; this one is a
        // single function, so it takes its function number from them too.
        requester_id_ = access->to;
        SendWhatCanNowBeSent();
      }
      return;
    }
    // A memory access: the function's or the endpoint's own, if it is
    // inside where BAR0 points.
    const PcieEndpointRegisters::Landing landing =
        registers_.Decode(transaction.get_address(), data.size());
    switch (landing.owner) {
      case PcieEndpointRegisters::Owner::kNobody:
        transaction.set_response_status(tlm::TLM_ADDRESS_ERROR_RESPONSE);
        return;
      case PcieEndpointRegisters::Owner::kFunction: {
        const AtAddress in_the_function{transaction, landing.offset};
        bar0->b_transport(transaction, delay);
        return;
      }
      case PcieEndpointRegisters::Owner::kTable:
      case PcieEndpointRegisters::Owner::kPendingBits:
        if (transaction.is_read()) {
          registers_.ReadOwn(landing, data);
        } else {
          registers_.WriteOwn(landing, data);
          SendWhatCanNowBeSent();
        }
        transaction.set_response_status(tlm::TLM_OK_RESPONSE);
        return;
    }
  }

  // Debug transport from the host: the same access in no simulated time,
  // the way a debugger looks. A write lands, and nothing is sent for it
  // until the host's next real write. Returns the bytes transferred, which
  // is none for an address nothing here answers.
  unsigned FromHostDebug(tlm::tlm_generic_payload& transaction) {
    const std::span data{transaction.get_data_ptr(),
                         transaction.get_data_length()};
    if (const PcieConfigurationAccess* access =
            ConfigurationAccessOf(transaction)) {
      if (IsForFurtherDown(*access)) return 0;
      AccessConfiguration(registers_, transaction.get_address(), transaction);
      return transaction.get_data_length();
    }
    const PcieEndpointRegisters::Landing landing =
        registers_.Decode(transaction.get_address(), data.size());
    switch (landing.owner) {
      case PcieEndpointRegisters::Owner::kNobody:
        return 0;
      case PcieEndpointRegisters::Owner::kFunction: {
        const AtAddress in_the_function{transaction, landing.offset};
        return bar0->transport_dbg(transaction);
      }
      case PcieEndpointRegisters::Owner::kTable:
      case PcieEndpointRegisters::Owner::kPendingBits:
        if (transaction.is_read()) {
          registers_.ReadOwn(landing, data);
        } else {
          registers_.WriteOwn(landing, data);
        }
        return transaction.get_data_length();
    }
    return 0;
  }

  // The function's DMA goes up the link once the host has let the device
  // be a bus master, marked with who sent it.
  void FromFunction(tlm::tlm_generic_payload& transaction,
                    sc_core::sc_time& delay) {
    if (!registers_.IsBusMaster()) {
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    const AsFromRequester from_this_function{transaction, requester_id_};
    to_host->b_transport(transaction, delay);
  }

  // A debugger looking through the function's DMA port is not the device
  // being a bus master, so it is not held back by the command register.
  unsigned FromFunctionDebug(tlm::tlm_generic_payload& transaction) {
    return to_host->transport_dbg(transaction);
  }

  // An interrupt is the rise of one of the function's lines. Each rise
  // becomes one message, now or once the host unmasks the vector.
  void NoticeRisingLines() {
    for (std::size_t line = 0; line < irq.size(); ++line) {
      if (!irq[line].posedge()) continue;
      if (const auto message = registers_.Raise(line)) Post(*message);
    }
  }

  // A write from the host may have unmasked a vector that was waiting.
  void SendWhatCanNowBeSent() {
    for (const PcieEndpointRegisters::Message& message :
         registers_.TakePending()) {
      Post(message);
    }
  }

  void Post(const PcieEndpointRegisters::Message& message) {
    outbox_.push_back(message);
    send_.notify(sc_core::SC_ZERO_TIME);
  }

  // Messages go up the link from a process of the endpoint's own. A bus
  // access may have to wait its turn, which only a thread can do, and it
  // must not start from inside the host's access that unmasked a vector.
  void SendMessages() {
    for (;;) {
      wait(send_);
      while (!outbox_.empty()) {
        const PcieEndpointRegisters::Message message = outbox_.front();
        outbox_.pop_front();
        // An interrupt message is a 32-bit write of the vector's data to
        // its address, little-endian like everything on this bus, and
        // marked with who sent it, as DMA is.
        std::array data = LittleEndianBytes(message.data);
        tlm::tlm_generic_payload transaction;
        SetUpAccess(transaction, tlm::TLM_WRITE_COMMAND, message.address, data);
        const AsFromRequester from_this_function{transaction, requester_id_};
        sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
        to_host->b_transport(transaction, delay);
        // Nobody answering is what the bus calls a master abort.
        if (transaction.get_response_status() ==
            tlm::TLM_ADDRESS_ERROR_RESPONSE) {
          registers_.NoteMasterAbort();
        }
      }
    }
  }

  sc_core::sc_signal<bool> tied_low_{"tied_low"};
  PcieEndpointRegisters registers_;
  // Who the function is on the link, as of the host's last configuration
  // write (a debugger's do not count): bus 0, device 0, function 0 until
  // the first.
  std::uint16_t requester_id_ = 0;
  // Messages waiting to go up the link, oldest first.
  std::deque<PcieEndpointRegisters::Message> outbox_;
  sc_core::sc_event send_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_PCIE_ENDPOINT_H_
