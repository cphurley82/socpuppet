#ifndef SOCPUPPET_MODELS_VFIO_USER_HOST_H_
#define SOCPUPPET_MODELS_VFIO_USER_HOST_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/vfio_user_device.h"
#include "socpuppet/models/tie_low.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "socpuppet/platform/transport.h"

namespace socpuppet {

// What a VfioUserHost has counted.
struct VfioUserCounts {
  // The guest's accesses to the function's registers that it refused.
  std::uint64_t refused_accesses = 0;
};

// Opens the device a VfioUserHost serves its function through, at a
// socket, in the shape its parameters say.
using VfioUserDeviceOpener = std::function<std::unique_ptr<VfioUserDevice>(
    const std::string& socket, const VfioUserShape& shape)>;

// 🐧 A QEMU guest as the host of a PCIe function, through vfio-user
// (vfio_user_device.h). It stands where a PCIe endpoint, its link and the
// puppet's root complex would, and hands everything to the guest:
//
//   QEMU's guest ══ socket ══ VfioUserHost ── bar0 ──▶ the function
//                                          ◀── dma ─── its DMA
//                                          ◀── irq ─── its lines
//
// `bar0` carries the guest's register reads and writes in, as they come,
// `dma` the function's accesses to the guest's memory out, and a line of
// `irq` that rises sends the guest that vector. Nothing is served until
// Listen says where.
class VfioUserHost : public sc_core::sc_module {
 public:
  tlm_utils::simple_initiator_socket<VfioUserHost> bar0{"bar0"};
  tlm_utils::simple_target_socket<VfioUserHost> dma{"dma"};
  sc_core::sc_vector<sc_core::sc_in<bool>> irq;

  VfioUserHost(const sc_core::sc_module_name& name, VfioUserShape shape,
               VfioUserDeviceOpener open)
      : sc_module(name),
        irq("irq", shape.vectors),
        shape_(shape),
        open_(std::move(open)) {
    dma.register_b_transport(this, &VfioUserHost::DmaTransport);
    SC_THREAD(Deliver);
    SC_METHOD(SendRisingLines);
    for (sc_core::sc_in<bool>& line : irq) sensitive << line.pos();
    dont_initialize();
  }

  // An interrupt line that nothing is connected to is tied low.
  void before_end_of_elaboration() override {
    TieLowIfUnconnected(irq, tied_low_);
  }

  // Serves the function at the UNIX socket `socket`, where a guest's QEMU
  // connects to it. Called from outside the simulation, once, before it is
  // pumped. Throws std::system_error if the device cannot be opened there.
  void Listen(const std::string& socket) { device_ = open_(socket, shape_); }

  // A descriptor that is readable when the guest has something for the
  // function, which Service takes; -1 until Listen.
  int PollFd() const { return device_ ? device_->PollFd() : -1; }

  // Has what the guest has sent served once the simulation runs, by a
  // thread of the host's own. Called from outside the simulation, between
  // runs, whenever the guest may have sent something.
  void Service() { arrived_.notify(sc_core::SC_ZERO_TIME); }

  const VfioUserCounts& Counts() const { return counts_; }

 private:
  // 💡 The guest's accesses arrive from outside the simulation and are
  // made from inside it, by a thread of the host's own: a transaction
  // needs a process to be made from. The guest waits for each read's
  // answer, so the function's registers say what they say at that moment.
  void Deliver() {
    const RegisterAccess access =
        [this](std::uint64_t offset, std::span<std::uint8_t> data,
               bool is_write) { Make(offset, data, is_write); };
    for (;;) {
      // What came while this was busy with the last found nobody waiting
      // for its notification: serve until nothing is left, then wait.
      while (device_ && device_->Serve(access)) {
      }
      wait(arrived_);
    }
  }

  // 🎓 On a real bus, an access nobody claims is answered by the root
  // complex: a read with all ones, and a write is dropped.
  void Make(std::uint64_t offset, std::span<std::uint8_t> data, bool is_write) {
    if (Transport(bar0,
                  is_write ? tlm::TLM_WRITE_COMMAND : tlm::TLM_READ_COMMAND,
                  offset, data) == tlm::TLM_OK_RESPONSE) {
      return;
    }
    ++counts_.refused_accesses;
    if (!is_write) std::ranges::fill(data, std::uint8_t{0xFF});
  }

  // The function's DMA, to or from the guest's memory.
  void DmaTransport(tlm::tlm_generic_payload& transaction, sc_core::sc_time&) {
    if (!device_) {
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
      return;
    }
    try {
      device_->Dma(transaction.get_address(),
                   {transaction.get_data_ptr(), transaction.get_data_length()},
                   transaction.is_write());
      transaction.set_response_status(tlm::TLM_OK_RESPONSE);
    } catch (const std::system_error&) {
      transaction.set_response_status(tlm::TLM_GENERIC_ERROR_RESPONSE);
    }
  }

  // A line that rises sends its vector, as a PCIe endpoint sends its
  // message.
  void SendRisingLines() {
    if (!device_) return;
    for (std::size_t vector = 0; vector < irq.size(); ++vector) {
      if (irq[vector].posedge()) {
        device_->Interrupt(static_cast<unsigned>(vector));
      }
    }
  }

  VfioUserShape shape_;
  VfioUserDeviceOpener open_;
  std::unique_ptr<VfioUserDevice> device_;
  sc_core::sc_event arrived_;
  VfioUserCounts counts_;
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
};

// Adds VfioUserHost to a registry as `implementation`, with devices from
// `open`. Its parameters are those of a "pcie_endpoint": `vendor_id`,
// `device_id`, `class_code`, `function_size` and `vectors`.
inline void AddVfioUserHost(Registry& registry, std::string implementation,
                            VfioUserDeviceOpener open) {
  registry.Add(
      std::move(implementation),
      [open = std::move(open)](const char* name, Parameters& parameters) {
        const VfioUserShape shape{
            .identity{
                .vendor_id = static_cast<std::uint16_t>(
                    parameters.Required("vendor_id", kFitsIn16Bits)),
                .device_id = static_cast<std::uint16_t>(
                    parameters.Required("device_id", kFitsIn16Bits)),
                .class_code = static_cast<std::uint32_t>(
                    parameters.Required("class_code", kFitsIn24Bits)),
            },
            .function_size = parameters.Required("function_size"),
            .vectors = static_cast<std::uint16_t>(
                parameters.Required("vectors", kInterruptVectors)),
        };
        auto module = std::make_unique<VfioUserHost>(name, shape, open);
        std::vector<Port> ports{
            InitiatorPort("bar0", module->bar0),
            // A function that does no DMA, such as a switch's management
            // function, leaves it unconnected.
            TargetPort("dma", module->dma, /*required=*/false),
        };
        AddNumberedPorts(ports, "irq", 0, module->irq, WireSinkPort);
        return Instance{.module = std::move(module), .ports = std::move(ports)};
      });
}

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_VFIO_USER_HOST_H_
