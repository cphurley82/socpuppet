#include "socpuppet/core/tensor_engine_logic.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <span>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/core/tensor_operations.h"
#include "socpuppet/regs/tensor_descriptor.h"
#include "socpuppet/regs/tensor_engine.h"
#include "tests/cpp/support/memory_at.h"

namespace socpuppet {

using ::testing::Contains;
using ::testing::ElementsAre;
using ::testing::Not;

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
constexpr std::uint32_t kFail = 3;    // the engine itself, as it is told
constexpr std::uint32_t kAbsent = 9;  // nobody's

// The operations, in the place of Python's.
class SomeOperations : public TensorOperations {
 public:
  // Where the bytes of each operand of the last step were.
  std::vector<const std::uint8_t*> operands_were_at;
  // How kFail has the engine fail.
  EngineFailure fails_as = EngineFailure::kHung;

  std::optional<std::vector<std::uint8_t>> Perform(
      std::uint32_t operation,
      std::span<const std::span<const std::uint8_t>> operands,
      std::span<const std::uint32_t> parameters) override {
    failure_ = operation == kFail ? std::optional{fails_as} : std::nullopt;
    operands_were_at.clear();
    for (const std::span<const std::uint8_t> operand : operands) {
      operands_were_at.push_back(operand.data());
    }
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

  std::optional<EngineFailure> Failure() const override { return failure_; }

 private:
  std::optional<EngineFailure> failure_;
};

// The card's memory, which says where each read of it began, and may have a
// word that can only be read, as a ROM's can.
class WatchedMemory : public MemoryAt {
 public:
  using MemoryAt::MemoryAt;

  std::vector<std::uint64_t> reads_began_at;
  std::optional<std::uint64_t> read_only;

  bool Read(std::uint64_t address, std::span<std::uint8_t> out) override {
    reads_began_at.push_back(address);
    return MemoryAt::Read(address, out);
  }
  bool Write(std::uint64_t address, std::span<const std::uint8_t> in) override {
    return address != read_only && MemoryAt::Write(address, in);
  }
};

// The other cards on the scale-up link, in the place of the card's port:
// each peer's window, by its accelerator ID, which refuses as it is told.
class SomePeers : public PeerMemory {
 public:
  static constexpr std::size_t kWindowSize = 0x100;

  // Peer `id`'s window, which every access to it reaches.
  MemoryAt& Window(std::uint16_t id) {
    return windows_.try_emplace(id, 0, kWindowSize).first->second;
  }
  // What the card's CPU does while a read or a write is under way, if
  // anything.
  std::function<void()> meanwhile;

  // From now on, every access to peer `id` is refused as `refusal` says.
  void Refuse(std::uint16_t id, ScaleUpOutcome refusal) {
    refusals_[id] = refusal;
  }

  ScaleUpOutcome Read(std::uint16_t peer, std::uint64_t address,
                      std::span<std::uint8_t> out) override {
    if (meanwhile) meanwhile();
    return Refusal(peer).value_or(Window(peer).Read(address, out)
                                      ? ScaleUpOutcome::kDone
                                      : ScaleUpOutcome::kOutsideWindow);
  }
  ScaleUpOutcome Write(std::uint16_t peer, std::uint64_t address,
                       std::span<const std::uint8_t> in) override {
    if (meanwhile) meanwhile();
    return Refusal(peer).value_or(Window(peer).Write(address, in)
                                      ? ScaleUpOutcome::kDone
                                      : ScaleUpOutcome::kOutsideWindow);
  }
  ScaleUpOutcome Atomic(std::uint16_t peer, std::uint64_t address,
                        ScaleUpAtomicOperation operation, std::uint32_t operand,
                        std::uint32_t compare, std::uint32_t& old) override {
    if (const auto refusal = Refusal(peer)) return *refusal;
    std::array<std::uint8_t, 4> word{};
    if (!Window(peer).Read(address, word)) {
      return ScaleUpOutcome::kOutsideWindow;
    }
    old = LoadLittleEndian<std::uint32_t>(word);
    Window(peer).Write(address, LittleEndianBytes(AfterAtomic(
                                    operation, old, operand, compare)));
    return ScaleUpOutcome::kDone;
  }

 private:
  std::optional<ScaleUpOutcome> Refusal(std::uint16_t peer) const {
    const auto refusal = refusals_.find(peer);
    if (refusal == refusals_.end()) return std::nullopt;
    return refusal->second;
  }

  std::map<std::uint16_t, MemoryAt> windows_;
  std::map<std::uint16_t, ScaleUpOutcome> refusals_;
};

// The engine's pause while a step waits for a word, in the place of the
// simulator's time passing: what a peer does meanwhile is to add `adds` to
// the word at `word` of the card's memory at each pause, and what the
// card's CPU does is `meanwhile`, if anything.
class SomeTimePassing : public Pause {
 public:
  explicit SomeTimePassing(MemoryAt& memory) : memory_(memory) {}

  void Awhile() override {
    std::array<std::uint8_t, 4> was{};
    memory_.Read(word, was);
    memory_.Write(
        word, LittleEndianBytes(LoadLittleEndian<std::uint32_t>(was) + adds));
    if (meanwhile) meanwhile();
  }

  std::uint64_t word = 0;
  std::uint32_t adds = 0;
  std::function<void()> meanwhile;

 private:
  MemoryAt& memory_;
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
  // Its REMOTE word: which tensors are in which peer's window.
  std::uint32_t remote = 0;
};

// The REMOTE word of a step whose operands `operands` (a bit each) and, if
// `result`, result are in peer `peer`'s window.
std::uint32_t Remote(std::uint16_t peer, std::uint32_t operands,
                     bool result = false) {
  return peer | (operands << TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT) |
         (result ? TENSOR_DESCRIPTOR_REMOTE_RESULT : 0U);
}

// The engine's atomic `operation` on the word at `word`, with `parameter`
// and `compare`, its result, the word's old value, at `old`.
Step Atomic(std::uint32_t operation, std::uint32_t word,
            std::uint32_t parameter, std::uint32_t old,
            std::uint32_t compare = 0) {
  Step step;
  step.operation = operation;
  step.operands = {word};
  step.result = old;
  step.parameters = {parameter, compare, 0, 0};
  return step;
}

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
  explicit Rig(std::size_t memory_size = MemoryAt::kDefaultSize,
               std::uint64_t memory_base = kMemory)
      : memory(memory_base, memory_size) {}

  WatchedMemory memory;
  SomePeers peers;
  SomeOperations operations;
  SomeTimePassing time{memory};
  TensorEngineLogic engine{memory, peers, operations, time};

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

  // Writes `step` as a descriptor at `at`.
  void PutDescriptor(std::uint64_t at, const Step& step) {
    PutWord(at + TENSOR_DESCRIPTOR_OPERATION, step.operation);
    PutWord(at + TENSOR_DESCRIPTOR_OPERANDS,
            step.operands_said.value_or(
                static_cast<std::uint32_t>(step.operands.size())));
    PutWord(at + TENSOR_DESCRIPTOR_RESULT_ADDRESS, step.result);
    PutWord(at + TENSOR_DESCRIPTOR_RESULT_LENGTH,
            step.result_length.value_or(step.length));
    for (std::size_t index = 0; index < step.operands.size(); ++index) {
      PutWord(at + TENSOR_DESCRIPTOR_OPERAND_ADDRESS + (kWordBytes * index),
              step.operands[index]);
      PutWord(at + TENSOR_DESCRIPTOR_OPERAND_LENGTH + (kWordBytes * index),
              step.length);
    }
    for (std::size_t index = 0; index < step.parameters.size(); ++index) {
      PutWord(at + TENSOR_DESCRIPTOR_PARAMETER + (kWordBytes * index),
              step.parameters[index]);
    }
    PutWord(at + TENSOR_DESCRIPTOR_REMOTE, step.remote);
  }

  // Writes the steps as a list of descriptors, tells the engine where it
  // is, and has it carried out.
  void Run(const std::vector<Step>& steps) {
    Give(steps);
    engine.CarryOut();
  }

  // Writes the steps and tells the engine to run them, as the CPU does, and
  // leaves the engine to begin.
  void Give(const std::vector<Step>& steps) {
    for (std::size_t index = 0; index < steps.size(); ++index) {
      PutDescriptor(kList + (index * TENSOR_DESCRIPTOR_SIZE), steps[index]);
    }
    GiveWhatIsAt(kList, static_cast<std::uint32_t>(steps.size()));
  }

  // Has the list of `length` descriptors that is at `address` already
  // carried out.
  void RunWhatIsAt(std::uint32_t address, std::uint32_t length) {
    GiveWhatIsAt(address, length);
    engine.CarryOut();
  }

 private:
  void GiveWhatIsAt(std::uint32_t address, std::uint32_t length) {
    Write32(TENSOR_ENGINE_LIST_ADDRESS, address);
    Write32(TENSOR_ENGINE_LIST_LENGTH, length);
    Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_RUN);
  }
  void PutWord(std::uint64_t address, std::uint32_t value) {
    EXPECT_TRUE(memory.Write(address, LittleEndianBytes(value)));
  }
};

// Four tensors of four bytes, past the list.
constexpr std::uint32_t kA = kMemory + 0x1000;
constexpr std::uint32_t kB = kMemory + 0x1010;
constexpr std::uint32_t kC = kMemory + 0x1020;
constexpr std::uint32_t kD = kMemory + 0x1030;
// A peer on the scale-up link, and two tensors' places in its window,
// which the list of two descriptors at kList does not reach in the card's
// own memory.
constexpr std::uint16_t kPeer = 0x2B;
constexpr std::uint32_t kInPeer = 0xC0;
constexpr std::uint32_t kAlsoInPeer = 0xD0;

}  // namespace

TEST(WhenATensorEngineRunsAListOfOneStep, TheResultIsInMemory) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  rig.Put(kB, {10, 20, 30, 40});

  rig.Run({Add(kA, kB, kC)});

  EXPECT_EQ(rig.At(kC, 4), (std::vector<std::uint8_t>{11, 22, 33, 44}));
}

TEST(WhenTheCardsMemoryShowsItsBytesWhereTheyLie,
     AnOperationIsHandedItsOperandsThere) {
  Rig rig;
  rig.memory.ShowBytes();

  rig.Run({Add(kA, kB, kC)});

  EXPECT_THAT(rig.operations.operands_were_at,
              ElementsAre(rig.memory.View(kA, 4).data(),
                          rig.memory.View(kB, 4).data()));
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

// 💡 An engine that believed the count would read whatever the words after
// the third operand's say, and make room for as many operands as it is told.
TEST(WhenAStepSaysItHasMoreThanThreeOperands, NothingIsReadButItsDescriptor) {
  Rig rig;
  Step four;
  four.operation = kEcho;
  four.operands = {kA, kB, kC};
  four.operands_said = 4;
  four.result = kD;
  four.length = 16;

  rig.Run({four});

  EXPECT_THAT(rig.memory.reads_began_at, ElementsAre(kList));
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

TEST(WhenAResultIsSaidToBeLongerThanTheEngineTakes,
     TheStepFailsAndItsOperandsAreNotRead) {
  Rig rig;
  Step too_long;
  too_long.operation = kEcho;
  too_long.operands = {kA};
  too_long.result = kD;
  too_long.result_length = TensorEngineLogic::kLargestTensor + 1;

  rig.Run({too_long});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_THAT(rig.memory.reads_began_at, ElementsAre(kList));
}

// A language model's table of embeddings is longer than 64 MiB: SmolLM2's
// is 49152 tokens' rows of 576 floats, 113 MB.
TEST(WhenAnOperandIsAsLongAsALanguageModelsTable, TheStepIsCarriedOut) {
  constexpr std::uint32_t kTable = 49152U * 576U * 4U;
  Rig rig{kTable + 0x2000};
  Step lookup;
  lookup.operation = kEcho;
  lookup.operands = {kA};
  lookup.length = kTable;
  lookup.result = kD;
  lookup.result_length = 16;

  rig.Run({lookup});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
}

TEST(WhenATensorEngineIsGivenAnEmptyList, ItsStatusSaysError) {
  Rig rig;

  rig.Run({});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

// Addresses are 32 bits, and the last descriptor the map has room for is
// the list's first.
TEST(WhenAListGoesOnPastTheEndOfTheAddressMap,
     TheEngineDoesNotGoOnAtTheMapsStart) {
  constexpr std::uint32_t kLast = 0U - TENSOR_DESCRIPTOR_SIZE;
  constexpr std::uint32_t kLast64KiB = 0U - 0x1'0000U;
  Rig rig{0x1'0000, kLast64KiB};
  Step echo;
  echo.operation = kEcho;
  echo.result = kLast64KiB;
  echo.length = 16;
  rig.PutDescriptor(kLast, echo);

  rig.RunWhatIsAt(kLast, 2);

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAILED_AT), 1U);
  EXPECT_THAT(rig.memory.reads_began_at, Not(Contains(0U)));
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

TEST(WhenAStepsOperandIsInAPeersWindow, ItIsReadFromThere) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  rig.peers.Window(kPeer).Write(kInPeer,
                                std::vector<std::uint8_t>{10, 20, 30, 40});
  Step step = Add(kA, kInPeer, kC);
  step.remote = Remote(kPeer, /*operands=*/0b10);

  rig.Run({step});

  EXPECT_EQ(rig.At(kC, 4), (std::vector<std::uint8_t>{11, 22, 33, 44}));
}

TEST(WhenAStepsOperandIsInAPeersWindowAndTheCardsMemoryShowsItsBytes,
     ItIsReadFromThePeerAllTheSame) {
  Rig rig;
  rig.memory.ShowBytes();
  rig.Put(kA, {1, 2, 3, 4});
  rig.peers.Window(kPeer).Write(kInPeer,
                                std::vector<std::uint8_t>{10, 20, 30, 40});
  Step step = Add(kA, kInPeer, kC);
  step.remote = Remote(kPeer, /*operands=*/0b10);

  rig.Run({step});

  EXPECT_EQ(rig.At(kC, 4), (std::vector<std::uint8_t>{11, 22, 33, 44}));
}

TEST(WhenAStepsResultGoesToAPeer, ItLandsInThePeersWindow) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  rig.Put(kB, {10, 20, 30, 40});
  Step step = Add(kA, kB, kInPeer);
  step.remote = Remote(kPeer, /*operands=*/0, /*result=*/true);

  rig.Run({step});

  std::vector<std::uint8_t> landed(4);
  rig.peers.Window(kPeer).Read(kInPeer, landed);
  EXPECT_EQ(landed, (std::vector<std::uint8_t>{11, 22, 33, 44}));
}

TEST(WhenAStepsResultGoesToAPeer, NothingLandsInTheCardsOwnMemoryThere) {
  Rig rig;
  rig.Put(kInPeer, {0, 0, 0, 0});
  Step step = Add(kA, kB, kInPeer);
  step.remote = Remote(kPeer, /*operands=*/0, /*result=*/true);
  rig.Put(kA, {1, 2, 3, 4});

  rig.Run({step});

  EXPECT_EQ(rig.At(kInPeer, 4), (std::vector<std::uint8_t>{0, 0, 0, 0}));
}

TEST(WhenAStepIsAnAtomicAddOnAPeersWord,
     ThePeersWordIsAddedToAndItsOldValueIsInTheCardsMemory) {
  Rig rig;
  rig.peers.Window(kPeer).Write(kInPeer, LittleEndianBytes(std::uint32_t{37}));
  Step step = Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kInPeer, 5, kD);
  step.remote = Remote(kPeer, /*operands=*/0b1);

  rig.Run({step});

  std::array<std::uint8_t, 4> word{};
  rig.peers.Window(kPeer).Read(kInPeer, word);
  EXPECT_EQ(LoadLittleEndian<std::uint32_t>(word), 42U);
  EXPECT_EQ(rig.At(kD, 4), (std::vector<std::uint8_t>{37, 0, 0, 0}));
}

TEST(WhenAStepIsACompareAndSwapOnAPeersWord,
     TheWordIsSwappedOnlyIfItWasWhatTheStepExpected) {
  Rig rig;
  rig.peers.Window(kPeer).Write(kInPeer, LittleEndianBytes(std::uint32_t{7}));
  rig.peers.Window(kPeer).Write(kAlsoInPeer,
                                LittleEndianBytes(std::uint32_t{8}));
  Step swaps = Atomic(TENSOR_DESCRIPTOR_OPERATION_COMPARE_AND_SWAP, kInPeer, 9,
                      kC, /*compare=*/7);
  swaps.remote = Remote(kPeer, /*operands=*/0b1);
  Step does_not = Atomic(TENSOR_DESCRIPTOR_OPERATION_COMPARE_AND_SWAP,
                         kAlsoInPeer, 9, kD, /*compare=*/7);
  does_not.remote = swaps.remote;

  rig.Run({swaps, does_not});

  std::array<std::uint8_t, 4> swapped{};
  std::array<std::uint8_t, 4> kept{};
  rig.peers.Window(kPeer).Read(kInPeer, swapped);
  rig.peers.Window(kPeer).Read(kAlsoInPeer, kept);
  EXPECT_EQ(LoadLittleEndian<std::uint32_t>(swapped), 9U);
  EXPECT_EQ(LoadLittleEndian<std::uint32_t>(kept), 8U);
}

TEST(WhenAStepIsAnAtomicOnAWordOfTheCardsOwn, ItIsDoneThere) {
  Rig rig;
  rig.Put(kA, {37, 0, 0, 0});

  rig.Run({Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kA, 5, kD)});

  EXPECT_EQ(rig.At(kA, 4), (std::vector<std::uint8_t>{42, 0, 0, 0}));
  EXPECT_EQ(rig.At(kD, 4), (std::vector<std::uint8_t>{37, 0, 0, 0}));
}

TEST(WhenAnAtomicsResultIsWhereNothingAnswers, TheWordIsAsItWas) {
  Rig rig;
  rig.Put(kA, {37, 0, 0, 0});

  rig.Run({
      Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kA, 5,
             kMemory + MemoryAt::kDefaultSize),
  });

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.At(kA, 4), (std::vector<std::uint8_t>{37, 0, 0, 0}));
}

TEST(WhenAnAtomicsResultIsWhereNothingCanBeWritten, TheWordIsAsItWas) {
  Rig rig;
  rig.Put(kA, {37, 0, 0, 0});
  rig.memory.read_only = kD;

  rig.Run({Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kA, 5, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.At(kA, 4), (std::vector<std::uint8_t>{37, 0, 0, 0}));
}

TEST(WhenAnAtomicStepNamesMoreThanItsWord, TheStepFails) {
  Rig rig;
  Step step = Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kA, 5, kD);
  step.operands = {kA, kB};

  rig.Run({step});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

TEST(WhenAnAtomicStepsWordIsNotOneWord, TheStepFails) {
  Rig rig;
  Step step = Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kA, 5, kD);
  step.length = 8;

  rig.Run({step});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

struct ARefusal {
  ScaleUpOutcome refusal;
  std::uint32_t fault;
};

class WhenAPeerRefusesAStep : public ::testing::TestWithParam<ARefusal> {};

TEST_P(WhenAPeerRefusesAStep, TheStepFailsAndTheFaultSaysWhy) {
  Rig rig;
  rig.peers.Refuse(kPeer, GetParam().refusal);
  Step step = Add(kA, kInPeer, kC);
  step.remote = Remote(kPeer, /*operands=*/0b10);

  rig.Run({Add(kA, kB, kC), step});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAILED_AT), 1U);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), GetParam().fault);
}

TEST_P(WhenAPeerRefusesAStep, AnAtomicOnItsWordFailsAndTheFaultSaysWhy) {
  Rig rig;
  rig.peers.Refuse(kPeer, GetParam().refusal);
  Step step = Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kInPeer, 5, kD);
  step.remote = Remote(kPeer, /*operands=*/0b1);

  rig.Run({step});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), GetParam().fault);
}

INSTANTIATE_TEST_SUITE_P(
    EachRefusal, WhenAPeerRefusesAStep,
    ::testing::Values(
        ARefusal{ScaleUpOutcome::kOutsideWindow,
                 TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW},
        ARefusal{ScaleUpOutcome::kNoRoute, TENSOR_ENGINE_FAULT_NO_ROUTE},
        ARefusal{ScaleUpOutcome::kLinkDown, TENSOR_ENGINE_FAULT_LINK_DOWN}));

// A step that waits until the word at `word` is at least `at_least`, the
// word's value then going to `seen`.
Step WaitFor(std::uint32_t word, std::uint32_t at_least, std::uint32_t seen) {
  return Atomic(TENSOR_DESCRIPTOR_OPERATION_WAIT, word, at_least, seen);
}

TEST(WhenAStepWaitsForAWordThatIsAlreadyThere, TheListGoesOnWithNoPause) {
  Rig rig;
  rig.Put(kA, {3, 0, 0, 0});
  rig.Put(kB, {1, 2, 3, 4});
  // A pause would move the word on.
  rig.time.word = kA;
  rig.time.adds = 1;

  rig.Run({WaitFor(kA, 3, kD), Add(kB, kB, kC)});

  EXPECT_EQ(rig.At(kD, 4), (std::vector<std::uint8_t>{3, 0, 0, 0}));
  EXPECT_EQ(rig.At(kC, 4), (std::vector<std::uint8_t>{2, 4, 6, 8}));
}

TEST(WhenAStepWaitsForAWordThatIsNotThereYet,
     ItPausesUntilTheWordIsAtLeastWhatItWaitsFor) {
  Rig rig;
  rig.Put(kA, {0, 0, 0, 0});
  rig.time.word = kA;
  rig.time.adds = 1;

  rig.Run({WaitFor(kA, 3, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
  EXPECT_EQ(rig.At(kD, 4), (std::vector<std::uint8_t>{3, 0, 0, 0}));
}

TEST(WhenAStepHasWaitedForAWord, ItsResultIsTheValueTheWordHadThen) {
  Rig rig;
  rig.Put(kA, {0, 0, 0, 0});
  rig.time.word = kA;
  rig.time.adds = 2;

  rig.Run({WaitFor(kA, 3, kD)});

  EXPECT_EQ(rig.At(kD, 4), (std::vector<std::uint8_t>{4, 0, 0, 0}));
}

TEST(WhenAStepWaitsForAWordInAPeersWindow, TheStepFails) {
  Rig rig;
  Step step = WaitFor(kInPeer, 1, kD);
  step.remote = Remote(kPeer, /*operands=*/0b1);

  rig.Run({step});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_STEP);
}

TEST(WhenAStepWaitsForMoreThanOneWord, TheStepFails) {
  Rig rig;
  Step step = WaitFor(kA, 1, kD);
  step.length = 8;

  rig.Run({step});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
}

TEST(WhenTheCpuAbortsAListWhileAStepWaits,
     TheListEndsInErrorAtThatStepAndTheFaultSaysAborted) {
  Rig rig;
  rig.Put(kA, {0, 0, 0, 0});
  rig.Put(kB, {1, 2, 3, 4});
  rig.time.meanwhile = [&rig] {
    rig.Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_ABORT);
  };

  rig.Run({Add(kB, kB, kC), WaitFor(kA, 1, kD), Add(kB, kB, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAILED_AT), 1U);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_ABORTED);
}

TEST(WhenTheCpuAbortsAListDuringAnAccessToAPeer, ItEndsAtTheNextStep) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  Step from_peer = Add(kInPeer, kInPeer, kB);
  from_peer.remote = Remote(kPeer, 0b11);
  rig.peers.meanwhile = [&rig] {
    rig.Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_ABORT);
  };

  rig.Run({from_peer, Add(kA, kA, kC)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_ERROR);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_ABORTED);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAILED_AT), 1U);
  EXPECT_THAT(rig.At(kC, 4), ElementsAre(0, 0, 0, 0));
}

TEST(WhileAStepOfAListIsWaiting, ProgressSaysWhichStepItIs) {
  Rig rig;
  rig.time.word = kD;
  rig.time.adds = 1;
  std::uint32_t during = 0;
  rig.time.meanwhile = [&] { during = rig.Read32(TENSOR_ENGINE_PROGRESS); };

  rig.Run(
      {Add(kA, kB, kC), Atomic(TENSOR_DESCRIPTOR_OPERATION_WAIT, kD, 1, kC)});

  EXPECT_EQ(during & TENSOR_ENGINE_PROGRESS_STEP_MASK, 1U);
}

TEST(WhenTheCpuAbortsWhileTheEngineIsIdle, TheNextListIsCarriedOutWhole) {
  Rig rig;
  rig.Put(kA, {0, 0, 0, 0});
  rig.time.word = kA;
  rig.time.adds = 1;
  ASSERT_TRUE(rig.Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_ABORT));

  rig.Run({WaitFor(kA, 1, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
}

TEST(WhenAListWasAborted, TheNextListIsCarriedOutWhole) {
  Rig rig;
  rig.Put(kA, {0, 0, 0, 0});
  rig.time.meanwhile = [&rig] {
    rig.Write32(TENSOR_ENGINE_COMMAND, TENSOR_ENGINE_COMMAND_ABORT);
  };
  rig.Run({WaitFor(kA, 1, kD)});
  rig.time.meanwhile = nullptr;
  rig.time.word = kA;
  rig.time.adds = 1;

  rig.Run({WaitFor(kA, 1, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
}

TEST(WhenTheEngineIsResetWhileAStepWaits, TheListStopsAndTheEngineIsIdle) {
  Rig rig;
  rig.Put(kA, {0, 0, 0, 0});
  rig.time.meanwhile = [&rig] { rig.engine.Reset(); };

  rig.Run({WaitFor(kA, 1, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), 0U);
  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_NONE);
}

// The step that waits hears of the reset at its next look, and the CPU may
// be quicker.
// An access to another card can take time, and a reset come meanwhile. What
// the engine does with what it read, and the steps after, are of a list that
// is no more.
TEST(WhenTheEngineIsResetDuringAnAccessToAPeer, NothingIsWrittenAfterIt) {
  Rig rig;
  rig.Put(kA, {1, 2, 3, 4});
  rig.peers.Window(kPeer).Write(kInPeer,
                                std::array<std::uint8_t, 4>{5, 6, 7, 8});
  Step from_peer = Add(kInPeer, kInPeer, kB);
  from_peer.remote = Remote(kPeer, 0b11);
  rig.peers.meanwhile = [&rig] {
    rig.Write32(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);
  };

  rig.Run({from_peer, Add(kA, kA, kC)});

  EXPECT_THAT(rig.At(kB, 4), ElementsAre(0, 0, 0, 0));
  EXPECT_THAT(rig.At(kC, 4), ElementsAre(0, 0, 0, 0));
}

TEST(WhenTheEngineIsResetAsAStepWritesToAPeer, TheNextIsNotEvenLookedAt) {
  Rig rig;
  Step to_peer = Add(kA, kA, kInPeer);
  to_peer.remote = Remote(kPeer, 0, true);
  rig.peers.meanwhile = [&rig] {
    rig.Write32(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);
  };

  rig.Run({to_peer, Add(kA, kA, kB)});

  EXPECT_THAT(rig.memory.reads_began_at,
              Not(Contains(kList + TENSOR_DESCRIPTOR_SIZE)));
}

TEST(WhenTheEngineIsResetBeforeAnOperationMakesItFail, ItIsWell) {
  Rig rig;
  rig.operations.fails_as = EngineFailure::kTrapped;
  Step fails;
  fails.operation = kFail;
  fails.operands = {kInPeer};
  fails.result = kB;
  fails.remote = Remote(kPeer, 0b1);
  rig.peers.meanwhile = [&rig] {
    rig.Write32(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);
    rig.Write32(TENSOR_ENGINE_RESET, 0);
  };
  rig.Run({fails});

  rig.Run({Add(kA, kA, kC)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
}

TEST(WhenTheEngineIsResetBeforeAnAtomicHasGoneToAPeer, TheWordIsAsItWas) {
  Rig rig;
  rig.peers.Window(kPeer).Write(kInPeer,
                                std::array<std::uint8_t, 4>{5, 0, 0, 0});
  // Its result's place is read first, which is where the reset comes.
  Step add =
      Atomic(TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD, kInPeer, 1, kAlsoInPeer);
  add.remote = Remote(kPeer, 0b1, true);
  rig.peers.meanwhile = [&rig] {
    rig.Write32(TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);
  };

  rig.Run({add});

  rig.peers.meanwhile = nullptr;
  std::array<std::uint8_t, 4> word{};
  rig.peers.Read(kPeer, kInPeer, word);
  EXPECT_THAT(word, ElementsAre(5, 0, 0, 0));
}

TEST(WhenTheCpuGivesAListBeforeAWaitHasHeardOfAReset, TheListIsCarriedOut) {
  Rig rig;
  rig.Put(kA, {0, 0, 0, 0});
  rig.Put(kB, {1, 2, 3, 4});
  rig.time.meanwhile = [&rig] {
    rig.engine.Reset();
    rig.Give({Add(kB, kB, kC)});
  };

  rig.Run({WaitFor(kA, 1, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
  EXPECT_EQ(rig.At(kC, 4), (std::vector<std::uint8_t>{2, 4, 6, 8}));
}

TEST(WhenTheEngineIsResetTwiceBeforeAWaitHasHeard, TheWaitStopsAllTheSame) {
  Rig rig;
  rig.Put(kD, {7, 7, 7, 7});
  rig.time.word = kA;
  rig.time.adds = 1;
  rig.time.meanwhile = [&rig] {
    rig.engine.Reset();
    rig.engine.Reset();
  };

  rig.Run({WaitFor(kA, 2, kD)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), 0U);
  EXPECT_EQ(rig.At(kD, 4), (std::vector<std::uint8_t>{7, 7, 7, 7}));
}

TEST(WhenTheEngineIsResetBeforeItHasBegunAList, ItCarriesOutTheNext) {
  Rig rig;
  rig.Give({Add(kA, kB, kC)});
  rig.engine.Reset();

  rig.Run({Add(kA, kB, kC)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_STATUS), TENSOR_ENGINE_STATUS_DONE);
}

TEST(WhenAStepFailsOfItself, TheFaultSaysTheStep) {
  Rig rig;

  rig.Run({Absent(kA, kC)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_STEP);
}

TEST(WhenAListRunsWholeAfterOneFailed, TheFaultSaysNone) {
  Rig rig;
  rig.Run({Absent(kA, kC)});

  rig.Run({Add(kA, kB, kC)});

  EXPECT_EQ(rig.Read32(TENSOR_ENGINE_FAULT), TENSOR_ENGINE_FAULT_NONE);
}

}  // namespace socpuppet
