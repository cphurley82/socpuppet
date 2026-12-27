#ifndef SPIKES_HEXAGON_ENGINE_HEXAGON_ENGINE_H_
#define SPIKES_HEXAGON_ENGINE_HEXAGON_ENGINE_H_

#include <cstdint>
#include <memory>
#include <string>

#include <systemc>
#include <tlm>

namespace spike {

// How the engine's Hexagon is made.
struct HexagonChoices {
  // The core's revision, as QBox names it: "v68", "v73" and so on.
  std::string revision = "v73";
  // How many hardware threads the core has, each with an HVX context.
  unsigned threads = 1;
  // One simulated instruction packet takes 2^shift ns, for a core that
  // counts them for time.
  int icount_shift = 0;
  // Each hardware thread on a host thread of its own, keeping time by the
  // wall and not by counting: QBox's other configuration.
  bool host_threads = false;
  // More for QEMU's command line, such as "-d in_asm,int" for a trace.
  std::string qemu_args;
};

// QBox's Hexagon as the card's tensor engine might be: a DSP that runs a
// program (firmware/) which takes the tensor engine's own descriptors.
// To the platform it is what the tensor engine is: registers at `cpu` (the
// October spike's doorbell, spikes/npu/doorbell.h), a way into the card's
// memory at `local`, and an interrupt at `irq`.
//
// The core's bus, inside:
//
//   0x0000_0000  the card's memory, out through `local`
//   0xF000_0000  the engine's own memory, 1 MiB, where its program is
//   0xF100_0000  the doorbell's face to the core
//   0xF200_0000  the L2VIC, the core's interrupt controller, whose input 1
//                is the doorbell's kick
//
// QBox's headers stay in hexagon_engine.cpp, as they do in qbox_cpu.cpp.
class HexagonEngine : public sc_core::sc_module {
 public:
  tlm::tlm_initiator_socket<> local{"local"};
  tlm::tlm_target_socket<> cpu{"cpu"};
  sc_core::sc_out<bool> irq{"irq"};

  HexagonEngine(const sc_core::sc_module_name& name,
                const HexagonChoices& choices, const std::string& program);
  ~HexagonEngine() override;

 private:
  void PassTheKickOn();

  struct Inside;
  std::unique_ptr<Inside> inside_;
};

}  // namespace spike

#endif  // SPIKES_HEXAGON_ENGINE_HEXAGON_ENGINE_H_
