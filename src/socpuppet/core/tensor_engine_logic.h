#ifndef SOCPUPPET_CORE_TENSOR_ENGINE_LOGIC_H_
#define SOCPUPPET_CORE_TENSOR_ENGINE_LOGIC_H_

#include <cstdint>
#include <optional>
#include <span>

#include "socpuppet/core/command_status.h"
#include "socpuppet/core/memory_port.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/core/tensor_operations.h"

namespace socpuppet {

// How the tensor engine lets time pass while a step waits for a word of its
// card's memory: what the step waits for, another card's add across the
// scale-up link, comes meanwhile. In SystemC it is a wait of simulated
// time.
class Pause {
 public:
  // How many pauses there are to a millisecond: one takes a microsecond.
  static constexpr std::uint32_t kToAMillisecond = 1000;

  virtual ~Pause() = default;
  virtual void Awhile() = 0;
};

// What the accelerator card's tensor engine does, with no simulator
// attached: the registers the card's CPU talks to, and, when told to run,
// a list of steps in the card's memory, one after the other. Each step is
// a descriptor (regs/tensor_descriptor.rdl): an operation, its operands
// and where its result goes, all tensors in the card's memory. The engine
// reads the operands, has its TensorOperations work out the result, and
// writes it. A step's tensors may instead be in another card's memory,
// reached through the card's scale-up port (PeerMemory), and a step may
// be one of the engine's own atomics on a word, here or there, or its wait
// for a word of its own memory to be big enough, which pauses (Pause)
// until another card has added to it. It fits the
// CommandLogic concept, so its SystemC shell is a
// CommandDevice, as the DMA engine's is.
//
// 🎭 It is the behavioral NPU the NPU spike chose
// (docs/history/npu-spike.md): no MAC array, no instructions, no cycles.
// The arithmetic is done by whoever implements TensorOperations.
class TensorEngineLogic {
 public:
  // The longest operand or result a step may name: 256 MiB, an 8192 by
  // 8192 matrix of floats. A small language model's table of embeddings is
  // longer than 64 MiB (SmolLM2-135M's is 113 MB), and 128 MiB would leave
  // no room for its next size up (SmolLM2-360M's, 189 MB).
  // Nothing in a descriptor says the firmware is being reasonable, and the
  // engine copies an operand whole before the operation sees it, unless
  // the card's memory shows its bytes where they lie (MemoryPort::View). A
  // result is made whole before it is written. The standard operations are
  // held to the same (_LONGEST_TENSOR, in
  // python/socpuppet/tensor_operations.py).
  static constexpr std::uint32_t kLargestTensor = 256U * 1024U * 1024U;
  TensorEngineLogic(MemoryPort& memory, PeerMemory& peers,
                    TensorOperations& operations, Pause& pause);

  // Reads and writes of the register block, by the CPU. Each returns false,
  // and touches nothing, if the access is refused.
  bool ReadRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteRegister(std::uint64_t offset, std::span<const std::uint8_t> in);

  // Runs the list the command register was last told to, if it has not
  // been run yet, and then one it is told to meanwhile, as it can be once a
  // reset has stopped the first: a CommandDevice hears no command while it is
  // in here. Returns whether there was anything to do.
  bool CarryOut();

  // Whether the engine is asking for its CPU's attention.
  bool Interrupting() const;

  // The card has been reset: the registers are as at power-on. A list being
  // carried out stops, saying nothing of how it went: at the next look of a
  // step that waits, or once an access under way to another card is over,
  // and it writes nothing more. The CPU resets the engine alone in the same
  // way, and holds it so, with the RESET register.
  void Reset();

  // Whether the engine is broken: it hangs with every list it is given from
  // then on, and no reset mends it.
  bool Broken() const { return broken_; }
  void SetBroken(bool broken) { broken_ = broken; }

 private:
  // A list to run, as the registers said when it was given.
  struct Job {
    std::uint32_t list_address;
    std::uint32_t list_length;
  };

  // Where a step's tensor is: the card's own memory, or a peer's window.
  struct Place {
    std::optional<std::uint16_t> peer;
    std::uint32_t address;
  };

  // Whether the engine has failed as `failure` says, and not been reset since.
  bool Is(EngineFailure failure) const { return failure_ == failure; }

  // Fails as an operation asked. Returns the step's fault, which is NONE for
  // a failure that says nothing of the step.
  std::uint32_t Fail(EngineFailure failure);

  // What the engine says of being alive: where it is in its list.
  std::uint32_t Progress() const;

  // Carries out a list's steps, one after the other, until one cannot be.
  // Returns whether every one was. It has a job of its own: the registers may
  // hold the next one, once a reset has come.
  bool Run(Job job);

  // Carries out the step whose descriptor is at `descriptor`. Each returns
  // why it could not be (TENSOR_ENGINE_FAULT_*), or NONE.
  std::uint32_t Step(std::uint64_t descriptor);
  std::uint32_t Atomically(ScaleUpAtomicOperation operation,
                           std::span<const std::uint8_t> descriptor,
                           const Place& word, const Place& result);
  std::uint32_t WaitFor(std::span<const std::uint8_t> descriptor,
                        const Place& word, const Place& result);
  std::uint32_t Read(const Place& place, std::span<std::uint8_t> out);
  std::uint32_t Write(const Place& place, std::span<const std::uint8_t> in);

  MemoryPort& memory_;
  PeerMemory& peers_;
  TensorOperations& operations_;
  Pause& pause_;
  CommandStatus status_;
  Job job_{};
  std::uint32_t list_address_ = 0;
  std::uint32_t list_length_ = 0;
  // Which step of the last list failed, if one did, and why.
  std::uint32_t failed_at_ = 0;
  std::uint32_t fault_ = 0;
  // Which step of the list under way the engine is at, and how many pauses
  // the list has had.
  std::uint32_t step_ = 0;
  std::uint32_t pauses_ = 0;
  // Whether the CPU has asked for the list under way to be stopped.
  bool abort_asked_ = false;
  // Whether the engine has been reset since the last list was begun.
  bool reset_since_begun_ = false;
  // Whether the CPU holds the engine in reset.
  bool held_in_reset_ = false;
  // How the engine has failed, until it is reset. One that is deaf is not
  // here: it is still at its step.
  std::optional<EngineFailure> failure_;
  bool broken_ = false;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_TENSOR_ENGINE_LOGIC_H_
