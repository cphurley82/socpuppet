#include "spikes/hexagon-engine/hexagon_engine.h"

#include <cstdint>
#include <fstream>
#include <iterator>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include <cci_configuration>
#include <hexagon.h>
#include <hexagon_globalreg.h>
#include <hexagon_tlb.h>
#include <qemu-instance.h>
#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/models/memory.h"
#include "spikes/npu/doorbell_module.h"
#include "tests/cpp/support/bus_driver.h"

namespace spike {

namespace {

constexpr std::uint64_t kProgramBase = 0xF000'0000;
constexpr std::uint64_t kProgramSize = 0x10'0000;
constexpr std::uint64_t kDoorbellBase = 0xF100'0000;
constexpr std::uint64_t kL2vicBase = 0xF200'0000;
constexpr std::uint64_t kL2vicSize = 0x1000;
// Which of the L2VIC's inputs the doorbell's kick is: firmware/engine.c's.
constexpr int kKick = 1;

void Configure(const std::string& path, const HexagonChoices& choices) {
  cci::cci_broker_handle broker = cci::cci_get_broker();
  const auto set = [&](const std::string& parameter,
                       const cci::cci_value& value) {
    broker.set_preset_cci_value(path + "." + parameter, value);
  };
  if (choices.host_threads) {
    set("instance.tcg_mode", cci::cci_value(std::string("MULTI")));
    set("instance.sync_policy",
        cci::cci_value(std::string("multithread-unconstrained")));
  } else {
    set("instance.tcg_mode", cci::cci_value(std::string("COROUTINE")));
    set("instance.sync_policy", cci::cci_value(std::string("tlm2")));
    set("instance.icount", cci::cci_value(true));
    set("instance.icount_mips_shift", cci::cci_value(choices.icount_shift));
  }
  set("global_registers.dsp_arch", cci::cci_value(choices.revision));
  set("global_registers.hexagon_start_addr",
      cci::cci_value(static_cast<std::uint32_t>(kProgramBase)));
  for (unsigned thread = 0; thread < choices.threads; ++thread) {
    const std::string core = "core" + std::to_string(thread) + ".";
    set(core + "dsp_arch", cci::cci_value(choices.revision));
    set(core + "hexagon_num_threads", cci::cci_value(choices.threads));
    set(core + "hvx_contexts", cci::cci_value(choices.threads));
    // The first thread runs out of reset and starts the others.
    set(core + "start_powered_off", cci::cci_value(thread != 0));
  }
  set("instance.qemu_args", cci::cci_value(choices.qemu_args));
  set("log_level", cci::cci_value(0));
}

// The core's bus: each hardware thread's accesses, sent on by address.
class CoreBus : public sc_core::sc_module {
 public:
  using FromThread = tlm_utils::simple_target_socket_tagged<CoreBus>;
  using Out = tlm_utils::simple_initiator_socket_tagged<CoreBus>;

  sc_core::sc_vector<FromThread> from_thread{"from_thread"};
  Out card{"card"};
  Out program{"program"};
  Out doorbell{"doorbell"};
  Out l2vic{"l2vic"};

  CoreBus(const sc_core::sc_module_name& name, unsigned threads)
      : sc_module(name) {
    from_thread.init(threads);
    for (unsigned thread = 0; thread < threads; ++thread) {
      FromThread& in = from_thread[thread];
      const int tag = static_cast<int>(thread);
      in.register_b_transport(this, &CoreBus::b_transport, tag);
      in.register_get_direct_mem_ptr(this, &CoreBus::get_direct_mem_ptr, tag);
      in.register_transport_dbg(this, &CoreBus::transport_dbg, tag);
    }
  }

 private:
  struct Way {
    Out& out;
    std::uint64_t base;
  };
  Way To(std::uint64_t address) {
    if (address >= kL2vicBase) return {l2vic, kL2vicBase};
    if (address >= kDoorbellBase) return {doorbell, kDoorbellBase};
    if (address >= kProgramBase) return {program, kProgramBase};
    return {card, 0};
  }

  void b_transport(int, tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& delay) {
    const std::uint64_t address = transaction.get_address();
    const Way way = To(address);
    transaction.set_address(address - way.base);
    way.out->b_transport(transaction, delay);
    transaction.set_address(address);
  }
  unsigned transport_dbg(int, tlm::tlm_generic_payload& transaction) {
    const std::uint64_t address = transaction.get_address();
    const Way way = To(address);
    transaction.set_address(address - way.base);
    const unsigned moved = way.out->transport_dbg(transaction);
    transaction.set_address(address);
    // As qbox_cpu.cpp says: QBox looks at the response status.
    if (moved == transaction.get_data_length()) {
      transaction.set_response_status(tlm::TLM_OK_RESPONSE);
    }
    return moved;
  }
  bool get_direct_mem_ptr(int, tlm::tlm_generic_payload& transaction,
                          tlm::tlm_dmi& dmi) {
    const std::uint64_t address = transaction.get_address();
    const Way way = To(address);
    transaction.set_address(address - way.base);
    const bool granted = way.out->get_direct_mem_ptr(transaction, dmi);
    transaction.set_address(address);
    dmi.set_start_address(dmi.get_start_address() + way.base);
    dmi.set_end_address(dmi.get_end_address() + way.base);
    return granted;
  }
};

}  // namespace

struct HexagonEngine::Inside {
  Inside(HexagonEngine& engine, const HexagonChoices& choices,
         const std::string& path)
      : bus("bus", choices.threads) {
    global_registers.set_l2vic(&l2vic);
    for (unsigned thread = 0; thread < choices.threads; ++thread) {
      const std::string name = "core" + std::to_string(thread);
      cores.push_back(std::make_unique<qemu_cpu_hexagon>(
          name.c_str(), instance, &global_registers, &l2vic, &tlb));
      cores.back()->socket.bind(bus.from_thread[thread]);
    }
    // The L2VIC's outputs are the core's first eight interrupts. QEMU's
    // own Hexagon machine gives them to thread 0 too.
    for (int line = 0; line < 8; ++line) {
      l2vic.irq_out[line].bind(cores.front()->irq_in[line]);
    }
    bus.card.bind(engine.local);
    bus.program.bind(program.socket);
    bus.doorbell.bind(doorbell.accelerator);
    bus.l2vic.bind(l2vic.socket);
    fast_l2vic.bind(l2vic.socket_fast);
    engine.cpu.bind(doorbell.cpu);
    doorbell.irq(engine.irq);
    doorbell.kick(kick);

    std::ifstream file(path, std::ios::binary);
    if (!file) throw std::runtime_error("No Hexagon program at " + path);
    const std::vector<std::uint8_t> image(std::istreambuf_iterator<char>(file),
                                          {});
    DebugWrite(program, 0, image);
  }

  QemuInstanceManager manager{"manager"};
  QemuInstance instance{"instance", &manager, QemuInstance::Target::HEXAGON};
  hexagon_globalreg global_registers{"global_registers", instance};
  hexagon_tlb tlb{"tlb", instance};
  hexagon_l2vic l2vic{"l2vic", instance};
  std::vector<std::unique_ptr<qemu_cpu_hexagon>> cores;
  CoreBus bus;
  socpuppet::Memory program{"program", kProgramSize};
  Doorbell doorbell{"doorbell"};
  sc_core::sc_signal<bool> kick{"kick"};
  tlm_utils::simple_initiator_socket<Inside> fast_l2vic{"fast_l2vic"};
};

HexagonEngine::HexagonEngine(const sc_core::sc_module_name& name,
                             const HexagonChoices& choices,
                             const std::string& program)
    : sc_module(name) {
  Configure(this->name(), choices);
  inside_ = std::make_unique<Inside>(*this, choices, program);
  SC_METHOD(PassTheKickOn);
  sensitive << inside_->kick;
  dont_initialize();
}

HexagonEngine::~HexagonEngine() = default;

void HexagonEngine::PassTheKickOn() {
  inside_->l2vic.irq_in[kKick]->write(inside_->kick.read());
}

}  // namespace spike
