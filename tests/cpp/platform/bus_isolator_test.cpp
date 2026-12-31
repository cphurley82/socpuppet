#include "socpuppet/models/bus_isolator.h"

#include <array>
#include <cstdint>
#include <functional>
#include <vector>

#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/recording_target.h"

namespace {

constexpr std::uint64_t kAddress = 0x40;

// An isolator between a test's thread and a target that writes down what
// reaches it, with its `isolate` line in the test's hands.
struct Rig {
  explicit Rig(const std::function<void(Rig&, BusDriver&)>& body)
      // NOLINTNEXTLINE(clang-analyzer-cplusplus.NewDeleteLeaks)
      : driver{"driver", [this, body](BusDriver& bus) { body(*this, bus); }} {
    driver.socket.bind(isolator.target);
    isolator.initiator.bind(device.socket);
    isolator.isolate.bind(isolate);
    sc_core::sc_start();
  }

  // Sets the line, and returns in the delta cycle in which it says so.
  void Set(bool level) {
    isolate.write(level);
    sc_core::wait(sc_core::SC_ZERO_TIME);
  }

  std::vector<RecordedAccess> reached;
  socpuppet::BusIsolator isolator{"isolator"};
  RecordingTarget device{"device", reached, sc_core::SC_ZERO_TIME};
  sc_core::sc_signal<bool> isolate{"isolate"};
  BusDriver driver;
};

TEST(WhenAnIsolatorsLineIsLow, AnAccessReachesTheTargetAsItWasMade) {
  const Rig rig{[](Rig&, BusDriver& bus) { bus.Write32(kAddress, 0x5A); }};

  ASSERT_EQ(rig.reached.size(), 1U);
  EXPECT_EQ(rig.reached[0].address, kAddress);
  EXPECT_EQ(rig.reached[0].written, (std::vector<std::uint8_t>{0x5A, 0, 0, 0}));
}

TEST(WhenAnIsolatorsLineIsHigh, AWriteIsLostAndIsNoError) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;

  const Rig rig{[&](Rig& at, BusDriver& bus) {
    at.Set(true);
    response = bus.Write(kAddress, std::array<std::uint8_t, 4>{1, 2, 3, 4});
  }};

  EXPECT_TRUE(rig.reached.empty());
  EXPECT_EQ(response, tlm::TLM_OK_RESPONSE);
}

TEST(WhenAnIsolatorsLineIsHigh, AReadIsAllZerosAndIsNoError) {
  std::array<std::uint8_t, 4> read{0xFF, 0xFF, 0xFF, 0xFF};
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;

  const Rig rig{[&](Rig& at, BusDriver& bus) {
    at.Set(true);
    response = bus.Read(kAddress, read);
  }};

  EXPECT_TRUE(rig.reached.empty());
  EXPECT_EQ(response, tlm::TLM_OK_RESPONSE);
  EXPECT_EQ(read, (std::array<std::uint8_t, 4>{}));
}

TEST(WhenAnIsolatorsLineHasFallen, AnAccessReachesTheTargetAgain) {
  const Rig rig{[](Rig& at, BusDriver& bus) {
    at.Set(true);
    bus.Write32(kAddress, 1);
    at.Set(false);
    bus.Write32(kAddress, 2);
  }};

  ASSERT_EQ(rig.reached.size(), 1U);
  EXPECT_EQ(rig.reached[0].written, (std::vector<std::uint8_t>{2, 0, 0, 0}));
}

}  // namespace
