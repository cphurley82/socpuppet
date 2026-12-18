#include "socpuppet/core/tensor_engine_logic.h"

#include <array>
#include <cstddef>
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
// The most operands a step may have: as many as a descriptor has room for.
constexpr std::uint32_t kMostOperands =
    TENSOR_DESCRIPTOR_OPERAND_ADDRESS_SIZE / kWordBytes;

// The word at `offset` of a descriptor read whole.
std::uint32_t WordAt(std::span<const std::uint8_t> descriptor,
                     std::size_t offset) {
  return LoadLittleEndian<std::uint32_t>(
      descriptor.subspan(offset, kWordBytes));
}

}  // namespace

TensorEngineLogic::TensorEngineLogic(MemoryPort& memory,
                                     TensorOperations& operations)
    : memory_(memory), operations_(operations) {}

bool TensorEngineLogic::ReadRegister(std::uint64_t offset,
                                     std::span<std::uint8_t> out) const {
  if (out.size() != kWordBytes) return false;
  switch (offset) {
    case TENSOR_ENGINE_COMMAND:
      StoreLittleEndian(std::uint32_t{0}, out);
      break;
    case TENSOR_ENGINE_STATUS:
      StoreLittleEndian(status_.Status(), out);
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
      StoreLittleEndian(failed_at_, out);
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
  switch (offset) {
    case TENSOR_ENGINE_COMMAND:
      if (status_.Busy() || value != TENSOR_ENGINE_COMMAND_RUN) return false;
      job_ = Job{.list_address = list_address_, .list_length = list_length_};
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

bool TensorEngineLogic::CarryOut() {
  if (!status_.Busy()) return false;
  status_.Finish(Run(job_));
  return true;
}

bool TensorEngineLogic::Run(const Job& job) {
  failed_at_ = 0;
  // An empty list is more likely a mistake in the firmware than something
  // it meant, as a copy of nothing is to the DMA engine.
  if (job.list_length == 0) return false;
  for (std::uint32_t step = 0; step < job.list_length; ++step) {
    if (!Step(job.list_address + step * TENSOR_DESCRIPTOR_SIZE)) {
      failed_at_ = step;
      return false;
    }
  }
  return true;
}

bool TensorEngineLogic::Step(std::uint32_t descriptor) {
  std::array<std::uint8_t, TENSOR_DESCRIPTOR_SIZE> words{};
  if (!memory_.Read(descriptor, words)) return false;
  const std::uint32_t operands = WordAt(words, TENSOR_DESCRIPTOR_OPERANDS);
  const std::uint32_t result_length =
      WordAt(words, TENSOR_DESCRIPTOR_RESULT_LENGTH);
  if (operands > kMostOperands) return false;
  std::vector<std::vector<std::uint8_t>> read(operands);
  for (std::uint32_t index = 0; index < operands; ++index) {
    const std::uint32_t length =
        WordAt(words, TENSOR_DESCRIPTOR_OPERAND_LENGTH + index * kWordBytes);
    if (length > kLargestTensor) return false;
    read[index].resize(length);
    if (!memory_.Read(WordAt(words, TENSOR_DESCRIPTOR_OPERAND_ADDRESS +
                                        index * kWordBytes),
                      read[index])) {
      return false;
    }
  }
  std::array<std::uint32_t, TENSOR_DESCRIPTOR_PARAMETER_SIZE / kWordBytes>
      parameters{};
  for (std::size_t index = 0; index < parameters.size(); ++index) {
    parameters[index] =
        WordAt(words, TENSOR_DESCRIPTOR_PARAMETER + index * kWordBytes);
  }
  const auto result = operations_.Perform(
      WordAt(words, TENSOR_DESCRIPTOR_OPERATION), read, parameters);
  return result && result->size() == result_length &&
         memory_.Write(WordAt(words, TENSOR_DESCRIPTOR_RESULT_ADDRESS),
                       *result);
}

}  // namespace socpuppet
