#include "socpuppet/models/tensor_engine.h"

#include <array>
#include <cstdint>
#include <functional>
#include <memory>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/regs/tensor_descriptor.h"
#include "socpuppet/regs/tensor_engine.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/test_components.h"

namespace socpuppet {

using ::testing::ElementsAre;
using ::testing::UnorderedElementsAre;

namespace {

// How long the other card takes to answer an access.
sc_core::sc_time Slow() { return {10, sc_core::SC_US}; }

// Another card, a long way off: each access is under way for Slow(). It
// remembers the addresses of those that have arrived, and reads as ones.
class SlowPeer : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<SlowPeer> socket{"socket"};
  std::vector<std::uint64_t> arrived;

  explicit SlowPeer(const sc_core::sc_module_name& name) : sc_module(name) {
    socket.register_b_transport(this, &SlowPeer::Access);
  }

 private:
  void Access(tlm::tlm_generic_payload& transaction, sc_core::sc_time&) {
    wait(Slow());
    arrived.push_back(transaction.get_address());
    if (transaction.is_read()) *transaction.get_data_ptr() = 1;
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }
};

// Where the CPU finds the card's memory and its two engines, and where in the
// memory each engine's list is and a word for its results.
constexpr std::uint32_t kMemory = 0x1'0000;
constexpr std::uint32_t kResult = kMemory + 0x800;
constexpr std::uint32_t Engine(std::uint32_t number) { return number * 0x100; }
constexpr std::uint32_t List(std::uint32_t number) {
  return kMemory + (number * 0x400);
}

// Two engines that share the way to the other card, as on a card with
// several: a router between them, which lets through one access at a time.
struct TwoEnginesAndASlowPeer {
  explicit TwoEnginesAndASlowPeer(const std::function<void(BusDriver&)>& body)
      : platform{WithADriverAndAPeer(body)} {
    platform.Add("cpu", "bus_driver");
    platform.Add("bus", "router",
                 {
                     {"inputs", 3},
                     {"outputs", 3},
                     {"out0.base", Engine(0)},
                     {"out0.size", TENSOR_ENGINE_SIZE},
                     {"out1.base", Engine(1)},
                     {"out1.size", TENSOR_ENGINE_SIZE},
                     {"out2.base", kMemory},
                     {"out2.size", 0x1000},
                 });
    platform.Add("engine0", "tensor_engine");
    platform.Add("engine1", "tensor_engine");
    platform.Add("memory", "memory", {{"size", 0x1000}});
    platform.Add("to_peer", "router",
                 {
                     {"inputs", 2},
                     {"outputs", 1},
                     {"out0.base", 0},
                     {"out0.size", 0x1000},
                 });
    platform.Add("peer", "slow_peer");
    platform.Bind("cpu.socket", "bus.target");
    platform.Bind("bus.out0", "engine0.cpu");
    platform.Bind("bus.out1", "engine1.cpu");
    platform.Bind("bus.out2", "memory.socket");
    platform.Bind("engine0.local", "bus.in1");
    platform.Bind("engine1.local", "bus.in2");
    platform.Bind("engine0.remote", "to_peer.target");
    platform.Bind("engine1.remote", "to_peer.in1");
    platform.Bind("to_peer.out0", "peer.socket");
    platform.Elaborate();
  }

  static Registry WithADriverAndAPeer(
      const std::function<void(BusDriver&)>& body) {
    Registry registry = BuiltinComponents();
    AddBusDriver(registry, "bus_driver", body);
    registry.Add("slow_peer", [](const char* name, Parameters&) {
      auto module = std::make_unique<SlowPeer>(name);
      std::vector<Port> ports{TargetPort("socket", module->socket)};
      return Instance{.module = std::move(module), .ports = std::move(ports)};
    });
    return registry;
  }

  std::vector<std::uint64_t> Arrived() {
    return platform.ModuleAt<SlowPeer>("peer").arrived;
  }

  Platform platform;
};

// Has engine `number` begin on the list of `length` that is in its place.
void Start(BusDriver& cpu, std::uint32_t number, std::uint32_t length) {
  cpu.Write32(Engine(number) + TENSOR_ENGINE_LIST_ADDRESS, List(number));
  cpu.Write32(Engine(number) + TENSOR_ENGINE_LIST_LENGTH, length);
  cpu.Write32(Engine(number) + TENSOR_ENGINE_COMMAND,
              TENSOR_ENGINE_COMMAND_RUN);
}

// Has engine 0 begin on a step whose two operands are the other card's words
// at `first` and `second`. It reads both before it asks what the operation is.
void StartReading(BusDriver& cpu, std::uint32_t first, std::uint32_t second) {
  cpu.Write32(List(0) + TENSOR_DESCRIPTOR_OPERATION, 1);
  cpu.Write32(List(0) + TENSOR_DESCRIPTOR_OPERANDS, 2);
  cpu.Write32(List(0) + TENSOR_DESCRIPTOR_OPERAND_ADDRESS, first);
  cpu.Write32(List(0) + TENSOR_DESCRIPTOR_OPERAND_ADDRESS + 4, second);
  cpu.Write32(List(0) + TENSOR_DESCRIPTOR_OPERAND_LENGTH, 4);
  cpu.Write32(List(0) + TENSOR_DESCRIPTOR_OPERAND_LENGTH + 4, 4);
  cpu.Write32(List(0) + TENSOR_DESCRIPTOR_REMOTE,
              0b11U << TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT);
  Start(cpu, 0, 1);
}

// Has engine `number` add 1 to the other card's word at `word` and then to
// the one after it, each an access to the word's own address.
void StartAdding(BusDriver& cpu, std::uint32_t number, std::uint32_t word) {
  for (std::uint32_t step = 0; step < 2; ++step) {
    const std::uint32_t at = List(number) + (step * TENSOR_DESCRIPTOR_SIZE);
    cpu.Write32(at + TENSOR_DESCRIPTOR_OPERATION,
                TENSOR_DESCRIPTOR_OPERATION_ATOMIC_ADD);
    cpu.Write32(at + TENSOR_DESCRIPTOR_OPERANDS, 1);
    cpu.Write32(at + TENSOR_DESCRIPTOR_OPERAND_ADDRESS, word + (4 * step));
    cpu.Write32(at + TENSOR_DESCRIPTOR_OPERAND_LENGTH, 4);
    cpu.Write32(at + TENSOR_DESCRIPTOR_RESULT_ADDRESS, kResult + (4 * number));
    cpu.Write32(at + TENSOR_DESCRIPTOR_RESULT_LENGTH, 4);
    cpu.Write32(at + TENSOR_DESCRIPTOR_PARAMETER, 1);
    cpu.Write32(at + TENSOR_DESCRIPTOR_REMOTE,
                1U << TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT);
  }
  Start(cpu, number, 2);
}

void Reset(BusDriver& cpu, std::uint32_t number) {
  cpu.Write32(Engine(number) + TENSOR_ENGINE_RESET, TENSOR_ENGINE_RESET_HELD);
  cpu.Write32(Engine(number) + TENSOR_ENGINE_RESET, 0);
}

}  // namespace

// 💡 What is on its way to another card cannot be called back: it arrives
// whole, and is the last of its list that does.
TEST(WhenAnEngineIsResetWithAnAccessToAnotherCardUnderWay,
     TheAccessArrivesAndNothingComesAfterIt) {
  std::uint32_t result = 0;
  TwoEnginesAndASlowPeer card{[&](BusDriver& cpu) {
    StartAdding(cpu, 0, 0x40);
    cpu.WaitFor(Slow() / 2);
    Reset(cpu, 0);
    cpu.WaitFor(10 * Slow());
    result = cpu.Read32(kResult);
  }};

  card.platform.Run();

  EXPECT_THAT(card.Arrived(), ElementsAre(0x40));
  EXPECT_EQ(result, 0U);
}

TEST(WhenAnEngineIsResetAsItReadsAStepsFirstOperandFromAnotherCard,
     ItDoesNotReadTheSecond) {
  TwoEnginesAndASlowPeer card{[&](BusDriver& cpu) {
    StartReading(cpu, 0x40, 0x80);
    cpu.WaitFor(Slow() / 2);
    Reset(cpu, 0);
  }};

  card.platform.Run();

  EXPECT_THAT(card.Arrived(), ElementsAre(0x40));
}

TEST(WhenAnEngineIsResetWithAnAccessToAnotherCardUnderWay,
     AnotherEngineThatWaitsForItsTurnGetsIt) {
  std::uint32_t status = 0;
  TwoEnginesAndASlowPeer card{[&](BusDriver& cpu) {
    StartAdding(cpu, 0, 0x40);
    cpu.WaitFor(Slow() / 4);
    StartAdding(cpu, 1, 0x80);
    cpu.WaitFor(Slow() / 4);
    Reset(cpu, 0);
    cpu.WaitFor(10 * Slow());
    status = cpu.Read32(Engine(1) + TENSOR_ENGINE_STATUS);
  }};

  card.platform.Run();

  EXPECT_EQ(status, TENSOR_ENGINE_STATUS_DONE);
  EXPECT_THAT(card.Arrived(), ElementsAre(0x40, 0x80, 0x84));
}

TEST(WhenAnEngineIsResetWhileItWaitsForItsTurn,
     TheAccessArrivesAndNothingComesAfterIt) {
  TwoEnginesAndASlowPeer card{[&](BusDriver& cpu) {
    StartAdding(cpu, 0, 0x40);
    cpu.WaitFor(Slow() / 4);
    StartAdding(cpu, 1, 0x80);
    cpu.WaitFor(Slow() / 4);
    Reset(cpu, 1);
  }};

  card.platform.Run();

  EXPECT_THAT(card.Arrived(), UnorderedElementsAre(0x40, 0x44, 0x80));
}

TEST(WhenAnEngineIsResetWithAnAccessToAnotherCardUnderWay,
     ItCarriesOutTheNextListOnceTheAccessIsOver) {
  std::uint32_t during = 0;
  std::uint32_t after = 0;
  TwoEnginesAndASlowPeer card{[&](BusDriver& cpu) {
    StartAdding(cpu, 0, 0x40);
    cpu.WaitFor(Slow() / 2);
    Reset(cpu, 0);
    StartAdding(cpu, 0, 0x80);
    during = cpu.Read32(TENSOR_ENGINE_STATUS);
    cpu.WaitFor(10 * Slow());
    after = cpu.Read32(TENSOR_ENGINE_STATUS);
  }};

  card.platform.Run();

  EXPECT_EQ(during, TENSOR_ENGINE_STATUS_BUSY);
  EXPECT_EQ(after, TENSOR_ENGINE_STATUS_DONE);
  EXPECT_THAT(card.Arrived(), ElementsAre(0x40, 0x80, 0x84));
}

}  // namespace socpuppet
