#include "socpuppet/core/tensor_engine_logic.h"

#include <array>
#include <cstddef>
#include <optional>
#include <vector>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/tensor_descriptor.h"
#include "socpuppet/regs/tensor_engine.h"

namespace socpuppet {

namespace {

// Each register, and each word of a descriptor, is 32 bits wide. Where
// each one is are the register maps' names for them
// (regs/tensor_engine.rdl, regs/tensor_descriptor.rdl), which the driver,
// the firmware and the docs go by as well.
constexpr std::size_t kWordBytes = 4;
// 🎭 What an engine that talks nonsense says: a status that is all of its bits
// at once, and in the registers that say how a list goes, all ones.
constexpr std::uint32_t kEveryStatus = TENSOR_ENGINE_STATUS_BUSY |
                                       TENSOR_ENGINE_STATUS_DONE |
                                       TENSOR_ENGINE_STATUS_ERROR;
constexpr std::uint32_t kAllOnes = 0xFFFF'FFFF;
// The most operands a step may have: as many as a descriptor has room for.
constexpr std::uint32_t kMostOperands =
    TENSOR_DESCRIPTOR_OPERAND_ADDRESS_SIZE / kWordBytes;

// What the engine's FAULT says of a refusal across the scale-up link.
std::uint32_t FaultOf(ScaleUpOutcome outcome) {
  switch (outcome) {
    case ScaleUpOutcome::kDone:
      return TENSOR_ENGINE_FAULT_NONE;
    case ScaleUpOutcome::kOutsideWindow:
      return TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW;
    case ScaleUpOutcome::kNoRoute:
      return TENSOR_ENGINE_FAULT_NO_ROUTE;
    case ScaleUpOutcome::kLinkDown:
      return TENSOR_ENGINE_FAULT_LINK_DOWN;
  }
  return TENSOR_ENGINE_FAULT_STEP;
}

// The engine's own atomics, by the number a descriptor names, if it is
// one of them.
std::optional<ScaleUpAtomicOperation> AtomicNamed(std::uint32_t operation) {
  switch (operation) {
    case TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD:
      return ScaleUpAtomicOperation::kAdd;
    case TENSOR_DESCRIPTOR_OPERATION_COMPARE_AND_SWAP:
      return ScaleUpAtomicOperation::kCompareAndSwap;
    default:
      return std::nullopt;
  }
}

// The word at `offset` of a descriptor read whole.
std::uint32_t WordAt(std::span<const std::uint8_t> descriptor,
                     std::size_t offset) {
  return LoadLittleEndian<std::uint32_t>(
      descriptor.subspan(offset, kWordBytes));
}

// Whether a step of the engine's own is on one word, as each must be: its
// one operand is the word, and its result one word too.
bool OfOneWord(std::span<const std::uint8_t> descriptor) {
  return WordAt(descriptor, TENSOR_DESCRIPTOR_OPERANDS) == 1 &&
         WordAt(descriptor, TENSOR_DESCRIPTOR_OPERAND_LENGTH) == kWordBytes &&
         WordAt(descriptor, TENSOR_DESCRIPTOR_RESULT_LENGTH) == kWordBytes;
}

}  // namespace

TensorEngineLogic::TensorEngineLogic(MemoryPort& memory, PeerMemory& peers,
                                     TensorOperations& operations, Pause& pause)
    : memory_(memory), peers_(peers), operations_(operations), pause_(pause) {}

bool TensorEngineLogic::ReadRegister(std::uint64_t offset,
                                     std::span<std::uint8_t> out) const {
  if (out.size() != kWordBytes) return false;
  const bool nonsense = Is(EngineFailure::kNonsense);
  switch (offset) {
    case TENSOR_ENGINE_COMMAND:
      StoreLittleEndian(std::uint32_t{0}, out);
      break;
    case TENSOR_ENGINE_STATUS:
      StoreLittleEndian(nonsense ? kEveryStatus : status_.Status(), out);
      break;
    case TENSOR_ENGINE_INTERRUPT_ENABLE:
      StoreLittleEndian(status_.InterruptEnable(), out);
      break;
    case TENSOR_ENGINE_LIST_ADDRESS:
      StoreLittleEndian(list_address_, out);
      break;
    case TENSOR_ENGINE_LIST_LENGTH:
      StoreLittleEndian(list_length_, out);
      break;
    case TENSOR_ENGINE_FAILED_AT:
      StoreLittleEndian(nonsense ? kAllOnes : failed_at_, out);
      break;
    case TENSOR_ENGINE_FAULT:
      StoreLittleEndian(nonsense ? kAllOnes : fault_, out);
      break;
    case TENSOR_ENGINE_PROGRESS:
      StoreLittleEndian(nonsense ? kAllOnes : Progress(), out);
      break;
    case TENSOR_ENGINE_RESET:
      StoreLittleEndian(
          std::uint32_t{held_in_reset_ ? TENSOR_ENGINE_RESET_HELD : 0}, out);
      break;
    default:
      return false;
  }
  return true;
}

bool TensorEngineLogic::WriteRegister(std::uint64_t offset,
                                      std::span<const std::uint8_t> in) {
  if (in.size() != kWordBytes) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  if (offset == TENSOR_ENGINE_RESET) {
    const bool hold = (value & TENSOR_ENGINE_RESET_HELD) != 0;
    if (hold) Reset();
    held_in_reset_ = hold;
    return true;
  }
  // The other registers read as Reset() left them for as long as it lasts.
  if (held_in_reset_) return false;
  switch (offset) {
    case TENSOR_ENGINE_COMMAND:
      if (value == TENSOR_ENGINE_COMMAND_ABORT) {
        // An abort is for the list under way: kept while idle, it would
        // stop the next one.
        abort_asked_ = status_.Busy();
        break;
      }
      if (status_.Busy() || failure_ || value != TENSOR_ENGINE_COMMAND_RUN) {
        return false;
      }
      job_ = Job{.list_address = list_address_, .list_length = list_length_};
      abort_asked_ = false;
      status_.Start();
      break;
    case TENSOR_ENGINE_STATUS:
      status_.WriteStatus(value);
      break;
    case TENSOR_ENGINE_INTERRUPT_ENABLE:
      status_.WriteInterruptEnable(value);
      break;
    case TENSOR_ENGINE_LIST_ADDRESS:
      list_address_ = value;
      break;
    case TENSOR_ENGINE_LIST_LENGTH:
      list_length_ = value;
      break;
    default:
      return false;
  }
  return true;
}

bool TensorEngineLogic::Interrupting() const {
  // Nonsense says both that its list is done and that it is not, for good.
  return Is(EngineFailure::kNonsense) ? status_.InterruptEnable() != 0
                                      : status_.Interrupting();
}

// 💡 The beat is the milliseconds that the list's steps have waited. It costs
// a wait one more number to count, and an engine with no list nothing.
std::uint32_t TensorEngineLogic::Progress() const {
  if (!status_.Busy()) return 0;
  const std::uint32_t beat = pauses_ / Pause::kToAMillisecond;
  return (step_ & TENSOR_ENGINE_PROGRESS_STEP_MASK) |
         (beat << TENSOR_ENGINE_PROGRESS_BEAT_SHIFT);
}

bool TensorEngineLogic::CarryOut() {
  if (!status_.Busy() || failure_) return false;
  do {
    reset_since_begun_ = false;
    const bool carried_out = Run(job_);
    if (!reset_since_begun_) {
      // One that hangs is BUSY for good, and no process of the simulator's
      // has anything to do for it.
      if (!Is(EngineFailure::kHung)) status_.Finish(carried_out);
      return true;
    }
    failed_at_ = 0;
    fault_ = TENSOR_ENGINE_FAULT_NONE;
    // 💡 The CPU may be quicker to give the next list than a step that waits
    // is to look up and hear of the reset.
  } while (status_.Busy());
  return true;
}

void TensorEngineLogic::Reset() {
  reset_since_begun_ = true;
  status_ = CommandStatus();
  job_ = {};
  list_address_ = 0;
  list_length_ = 0;
  failed_at_ = 0;
  fault_ = TENSOR_ENGINE_FAULT_NONE;
  abort_asked_ = false;
  held_in_reset_ = false;
  failure_.reset();
}

bool TensorEngineLogic::Run(Job job) {
  failed_at_ = 0;
  fault_ = TENSOR_ENGINE_FAULT_NONE;
  step_ = 0;
  pauses_ = 0;
  if (broken_) {
    Fail(EngineFailure::kHung);
    return false;
  }
  // An empty list is more likely a mistake in the firmware than something
  // it meant, as a copy of nothing is to the DMA engine.
  if (job.list_length == 0) {
    fault_ = TENSOR_ENGINE_FAULT_STEP;
    return false;
  }
  for (; step_ < job.list_length; ++step_) {
    // An access to another card can take time, and the CPU ask for an abort
    // or a reset meanwhile. In 64 bits: past the end of the 32-bit map is
    // nowhere, and not its start.
    fault_ = abort_asked_ || reset_since_begun_
                 ? TENSOR_ENGINE_FAULT_ABORTED
                 : Step(job.list_address +
                        (std::uint64_t{step_} * TENSOR_DESCRIPTOR_SIZE));
    if (fault_ != TENSOR_ENGINE_FAULT_NONE) {
      failed_at_ = step_;
      return false;
    }
    if (failure_) return false;
  }
  return true;
}

std::uint32_t TensorEngineLogic::Fail(EngineFailure failure) {
  if (failure == EngineFailure::kDeaf) {
    while (!reset_since_begun_) {
      pause_.Awhile();
      ++pauses_;
    }
    return TENSOR_ENGINE_FAULT_ABORTED;
  }
  failure_ = failure;
  return failure == EngineFailure::kTrapped ? TENSOR_ENGINE_FAULT_TRAPPED
                                            : TENSOR_ENGINE_FAULT_NONE;
}

std::uint32_t TensorEngineLogic::Read(const Place& place,
                                      std::span<std::uint8_t> out) {
  // A step has several operands, and a reset may come as one is read.
  if (reset_since_begun_) return TENSOR_ENGINE_FAULT_ABORTED;
  if (place.peer) return FaultOf(peers_.Read(*place.peer, place.address, out));
  return memory_.Read(place.address, out) ? TENSOR_ENGINE_FAULT_NONE
                                          : TENSOR_ENGINE_FAULT_STEP;
}

std::uint32_t TensorEngineLogic::Write(const Place& place,
                                       std::span<const std::uint8_t> in) {
  // What the list read before a reset is no more to be written than its next
  // step is to be begun.
  if (reset_since_begun_) return TENSOR_ENGINE_FAULT_ABORTED;
  if (place.peer) return FaultOf(peers_.Write(*place.peer, place.address, in));
  return memory_.Write(place.address, in) ? TENSOR_ENGINE_FAULT_NONE
                                          : TENSOR_ENGINE_FAULT_STEP;
}

std::uint32_t TensorEngineLogic::Step(std::uint64_t descriptor) {
  std::array<std::uint8_t, TENSOR_DESCRIPTOR_SIZE> words{};
  if (!memory_.Read(descriptor, words)) return TENSOR_ENGINE_FAULT_STEP;
  const std::uint32_t operands = WordAt(words, TENSOR_DESCRIPTOR_OPERANDS);
  const std::uint32_t result_length =
      WordAt(words, TENSOR_DESCRIPTOR_RESULT_LENGTH);
  const std::uint32_t remote = WordAt(words, TENSOR_DESCRIPTOR_REMOTE);
  const auto peer =
      static_cast<std::uint16_t>(remote & TENSOR_DESCRIPTOR_REMOTE_PEER_MASK);
  // Where a tensor is, if the REMOTE bit `bit` says whether it is the
  // peer's.
  const auto place = [&](std::uint32_t bit, std::uint32_t address) {
    return Place{
        .peer = (remote & bit) != 0 ? std::optional{peer} : std::nullopt,
        .address = address,
    };
  };
  const Place result = place(TENSOR_DESCRIPTOR_REMOTE_RESULT,
                             WordAt(words, TENSOR_DESCRIPTOR_RESULT_ADDRESS));
  const Place word = place(1U << TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT,
                           WordAt(words, TENSOR_DESCRIPTOR_OPERAND_ADDRESS));
  if (const std::optional<ScaleUpAtomicOperation> atomic =
          AtomicNamed(WordAt(words, TENSOR_DESCRIPTOR_OPERATION))) {
    return Atomically(*atomic, words, word, result);
  }
  if (WordAt(words, TENSOR_DESCRIPTOR_OPERATION) ==
      TENSOR_DESCRIPTOR_OPERATION_WAIT) {
    return WaitFor(words, word, result);
  }
  if (operands > kMostOperands || result_length > kLargestTensor) {
    return TENSOR_ENGINE_FAULT_STEP;
  }
  // Each operand's bytes: where they lie, from a memory of the card's own
  // that shows them, and a copy of them otherwise.
  std::vector<std::span<const std::uint8_t>> handed(operands);
  std::vector<std::vector<std::uint8_t>> copied(operands);
  for (std::uint32_t index = 0; index < operands; ++index) {
    const std::uint32_t length =
        WordAt(words, TENSOR_DESCRIPTOR_OPERAND_LENGTH + (index * kWordBytes));
    if (length > kLargestTensor) return TENSOR_ENGINE_FAULT_STEP;
    const Place operand =
        place((1U << index) << TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT,
              WordAt(words,
                     TENSOR_DESCRIPTOR_OPERAND_ADDRESS + (index * kWordBytes)));
    if (!operand.peer) handed[index] = memory_.View(operand.address, length);
    if (!handed[index].empty()) continue;
    copied[index].resize(length);
    if (const std::uint32_t fault = Read(operand, copied[index]);
        fault != TENSOR_ENGINE_FAULT_NONE) {
      return fault;
    }
    handed[index] = copied[index];
  }
  std::array<std::uint32_t, TENSOR_DESCRIPTOR_PARAMETER_SIZE / kWordBytes>
      parameters{};
  for (std::size_t index = 0; index < parameters.size(); ++index) {
    parameters[index] =
        WordAt(words, TENSOR_DESCRIPTOR_PARAMETER + (index * kWordBytes));
  }
  // The operands may be another card's, and a reset have come meanwhile: what
  // the operation does to the engine would be done to one that is well.
  if (reset_since_begun_) return TENSOR_ENGINE_FAULT_ABORTED;
  const auto answer = operations_.Perform(
      WordAt(words, TENSOR_DESCRIPTOR_OPERATION), handed, parameters);
  if (const auto failure = operations_.Failure()) return Fail(*failure);
  if (!answer || answer->size() != result_length) {
    return TENSOR_ENGINE_FAULT_STEP;
  }
  return Write(result, *answer);
}

// 🎓 An atomic is a step like another: its one operand is the word, and its
// result the word's old value. What it adds, or swaps in and expects, is in
// its parameters.
std::uint32_t TensorEngineLogic::Atomically(
    ScaleUpAtomicOperation operation, std::span<const std::uint8_t> descriptor,
    const Place& word, const Place& result) {
  const std::uint32_t operand = WordAt(descriptor, TENSOR_DESCRIPTOR_PARAMETER);
  const std::uint32_t compare =
      WordAt(descriptor, TENSOR_DESCRIPTOR_PARAMETER + kWordBytes);
  if (!OfOneWord(descriptor)) return TENSOR_ENGINE_FAULT_STEP;
  // The word's old value is only known once the word has changed, so whether
  // it has anywhere to go is asked first: the place is read, and written with
  // what was there, since a ROM can be read as well. 💡 Not so in a peer's
  // window, where a write could undo what another card has just written: what
  // a window lets be read, it lets be written.
  std::array<std::uint8_t, kWordBytes> was_there{};
  std::uint32_t fault = Read(result, was_there);
  if (fault == TENSOR_ENGINE_FAULT_NONE && !result.peer) {
    fault = Write(result, was_there);
  }
  if (fault != TENSOR_ENGINE_FAULT_NONE) return fault;
  // The place may be another card's, and a reset have come meanwhile.
  if (reset_since_begun_) return TENSOR_ENGINE_FAULT_ABORTED;
  std::uint32_t old = 0;
  if (word.peer) {
    const ScaleUpOutcome outcome = peers_.Atomic(
        *word.peer, word.address, operation, operand, compare, old);
    if (outcome != ScaleUpOutcome::kDone) return FaultOf(outcome);
  } else {
    // 💡 Nothing else moves while the engine works, in the card's own
    // memory: its read and write are one step.
    std::array<std::uint8_t, kWordBytes> was{};
    if (!memory_.Read(word.address, was)) return TENSOR_ENGINE_FAULT_STEP;
    old = LoadLittleEndian<std::uint32_t>(was);
    if (!memory_.Write(word.address, LittleEndianBytes(AfterAtomic(
                                         operation, old, operand, compare)))) {
      return TENSOR_ENGINE_FAULT_STEP;
    }
  }
  return Write(result, LittleEndianBytes(old));
}

// 🎓 A wait is how a card's program waits for another card's: the other
// adds to a word of this card's memory across the link, and this one
// waits until the word is big enough, pausing between looks. A GPU's
// collectives wait on flags in their memory in the same way.
std::uint32_t TensorEngineLogic::WaitFor(
    std::span<const std::uint8_t> descriptor, const Place& word,
    const Place& result) {
  // Only this card's own memory changes as the engine looks at it.
  if (!OfOneWord(descriptor) || word.peer) return TENSOR_ENGINE_FAULT_STEP;
  const std::uint32_t at_least =
      WordAt(descriptor, TENSOR_DESCRIPTOR_PARAMETER);
  std::array<std::uint8_t, kWordBytes> seen{};
  for (;;) {
    if (!memory_.Read(word.address, seen)) return TENSOR_ENGINE_FAULT_STEP;
    if (LoadLittleEndian<std::uint32_t>(seen) >= at_least) break;
    pause_.Awhile();
    ++pauses_;
    // A wait can last for ever, so it is the one step that is stopped in
    // the middle.
    if (abort_asked_ || reset_since_begun_) {
      return TENSOR_ENGINE_FAULT_ABORTED;
    }
  }
  return Write(result, seen);
}

}  // namespace socpuppet
