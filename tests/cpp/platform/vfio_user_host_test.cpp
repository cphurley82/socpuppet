#include "socpuppet/models/vfio_user_host.h"

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "socpuppet/core/vfio_user_device.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/registry.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/fake_vfio_user_device.h"
#include "tests/cpp/support/line_driver.h"
#include "tests/cpp/support/test_components.h"

namespace socpuppet {

namespace {

using ::testing::AllOf;
using ::testing::Each;
using ::testing::ElementsAre;
using ::testing::HasSubstr;
using ::testing::ThrowsMessage;

// Who the function says it is: the puppet's accelerator card.
constexpr std::uint16_t kVendorId = 0x5350;
constexpr std::uint16_t kDeviceId = 0xACC0;
constexpr std::uint32_t kAcceleratorClass = 0x12'0000;
// How many bytes its register block takes, and how many of them the
// function answers for: a register past those is one it refuses.
constexpr std::uint64_t kFunctionSize = 0x1000;
constexpr std::uint64_t kAnswered = 0x800;
// Where the guest is told to find the host.
constexpr const char* kSocket = "/run/spam/card.sock";

// 🎭 A QEMU guest, stood in by a FakeVfioUser, as the host of a function of
// the test's own through a VfioUserHost: a memory as its registers, a bus
// master that runs `function` as its DMA, and a line that `line` drives as
// its interrupt for kDrivenVector.
struct FunctionForAFakeGuest {
  // The vector whose line `line` drives: not the first, so that sending it
  // is not sending the one there would be anyway.
  static constexpr unsigned kDrivenVector = 1;

  explicit FunctionForAFakeGuest(
      const std::function<void(BusDriver&)>& function = [](BusDriver&) {},
      const Drive& line = [](LineDriver&) {})
      : platform{WithTheFake(guest, function, line)} {
    platform.Add("host", "vfio_user_host_for_a_fake",
                 {
                     {"vendor_id", kVendorId},
                     {"device_id", kDeviceId},
                     {"class_code", kAcceleratorClass},
                     {"function_size", kFunctionSize},
                     {"vectors", 2},
                 });
    platform.Add("registers", "memory", {{"size", kAnswered}});
    platform.Add("function", "function_driver");
    platform.Add("line", "line_driver");
    platform.Bind("host.bar0", "registers.socket");
    platform.Bind("function.socket", "host.dma");
    platform.Bind("line.line", "host.irq" + std::to_string(kDrivenVector));
    platform.Elaborate();
  }

  static Registry WithTheFake(FakeVfioUser& guest,
                              const std::function<void(BusDriver&)>& function,
                              const Drive& line) {
    Registry registry = BuiltinComponents();
    AddVfioUserHost(
        registry, "vfio_user_host_for_a_fake",
        [&guest](const std::string& socket, const VfioUserShape& shape) {
          return std::make_unique<FakeVfioUserDevice>(guest, socket, shape);
        });
    AddBusDriver(registry, "function_driver", function);
    AddLineDriver(registry, "line_driver", line);
    return registry;
  }

  VfioUserHost& Host() { return platform.ModuleAt<VfioUserHost>("host"); }

  // The guest sends `access`, and the host is told it has.
  void GuestSends(const GuestAccess& access) {
    guest.sent.push_back(access);
    Host().Service();
  }

  // Lets the current moment finish, so that the host serves what came.
  void LetTheHostServe() { platform.TimeToNextActivity(); }

  // The guest reads `size` bytes at `offset`, and the host serves it:
  // what the guest read.
  std::vector<std::uint8_t> GuestReads(std::uint64_t offset,
                                       std::size_t size = 4) {
    guest.sent.push_back(
        {.offset = offset, .data = std::vector<std::uint8_t>(size)});
    Host().Service();
    LetTheHostServe();
    const auto read =
        std::ranges::find_if(guest.served, [offset](const GuestAccess& each) {
          return !each.is_write && each.offset == offset;
        });
    return read == guest.served.end() ? std::vector<std::uint8_t>{}
                                      : read->data;
  }

  // The `size` bytes of the function's registers at `offset`, as a
  // debugger sees them.
  std::vector<std::uint8_t> Register(std::uint64_t offset,
                                     std::size_t size = 4) {
    std::vector<std::uint8_t> bytes(size);
    platform.DebugRead("host.bar0", offset,
                       std::as_writable_bytes(std::span{bytes}));
    return bytes;
  }

  FakeVfioUser guest;
  Platform platform;
};

TEST(WhenAVfioUserHostIsMade, NothingIsServedUntilItIsToldWhere) {
  FunctionForAFakeGuest rig;

  EXPECT_FALSE(rig.guest.opened);
  EXPECT_EQ(rig.Host().PollFd(), -1);
}

TEST(WhenTheHostIsToldWhere, ItsDeviceIsOpenedThereInTheShapeItsParametersSay) {
  FunctionForAFakeGuest rig;

  rig.Host().Listen(kSocket);

  EXPECT_EQ(rig.guest.socket, kSocket);
  const VfioUserShape& shape = rig.guest.opened_as;
  EXPECT_EQ(shape.identity.vendor_id, kVendorId);
  EXPECT_EQ(shape.identity.device_id, kDeviceId);
  EXPECT_EQ(shape.identity.class_code, kAcceleratorClass);
  EXPECT_EQ(shape.function_size, kFunctionSize);
  EXPECT_EQ(shape.vectors, 2U);
}

TEST(WhenTheHostIsAskedWhatToWaitOn, ItIsTheDevicesPollFd) {
  FunctionForAFakeGuest rig;
  rig.guest.poll_fd = 42;
  rig.Host().Listen(kSocket);

  EXPECT_EQ(rig.Host().PollFd(), 42);
}

TEST(WhenTheGuestWritesARegister, TheWriteIsMadeOnTheFunction) {
  FunctionForAFakeGuest rig;
  rig.Host().Listen(kSocket);

  rig.GuestSends({.offset = 0x10, .data = {1, 2, 3, 4}, .is_write = true});
  rig.LetTheHostServe();

  EXPECT_THAT(rig.Register(0x10), ElementsAre(1, 2, 3, 4));
}

TEST(WhenTheGuestReadsARegister, ItReadsWhatTheFunctionSaysThen) {
  FunctionForAFakeGuest rig;
  rig.Host().Listen(kSocket);
  rig.GuestSends({.offset = 0x20, .data = {5, 6, 7, 8}, .is_write = true});

  EXPECT_THAT(rig.GuestReads(0x20), ElementsAre(5, 6, 7, 8));
}

TEST(WhenTheGuestsAccessesComeTogether, TheyAreMadeInTheOrderTheyCame) {
  FunctionForAFakeGuest rig;
  rig.Host().Listen(kSocket);

  rig.GuestSends({.offset = 0x30, .data = {1, 0, 0, 0}, .is_write = true});
  rig.GuestSends({.offset = 0x30, .data = {2, 0, 0, 0}, .is_write = true});
  rig.LetTheHostServe();

  EXPECT_THAT(rig.Register(0x30), ElementsAre(2, 0, 0, 0));
}

// 🎓 On a real bus, a read nobody answers is answered by the root complex
// with all ones, and a write nobody takes is dropped.
TEST(WhenTheFunctionRefusesAGuestsRead, TheGuestReadsAllOnesAndItIsCounted) {
  FunctionForAFakeGuest rig;
  rig.Host().Listen(kSocket);

  EXPECT_THAT(rig.GuestReads(kAnswered), Each(0xFF));
  EXPECT_EQ(rig.Host().Counts().refused_accesses, 1U);
}

TEST(WhenTheFunctionRefusesAGuestsWrite, ItIsCounted) {
  FunctionForAFakeGuest rig;
  rig.Host().Listen(kSocket);

  rig.GuestSends({.offset = kAnswered, .data = {1, 2, 3, 4}, .is_write = true});
  rig.LetTheHostServe();

  EXPECT_EQ(rig.Host().Counts().refused_accesses, 1U);
}

TEST(WhenTheFunctionReadsTheGuestsMemory, TheBytesComeFromTheDevice) {
  std::array<std::uint8_t, 4> read{};
  FunctionForAFakeGuest rig(
      [&](BusDriver& function) { function.Read(0x100, read); });
  rig.Host().Listen(kSocket);
  rig.guest.memory[0x100] = 9;
  rig.guest.memory[0x103] = 7;

  rig.platform.Run();

  EXPECT_THAT(read, ElementsAre(9, 0, 0, 7));
}

TEST(WhenTheFunctionWritesTheGuestsMemory, TheBytesGoToTheDevice) {
  FunctionForAFakeGuest rig([](BusDriver& function) {
    function.Write(0x100, std::array<std::uint8_t, 4>{1, 2, 3, 4});
  });
  rig.Host().Listen(kSocket);

  rig.platform.Run();

  EXPECT_THAT(std::span(rig.guest.memory).subspan(0x100, 4),
              ElementsAre(1, 2, 3, 4));
}

TEST(WhenTheGuestHasNotSharedTheMemory, TheFunctionsDmaGetsAnErrorResponse) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  FunctionForAFakeGuest rig([&](BusDriver& function) {
    std::array<std::uint8_t, 4> read{};
    response = function.Read(0x100, read);
  });
  rig.Host().Listen(kSocket);
  rig.guest.refuses_dma = true;

  rig.platform.Run();

  EXPECT_EQ(response, tlm::TLM_GENERIC_ERROR_RESPONSE);
}

TEST(WhenTheFunctionUsesDmaBeforeTheHostIsToldWhere, ItGetsAnErrorResponse) {
  tlm::tlm_response_status response = tlm::TLM_INCOMPLETE_RESPONSE;
  FunctionForAFakeGuest rig([&](BusDriver& function) {
    std::array<std::uint8_t, 4> read{};
    response = function.Read(0x100, read);
  });

  rig.platform.Run();

  EXPECT_EQ(response, tlm::TLM_GENERIC_ERROR_RESPONSE);
}

TEST(WhenAnInterruptLineRises, ThatVectorIsSentToTheGuest) {
  FunctionForAFakeGuest rig([](BusDriver&) {},
                            [](LineDriver& line) { line.Set(true); });
  rig.Host().Listen(kSocket);

  rig.platform.Run();

  EXPECT_THAT(rig.guest.interrupts,
              ElementsAre(FunctionForAFakeGuest::kDrivenVector));
}

TEST(WhenAnInterruptLineRisesBeforeTheHostIsToldWhere, NothingIsSent) {
  FunctionForAFakeGuest rig([](BusDriver&) {},
                            [](LineDriver& line) { line.Set(true); });

  rig.platform.Run();
  rig.Host().Listen(kSocket);

  EXPECT_THAT(rig.guest.interrupts, ElementsAre());
}

#if !SOCPUPPET_HAS_VFIO_USER

TEST(WhenTheBuildHasNoLibvfioUser,
     AVfioUserHostIsRefusedAndTheErrorSaysHowToBuildOne) {
  Platform platform{BuiltinComponents()};

  EXPECT_THAT(
      [&] {
        platform.Add("host", "vfio_user_host",
                     {{"vendor_id", kVendorId},
                      {"device_id", kDeviceId},
                      {"class_code", kAcceleratorClass},
                      {"function_size", kFunctionSize},
                      {"vectors", 2}});
      },
      ThrowsMessage<std::invalid_argument>(
          AllOf(HasSubstr("tools/build_vfio_user.py"),
                HasSubstr("--preset vfio-user"))));
}

#endif

}  // namespace

}  // namespace socpuppet
