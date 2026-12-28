// The data channels of the accelerator card's frontend: a card with several
// pairs of rings, one for each of several users.

#include <array>
#include <cstdint>
#include <optional>

#include <gtest/gtest.h>

#include "socpuppet/core/accelerator_frontend_logic.h"
#include "socpuppet/core/little_endian.h"
#include "socpuppet/regs/accelerator_frontend.h"
#include "socpuppet/regs/accelerator_rings.h"

namespace socpuppet {

namespace {

// A frontend with data channels, and both its sides: the host's registers
// and its CPU's.
struct Rig {
  explicit Rig(std::uint32_t channels) : frontend({.channels = channels}) {}

  AcceleratorFrontendLogic frontend;

  std::optional<std::uint32_t> HostRead(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{};
    if (!frontend.ReadHostRegister(offset, bytes)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(bytes);
  }
  std::optional<std::uint32_t> CpuRead(std::uint64_t offset) const {
    std::array<std::uint8_t, 4> bytes{};
    if (!frontend.ReadCpuRegister(offset, bytes)) return std::nullopt;
    return LoadLittleEndian<std::uint32_t>(bytes);
  }

  std::uint32_t HostsChannelCount() const {
    return (HostRead(ACCELERATOR_RINGS_STATUS).value_or(0) &
            ACCELERATOR_RINGS_STATUS_CHANNELS_MASK) >>
           ACCELERATOR_RINGS_STATUS_CHANNELS_SHIFT;
  }
};

}  // namespace

TEST(WhenTheCardWasMadeWithDataChannels, BothSidesReadHowManyItHas) {
  const Rig rig(3);

  EXPECT_EQ(rig.HostsChannelCount(), 3U);
  EXPECT_EQ(rig.CpuRead(ACCELERATOR_FRONTEND_CHANNELS), 3U);
}

}  // namespace socpuppet
