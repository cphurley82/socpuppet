#ifndef SOCPUPPET_CORE_TENSOR_ENGINE_LOGIC_H_
#define SOCPUPPET_CORE_TENSOR_ENGINE_LOGIC_H_

#include <cstdint>
#include <span>

#include "socpuppet/core/command_status.h"
#include "socpuppet/core/memory_port.h"
#include "socpuppet/core/tensor_operations.h"

namespace socpuppet {

// What the accelerator card's tensor engine does, with no simulator
// attached: the registers the card's CPU talks to, and, when told to run,
// a list of steps in the card's memory, one after the other. Each step is
// a descriptor (regs/tensor_descriptor.rdl): an operation, its operands
// and where its result goes, all tensors in the card's memory. The engine
// reads the operands, has its TensorOperations work out the result, and
// writes it. It fits the CommandLogic concept, so its SystemC shell is a
// CommandDevice, as the DMA engine's is.
//
// 🎭 It is the behavioral NPU the NPU spike chose
// (docs/history/npu-spike.md): no MAC array, no instructions, no cycles.
// The arithmetic is done by whoever implements TensorOperations.
class TensorEngineLogic {
 public:
  // The longest operand a step may name: 64 MiB. Nothing in a descriptor
  // says the firmware is being reasonable, and the engine reads each
  // operand whole before the operation sees it.
  static constexpr std::uint32_t kLargestTensor = 64U * 1024U * 1024U;
  TensorEngineLogic(MemoryPort& memory, TensorOperations& operations);

  // Reads and writes of the register block, by the CPU. Each returns false,
  // and touches nothing, if the access is refused.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in);

  // Runs the list the command register was last told to, if it has not
  // been run yet. Returns whether there was anything to do.
  bool CarryOut();

  // Whether the engine is asking for its CPU's attention.
  bool Interrupting() const { return status_.Interrupting(); }

 private:
  // A list to run, as the registers said when it was given.
  struct Job {
    std::uint32_t list_address;
    std::uint32_t list_length;
  };

  // Carries out a list's steps, one after the other, until one cannot be.
  // Returns whether every one was.
  bool Run(const Job& job);

  // Carries out the step whose descriptor is at `descriptor`. Returns
  // whether it could be.
  bool Step(std::uint32_t descriptor);

  MemoryPort& memory_;
  TensorOperations& operations_;
  CommandStatus status_;
  Job job_{};
  std::uint32_t list_address_ = 0;
  std::uint32_t list_length_ = 0;
  // Which step of the last list failed, if one did.
  std::uint32_t failed_at_ = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_TENSOR_ENGINE_LOGIC_H_
