#ifndef TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_
#define TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_

#include <algorithm>
#include <array>
#include <cstdint>
#include <vector>

#include <gtest/gtest.h>
#include <tlm>

#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/process_bridge_scene.h"

// What every process bridge must do, whatever pipe joins its two ends.
//
// 🎓 A process bridge is a connection whose two ends are in two processes,
// each with a SystemC kernel of its own: a transaction made at one end's
// `target` is made at the other end's `initiator`, and its answer comes
// back. The ends talk through a pipe. The contract is run over every kind
// of pipe there is, so that a board's two SoCs look the same to their
// models whether they are joined in one kernel or across two processes.
//
// The scene (tests/cpp/support/process_bridge_scene.h) is two or more
// sides, each a bus with a memory and a window onto the next side:
//
//   a.driver ─▶ a.bus ─┬─ kMemoryBase ─▶ a.memory
//                      └─ kNextSide ──▶ a's end ══ pipe ══ b's end ─▶ b.bus
//
// To hold a kind of pipe to this contract, write a rig for it
// (tests/cpp/support/process_bridge_rigs.h has the two there are) and
//   INSTANTIATE_TYPED_TEST_SUITE_P(Mine, ProcessBridgeContract,
//                                  ::testing::Types<MyRig>);
template <typename Rig>
class ProcessBridgeContract : public ::testing::Test {
 protected:
  // Runs a scene with a side for each script, until every script is done.
  void Run(const std::vector<Script>& scripts) { RunTheScene<Rig>(scripts); }
};

TYPED_TEST_SUITE_P(ProcessBridgeContract);

TYPED_TEST_P(ProcessBridgeContract,
             AWriteIsMadeOnTheFarEndAtTheSameOffsetWithItsData) {
  constexpr std::uint64_t kOffset = 0x24;
  constexpr std::array<std::uint8_t, 4> kWritten{0xC0, 0xFF, 0xEE, 0x42};
  // The far side's own bytes on either side of the write, and the write's
  // in the middle: so it reached the far side's memory, at its offset.
  std::array<std::uint8_t, 12> expected = MemoryAt<12>("b", kOffset - 4);
  std::ranges::copy(kWritten, expected.begin() + 4);
  this->Run({[&](BusDriver& a) {
               a.Write(kNextSide + kOffset, kWritten);
               std::array<std::uint8_t, 12> around{};
               a.Read(kNextSide + kOffset - 4, around);
               EXPECT_EQ(around, expected);
             },
             kNoScript});
}

TYPED_TEST_P(ProcessBridgeContract, AReadComesBackWithTheFarEndsBytes) {
  constexpr std::uint64_t kOffset = 0x30;
  this->Run({[&](BusDriver& a) {
               std::array<std::uint8_t, 8> bytes{};
               a.Read(kNextSide + kOffset, bytes);
               EXPECT_EQ(bytes, (MemoryAt<8>("b", kOffset)));
             },
             kNoScript});
}

TYPED_TEST_P(ProcessBridgeContract, TheFarEndsResponseStatusComesBackAsItWas) {
  this->Run({[&](BusDriver& a) {
               std::array<std::uint8_t, 4> bytes{};
               EXPECT_EQ(a.Read(kNextSide + kNothingOnTheFarBus, bytes),
                         tlm::TLM_ADDRESS_ERROR_RESPONSE);
             },
             kNoScript});
}

REGISTER_TYPED_TEST_SUITE_P(ProcessBridgeContract,
                            AWriteIsMadeOnTheFarEndAtTheSameOffsetWithItsData,
                            AReadComesBackWithTheFarEndsBytes,
                            TheFarEndsResponseStatusComesBackAsItWas);

#endif  // TESTS_CPP_CONTRACTS_PROCESS_BRIDGE_CONTRACT_H_
