#include "socpuppet/models/dsp_core.h"

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>

#include <cci_configuration>
#include <hexagon-l2vic.h>
#include <hexagon.h>
#include <hexagon_globalreg.h>
#include <hexagon_tlb.h>
#include <qemu-instance.h>
#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/models/qbox_bus.h"
#include "socpuppet/models/tie_low.h"

namespace socpuppet {

namespace {

// How many bytes of the core's addresses its interrupt controller takes.
constexpr std::uint64_t kInterruptControllerSize = 0x1000;

// QBox's components are configured by CCI parameters, which have to be
// given values, by name, before each is built. `path` is the core's.
void Configure(const std::string& path, std::uint32_t reset_vector) {
  cci::cci_broker_handle broker = cci::cci_get_broker();
  const auto set = [&](const std::string& parameter,
                       const cci::cci_value& value) {
    broker.set_preset_cci_value(path + "." + parameter, value);
  };
  // QBox's repeatable configuration, as in qbox_cpu.cpp: a coroutine on
  // SystemC's thread, kept in step by its quantum, counting instructions
  // for time.
  set("qemu.tcg_mode", cci::cci_value(std::string("COROUTINE")));
  set("qemu.sync_policy", cci::cci_value(std::string("tlm2")));
  set("qemu.icount", cci::cci_value(true));
  // An instruction is 2^0 = 1 ns of simulated time, a core at about 1 GHz.
  set("qemu.icount_mips_shift", cci::cci_value(0));
  // The revision of the architecture: the one the firmware is built for
  // (cmake/DspFirmware.cmake).
  const std::string revision = "v73";
  set("global_registers.dsp_arch", cci::cci_value(revision));
  set("global_registers.hexagon_start_addr", cci::cci_value(reset_vector));
  set("core.dsp_arch", cci::cci_value(revision));
  set("core.hexagon_num_threads", cci::cci_value(1));
  set("core.hvx_contexts", cci::cci_value(1));
  // The matrix unit is a program of its own that QEMU would load, and that
  // is not open. There are to be none of it, and QEMU warns of that unless
  // the program has a name.
  set("core.num_coproc_instance", cci::cci_value(0));
  set("core.coproc", cci::cci_value(std::string("none")));
  // No warnings of QBox's, which says what it does as warnings
  // (qbox_cpu.cpp).
  set("log_level", cci::cci_value(0));
}

}  // namespace

// QBox's core, the QEMU it runs in and the two blocks beside it, the TLB
// and the interrupt controller (the architecture's L2VIC), with what it
// takes to fit their outside to ours: the core's bus is parted into what is
// for its interrupt controller and what is for the platform.
struct DspCore::Core {
  // Configure() must have been called for `dsp` first.
  Core(DspCore& dsp, std::uint64_t interrupt_controller)
      : interrupt_controller_(interrupt_controller), bus_(dsp.socket) {
    from_core_.register_b_transport(this, &Core::b_transport);
    from_core_.register_get_direct_mem_ptr(this, &Core::get_direct_mem_ptr);
    from_core_.register_transport_dbg(this, &Core::transport_dbg);
    to_bus_.register_invalidate_direct_mem_ptr(
        this, &Core::invalidate_direct_mem_ptr);
    core_.socket.bind(from_core_);
    to_bus_.bind(bus_.from_core);
    to_controller_.bind(controller_.socket);
    // The controller's other way in, for a program in a hurry, which has
    // to be bound to something.
    unused_.bind(controller_.socket_fast);
    global_registers_.set_l2vic(&controller_);
    for (std::size_t line = 0; line < core_.irq_in.size(); ++line) {
      controller_.irq_out[line].bind(core_.irq_in[line]);
    }
  }

  // The interrupt controller has a reset of its own in QBox, and in the
  // hardware shares the core's.
  void SetReset(bool high) {
    core_.reset->write(high);
    controller_.reset->write(high);
  }
  void SetInterrupt(std::size_t input, bool high) {
    controller_.irq_in[input]->write(high);
  }
  void InvalidateDirectMemory(sc_dt::uint64 start, sc_dt::uint64 end) {
    bus_.InvalidateDirectMemory(start, end);
  }

 private:
  bool IsTheControllers(const tlm::tlm_generic_payload& transaction) const {
    const std::uint64_t address = transaction.get_address();
    return address >= interrupt_controller_ &&
           address - interrupt_controller_ < kInterruptControllerSize;
  }

  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& delay) {
    if (!IsTheControllers(transaction)) {
      to_bus_->b_transport(transaction, delay);
      return;
    }
    transaction.set_address(transaction.get_address() - interrupt_controller_);
    to_controller_->b_transport(transaction, delay);
  }
  bool get_direct_mem_ptr(tlm::tlm_generic_payload& transaction,
                          tlm::tlm_dmi& dmi) {
    if (!IsTheControllers(transaction)) {
      return to_bus_->get_direct_mem_ptr(transaction, dmi);
    }
    dmi.set_start_address(interrupt_controller_);
    dmi.set_end_address(interrupt_controller_ + kInterruptControllerSize - 1);
    return false;
  }
  // A look at memory from outside, such as a debugger's. It finds no
  // interrupt controller.
  unsigned transport_dbg(tlm::tlm_generic_payload& transaction) {
    return IsTheControllers(transaction) ? 0
                                         : to_bus_->transport_dbg(transaction);
  }
  void invalidate_direct_mem_ptr(sc_dt::uint64 start, sc_dt::uint64 end) {
    from_core_->invalidate_direct_mem_ptr(start, end);
  }

  std::uint64_t interrupt_controller_;
  tlm_utils::simple_target_socket<Core> from_core_{"core_side"};
  tlm_utils::simple_initiator_socket<Core> to_bus_{"to_bus"};
  tlm_utils::simple_initiator_socket<Core> to_controller_{"to_controller"};
  tlm_utils::simple_initiator_socket<Core> unused_{"unused"};
  QboxBus<decltype(DspCore::socket)> bus_;
  QemuInstanceManager manager_{"qemu_manager"};
  QemuInstance instance_{"qemu", &manager_, QemuInstance::Target::HEXAGON};
  hexagon_globalreg global_registers_{"global_registers", instance_};
  hexagon_tlb tlb_{"tlb", instance_};
  hexagon_l2vic controller_{"interrupt_controller", instance_};
  qemu_cpu_hexagon core_{"core", instance_, &global_registers_, &controller_,
                         &tlb_};
};

DspCore::DspCore(const sc_core::sc_module_name& name,
                 const DspCoreConfig& config)
    : sc_module(name), core_(MakeCore(*this, config)) {
  socket.register_invalidate_direct_mem_ptr(
      this, &DspCore::invalidate_direct_mem_ptr);
  SC_THREAD(OnReset);
  SC_METHOD(OnInterrupts);
  for (const auto& input : irq) sensitive << input;
  dont_initialize();
}

DspCore::~DspCore() = default;

std::unique_ptr<DspCore::Core> DspCore::MakeCore(DspCore& dsp,
                                                 const DspCoreConfig& config) {
  Configure(dsp.name(), config.reset_vector);
  return std::make_unique<Core>(dsp, config.interrupt_controller);
}

void DspCore::before_end_of_elaboration() {
  TieLowIfUnconnected(irq, tied_low_);
  TieLowIfUnconnected(reset, tied_low_);
}

// QBox waits inside a write to its reset, and the line may move meanwhile.
// So it is read again until what was passed on is what it says.
void DspCore::OnReset() {
  for (;;) {
    wait(reset.value_changed_event());
    bool passed_on = false;
    do {
      passed_on = reset.read();
      if (passed_on) in_reset_ = true;
      core_->SetReset(passed_on);
      // By now it has let an access go that was under way.
      if (!passed_on) in_reset_ = false;
      in_reset_changed_.notify(sc_core::SC_ZERO_TIME);
    } while (reset.read() != passed_on);
  }
}

void DspCore::OnInterrupts() {
  for (std::size_t input = 0; input < irq.size(); ++input) {
    if (irq[input].event()) core_->SetInterrupt(input, irq[input].read());
  }
}

void DspCore::invalidate_direct_mem_ptr(sc_dt::uint64 start,
                                        sc_dt::uint64 end) {
  core_->InvalidateDirectMemory(start, end);
}

}  // namespace socpuppet
