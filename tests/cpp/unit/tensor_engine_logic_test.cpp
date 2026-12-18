#include "socpuppet/core/tensor_engine_logic.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <vector>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/tensor_operations.h"
#include "socpuppet/regs/tensor_descriptor.h"
#include "socpuppet/regs/tensor_engine.h"
#include "tests/cpp/support/memory_at.h"

namespace socpuppet {

namespace {

// Where the card's memory is in these tests, 64 KiB of it unless a test
// says, and where in it the list of descriptors goes.
constexpr std::uint64_t kMemory = 0;
constexpr std::uint32_t kList = kMemory;
// Each word of a descriptor is 32 bits wide.
constexpr std::size_t kWordBytes = 4;

// The operations these tests give the engine, by number. Each one's result
// is easy to work out by hand.
constexpr std::uint32_t kAdd = 1;     // byte by byte, the two operands
constexpr std::uint32_t kEcho = 2;    // the parameters, as bytes
constexpr std::uint32_t kAbsent = 9;  // nobody's

// The operations, in the place of Python's.
class SomeOperations : public TensorOperations {
 public:
  std::optional<std::vector<std::uint8_t>> Perform(
      std::uint32_t operation,
      std::span<const std::vector<std::uint8_t>> operands,
      std::span<const std::uint32_t> parameters) override {
    if (operation == kAdd) {
      std::vector<std::uint8_t> sum(operands[0].size());
      for (std::size_t at = 0; at < sum.size(); ++at) {
        sum[at] = static_cast<std::uint8_t>(operands[0][at] + operands[1][at]);
      }
      return sum;
    }
    if (operation == kEcho) {
      std::vector<std::uint8_t> echoed;
      for (const std::uint32_t parameter : parameters) {
        const auto bytes = LittleEndianBytes(parameter);
        echoed.insert(echoed.end(), bytes.begin(), bytes.end());
      }
      return echoed;
    }
    return std::nullopt;
  }
};

// One step of a list: an operation on tensors at addresses in the card's
// memory, each `length` bytes.
struct Step {
  std::uint32_t operation = kAdd;
  std::vector<std::uint32_t> operands;
  std::uint32_t result = 0;
  std::uint32_t length = 4;
  std::array<std::uint32_t, 4> parameters{};
  // How long the result is said to be, if not `length`.
  std::optional<std::uint32_t> result_length;
  // How many operands the step is said to have, if not as many as it has.
  std::optional<std::uint32_t> operands_said;
};

// Adding the tensors at `a` and `b`, into `result`.
Step Add(std::uint32_t a, std::uint32_t b, std::uint32_t result) {
  Step step;
  step.operands = {a, b};
  step.result = result;
  return step;
}

// An operation the engine has not, on the tensor at `a`.
Step Absent(std::uint32_t a, std::uint32_t result) {
  Step step;
  step.operation = kAbsent;
  step.operands = {a};
  step.result = result;
  return step;
}

// An engine with the card's memory behind it, as the card's CPU sees it.
struct Rig {
  explicit Rig(std::size_t memory_size = MemoryAt::kDefaultSize)
      : memory(kMemory, memory_size) {}

  MemoryAt memory;
  SomeOperations operations;
  TensorEngineLogic engine{memory, operations};

  bool Write32(std::uint64_t offset, std::uint32_t value) {
    return engine.WriteRegister(offset, LittleEndianBytes(value));
  }
  // The bytes do not start out as zeros, so that a register the engine
  // leaves untouched is not taken for one that reads as zero.
  std::uint32_t Read32(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{0xA5, 0xA5, 0xA5, 0xA5};
    EXPECT_TRUE(engine.ReadRegister(offset, bytes));
    return LoadLittleEndian<std::uint32_t>(bytes);
  }

  void Put(std::uint64_t address, std::vector<std::uint8_t> bytes) {
    EXPECT_TRUE(memory.Write(address, bytes));
  }
  std::vector<std::uint8_t> At(std::uint64_t address, std::size_t length) {
    std::vector<std::uint8_t> bytes(length);
    EXPECT_TRUE(memory.Read(address, bytes));
    return bytes;
  }

  // Writes the steps as a list of descriptors, tells the engine where it
  // is, and has it carried out.
  void Run(const std::vector<Step>& steps) {
    for (std::size_t index = 0; index < steps.size(); ++index) {
      PutDescriptor(kList + index * TENSOR_DESCRIPTOR_SIZE, steps[index]);
    }
    Write32(TENSOR_ENGINE_LIST_ADDRESS, kList);
    Write32(TENSOR_ENGINE_LIST_LENGTH,
            static_cast<std::uint32_t>(steps.size()));
    Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN);
    engine.CarryOut();
  }

 private:
  void PutWord(std::uint64_t address, std::uint32_t value) {
    EXPECT_TRUE(memory.Write(address, LittleEndianBytes(value)));
  }
  void PutDescriptor(std::uint64_t at, const Step& step) {
    PutWord(at + TENSOR_DESCRIPTOR_OPERATION, step.operation);
    PutWord(at + TENSOR_DESCRIPTOR_OPERANDS,
            step.operands_said.value_or(
                static_cast<std::uint32_t>(step.operands.size())));
    PutWord(at + TENSOR_DESCRIPTOR_RESULT_ADDRESS, step.result);
    PutWord(at + TENSOR_DESCRIPTOR_RESULT_LENGTH,
            step.result_length.value_or(step.length));
    for (std::size_t index = 0; index < step.operands.size(); ++index) {
      PutWord(at + TENSOR_DESCRIPTOR_OPERAND_ADDRESS + kWordBytes * index,
              step.operands[index]);
      PutWord(at + TENSOR_DESCRIPTOR_OPERAND_LENGTH + kWordBytes * index,
              step.length);
    }
    for (std::size_t index = 0; index < step.parameters.size(); ++index) {
      PutWord(at + TENSOR_DESCRIPTOR_PARAMETER + kWordBytes * index,
              step.parameters[index]);
    }
  }
};

// Four tensors of four bytes, past the list.
constexpr std::uint32_t kA = kMemory + 0x1000;
constexpr std::uint32_t kB = kMemory + 0x1010;
constexpr std::uint32_t kC = kMemory + 0x1020;
constexpr std::uint32_t kD = kMemory + 0x1030;

}  // namespace

TEST(WhenATensorEngineRunsAListOfOneStep, TheResultIsInMemory) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  rig.Put(kB, {10, 20, 30, 40});

  rig.Run({Add(kA, kB, kC)});

  EXPECT_EQ(rig.At(kC, 4), (std::vector<std::uint8_t>{11, 22, 33, 44}));
}

TEST(WhenATensorEngineHasRunAList, ItsStatusSaysDoneAndNotBusy) {
  Rig rig;

  rig.Run({Add(kA, kB, kC)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
}

TEST(WhenATensorEngineRunsAListOfTwoSteps, TheSecondTakesTheFirstsResult) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  rig.Put(kB, {10, 20, 30, 40});

  rig.Run({
      Add(kA, kB, kC),
      Add(kC, kA, kD),
  });

  EXPECT_EQ(rig.At(kD, 4), (std::vector<std::uint8_t>{12, 24, 36, 48}));
}

TEST(WhenATensorEngineRunsAStep, TheOperationIsHandedItsFourParameters) {
  Rig rig;

  Step echo;
  echo.operation = kEcho;
  echo.result = kC;
  echo.length = 16;
  echo.parameters = {1, 2, 3, 0x0102'0304};

  rig.Run({echo});

  EXPECT_EQ(rig.At(kC, 16),
            (std::vector<std::uint8_t>{1, 0, 0, 0, 2, 0, 0, 0, 3, 0, 0, 0, 4, 3,
                                       2, 1}));
}

TEST(WhenAStepNamesAnOperationTheEngineHasNot,
     TheStatusSaysErrorAndFailedAtSaysWhichStep) {
  Rig rig;

  rig.Run({
      Add(kA, kB, kC),
      Absent(kA, kD),
  });

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAILED_AT), 1U);
}

TEST(WhenAStepFails, TheStepsBeforeItWereCarriedOut) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  rig.Put(kB, {10, 20, 30, 40});

  rig.Run({
      Add(kA, kB, kC),
      Absent(kA, kD),
  });

  EXPECT_EQ(rig.At(kC, 4), (std::vector<std::uint8_t>{11, 22, 33, 44}));
}

TEST(WhenAnOperationsResultIsNotTheLengthItsStepSays,
     TheStepFailsAndNothingIsWrittenWhereTheResultWouldGo) {
  Rig rig;
  rig.Put(kC, {7, 7, 7, 7, 7, 7, 7, 7});
  Step said_to_be_longer = Add(kA, kB, kC);
  said_to_be_longer.result_length = 8;

  rig.Run({said_to_be_longer});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.At(kC, 8), (std::vector<std::uint8_t>(8, 7)));
}

// The fourth operand would be whatever the words after the third's say: an
// address and a length that the memory answers, here, so that only the
// count can fail the step.
TEST(WhenAStepSaysItHasMoreThanThreeOperands, TheStepFails) {
  Rig rig;
  Step four;
  four.operation = kEcho;
  four.operands = {kA, kB, kC};
  four.operands_said = 4;
  four.result = kD;
  four.length = 16;

  rig.Run({four});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

// The card's memory is 64 KiB long.
TEST(WhenAnOperandIsWhereNothingAnswers, TheStepFails) {
  Rig rig;

  rig.Run({Add(kA, kMemory + MemoryAt::kDefaultSize, kC)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

// The memory is long enough to hold it, and the operation pays it no
// mind, so that only its length can fail the step.
TEST(WhenAnOperandIsLongerThanTheEngineTakes, TheStepFails) {
  Rig rig{TensorEngineLogic::kLargestTensor + 0x2000};
  Step too_long;
  too_long.operation = kEcho;
  too_long.operands = {kA};
  too_long.length = TensorEngineLogic::kLargestTensor + 1;
  too_long.result = kD;
  too_long.result_length = 16;

  rig.Run({too_long});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

TEST(WhenATensorEngineIsGivenAnEmptyList, ItsStatusSaysError) {
  Rig rig;

  rig.Run({});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

TEST(WhenATensorEngineIsGivenACommandItHasNot, TheWriteIsRefused) {
  Rig rig;

  EXPECT_FALSE(rig.Write32(TENSOR_ENGINE_COMMAND, 7));
}

TEST(WhenATensorEngineIsGivenACommandWhileBusy, TheWriteIsRefused) {
  Rig rig;
  rig.Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN);

  EXPECT_FALSE(rig.Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN));
}

TEST(WhenTheCpuHasEnabledDoneAndAListIsRun, TheEngineInterrupts) {
  Rig rig;
  rig.Write32(TENSOR_ENGINE_INTERRUPT_ENABLE,
              TENSOR_ENGINE_INTERRUPT_ENABLE_DONE);

  rig.Run({Add(kA, kB, kC)});

  EXPECT_TRUE(rig.engine.Interrupting());
}

}  // namespace socpuppet
