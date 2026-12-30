#ifndef SOCPUPPET_MODELS_TENSOR_ENGINE_H_
#define SOCPUPPET_MODELS_TENSOR_ENGINE_H_

#include <cstdint>
#include <optional>
#include <span>
#include <vector>

#include <systemc>
#include <tlm_utils/simple_initiator_socket.h>

#include "socpuppet/core/tensor_engine_logic.h"
#include "socpuppet/core/tensor_operations.h"
#include "socpuppet/models/command_device.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/models/socket_memory.h"
#include "socpuppet/models/tie_low.h"

namespace socpuppet {

// 🎭 The tensor engine of socpuppet's accelerator card: the behavioral NPU.
// The card's CPU writes a list of steps into the card's memory and tells
// the engine where it is, and the engine carries the steps out with the
// operations it was given. This is the SystemC wrapper, and the logic is
// in TensorEngineLogic.
//
// `cpu` is its register block and `irq` its interrupt line (see
// CommandDevice). `local` is how it reads and writes the card's memory,
// and `remote` how it reaches other cards' memory, through the card's
// scale-up port. A step that waits for a word looks at it again every
// kLookAgainNs of simulated time. As `reset`, the card's reset, rises, the
// engine is as at power-on.
class TensorEngine : public CommandDevice<TensorEngineLogic>, private Pause {
 public:
  tlm_utils::simple_initiator_socket<TensorEngine> local{"local"};
  tlm_utils::simple_initiator_socket<TensorEngine> remote{"remote"};
  sc_core::sc_in<bool> reset{"reset"};

  // How long a step that waits for a word lets pass before it looks at the
  // word again: long enough that looking costs little, and short beside
  // anything a card's firmware waits for.
  static constexpr double kLookAgainNs = 1e6 / kToAMillisecond;

  explicit TensorEngine(const sc_core::sc_module_name& name)
      : CommandDevice(name, logic_) {
    SC_METHOD(Reset);
    sensitive << reset.pos();
    dont_initialize();
  }

  void before_end_of_elaboration() override {
    TieLowIfUnconnected(reset, tied_low_);
  }

  // Has `operations` work out every step from now on. Until it is called
  // the engine has no operations at all, and every step fails.
  void SetOperations(TensorOperations& operations) {
    once_set_.operations = &operations;
  }

  // Whether the engine is broken: it hangs with every list it is given from
  // then on, and no reset mends it.
  bool Broken() const { return logic_.Broken(); }
  void SetBroken(bool broken) { logic_.SetBroken(broken); }

 private:
  void Reset() {
    logic_.Reset();
    LineMayHaveChanged();
  }

  // The operations that were set, or none: the logic is given these when
  // it is built, before Python has set any.
  struct OperationsOnceSet : TensorOperations {
    std::optional<std::vector<std::uint8_t>> Perform(
        std::uint32_t operation,
        std::span<const std::span<const std::uint8_t>> operands,
        std::span<const std::uint32_t> parameters) override {
      if (operations == nullptr) return std::nullopt;
      return operations->Perform(operation, operands, parameters);
    }
    std::optional<EngineFailure> Failure() const override {
      return operations == nullptr ? std::nullopt : operations->Failure();
    }
    TensorOperations* operations = nullptr;
  };

  // A wait between two looks at a word: the engine's process is the
  // command device's own thread, which may wait.
  void Awhile() override {
    wait(sc_core::sc_time(kLookAgainNs, sc_core::SC_NS));
  }

  // The card's memory, as the logic reaches it.
  SocketMemory<tlm_utils::simple_initiator_socket<TensorEngine>> memory_{local};
  // The other cards' memory, as the logic reaches it.
  SocketPeers<tlm_utils::simple_initiator_socket<TensorEngine>> peers_{remote};
  OperationsOnceSet once_set_;
  TensorEngineLogic logic_{memory_, peers_, once_set_, *this};
  sc_core::sc_signal<bool> tied_low_{"tied_low"};
};

}  // namespace socpuppet

#endif  // SOCPUPPET_MODELS_TENSOR_ENGINE_H_
