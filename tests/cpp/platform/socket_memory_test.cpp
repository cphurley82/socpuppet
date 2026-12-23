#include "socpuppet/models/socket_memory.h"

#include <array>
#include <cstdint>
#include <functional>
#include <span>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

#include "socpuppet/core/trace.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/memory.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/registry.h"
#include "socpuppet/platform/tracer.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/test_components.h"

namespace socpuppet {

using ::testing::ElementsAre;

namespace {

// The memory behind a BusDriver's socket, as a model's logic reaches it.
using ItsMemory = SocketMemory<decltype(BusDriver::socket)>;

// A BusDriver whose socket reaches a 0x100-byte RAM directly.
struct ASocketToARam {
  explicit ASocketToARam(std::function<void(BusDriver&)> body)
      : driver{"driver", std::move(body)} {
    driver.socket.bind(ram.socket);
  }

  BusDriver driver;
  Memory ram{"ram", 0x100};
};

// A BusDriver whose socket reaches the same RAM through a tracer, which
// hands out no direct pointer, so that every access is seen.
struct ASocketToATracedRam {
  explicit ASocketToATracedRam(std::function<void(BusDriver&)> body)
      : driver{"driver", std::move(body)} {
    driver.socket.bind(tracer.target);
    tracer.initiator.bind(ram.socket);
  }

  Trace trace;
  BusDriver driver;
  Tracer tracer{"tracer", "driver.socket", "ram.socket", trace};
  Memory ram{"ram", 0x100};
};

// A BusDriver whose socket reaches two 0x100-byte RAMs through a router,
// each at an address of its own.
struct ASocketToTwoRoutedRams {
  static constexpr std::uint64_t kLowRam = 0x1000;
  static constexpr std::uint64_t kHighRam = 0x8000'0000;

  explicit ASocketToTwoRoutedRams(const std::function<void(BusDriver&)>& body)
      : platform{WithABusDriver(body)} {
    platform.Add("driver", "bus_driver");
    platform.Add("bus", "router",
                 {
                     {"inputs", 1},
                     {"outputs", 2},
                     {"out0.base", kLowRam},
                     {"out0.size", 0x100},
                     {"out1.base", kHighRam},
                     {"out1.size", 0x100},
                 });
    platform.Add("low_ram", "memory", {{"size", 0x100}});
    platform.Add("high_ram", "memory", {{"size", 0x100}});
    platform.Bind("driver.socket", "bus.target");
    platform.Bind("bus.out0", "low_ram.socket");
    platform.Bind("bus.out1", "high_ram.socket");
    platform.Elaborate();
  }

  static Registry WithABusDriver(const std::function<void(BusDriver&)>& body) {
    Registry registry = BuiltinComponents();
    AddBusDriver(registry, "bus_driver", body);
    return registry;
  }

  Platform platform;
};

// A target that lets an initiator write its bytes directly, and not read
// them.
class WrittenDirectlyOnly : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<WrittenDirectlyOnly> socket{"socket"};

  explicit WrittenDirectlyOnly(const sc_core::sc_module_name& name)
      : sc_module(name) {
    socket.register_get_direct_mem_ptr(
        this, &WrittenDirectlyOnly::get_direct_mem_ptr);
  }

 private:
  bool get_direct_mem_ptr(tlm::tlm_generic_payload&, tlm::tlm_dmi& direct) {
    direct.set_dmi_ptr(bytes_.data());
    direct.set_start_address(0);
    direct.set_end_address(bytes_.size() - 1);
    direct.allow_write();
    return true;
  }

  std::array<std::uint8_t, 0x100> bytes_{};
};

// A BusDriver whose socket reaches such a target.
struct ASocketToATargetWrittenDirectlyOnly {
  explicit ASocketToATargetWrittenDirectlyOnly(
      std::function<void(BusDriver&)> body)
      : driver{"driver", std::move(body)} {
    driver.socket.bind(target.socket);
  }

  BusDriver driver;
  WrittenDirectlyOnly target{"target"};
};

}  // namespace

TEST(WhenASocketReachesARam, ItsMemoryShowsTheBytesThatAreThere) {
  std::vector<std::uint8_t> shown;
  const ASocketToARam reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};
    memory.Write(0x10, std::array<std::uint8_t, 4>{1, 2, 3, 4});

    const std::span<const std::uint8_t> view = memory.View(0x10, 4);
    shown.assign(view.begin(), view.end());
  }};

  sc_core::sc_start();

  EXPECT_THAT(shown, ElementsAre(1, 2, 3, 4));
}

TEST(WhenASocketReachesARam, ItsMemoryShowsWhatIsWrittenThereLater) {
  std::vector<std::uint8_t> shown;
  const ASocketToARam reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};
    const std::span<const std::uint8_t> view = memory.View(0x10, 4);

    memory.Write(0x10, std::array<std::uint8_t, 4>{5, 6, 7, 8});
    shown.assign(view.begin(), view.end());
  }};

  sc_core::sc_start();

  EXPECT_THAT(shown, ElementsAre(5, 6, 7, 8));
}

// The RAM is 0x100 bytes long.
TEST(WhenASocketReachesARam, BytesThatRunToItsEndAreShown) {
  bool shown = false;
  const ASocketToARam reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};

    shown = !memory.View(0xFC, 4).empty();
  }};

  sc_core::sc_start();

  EXPECT_TRUE(shown);
}

TEST(WhenASocketReachesARam, BytesThatRunPastItsEndAreNotShown) {
  bool shown = true;
  const ASocketToARam reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};

    shown = !memory.View(0xFE, 4).empty();
  }};

  sc_core::sc_start();

  EXPECT_FALSE(shown);
}

// ⚠️ A RAM hands out its whole range whatever address it is asked about,
// one past its end among them.
TEST(WhenASocketReachesARam, BytesThatStartPastItsEndAreNotShown) {
  bool shown = true;
  const ASocketToARam reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};

    shown = !memory.View(0x200, 4).empty();
  }};

  sc_core::sc_start();

  EXPECT_FALSE(shown);
}

TEST(WhenASocketsTargetHandsOutNoDirectPointer, ItsMemoryShowsNothing) {
  bool shown = true;
  const ASocketToATracedRam reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};

    shown = !memory.View(0x10, 4).empty();
  }};

  sc_core::sc_start();

  EXPECT_FALSE(shown);
}

TEST(WhenASocketReachesARamThroughARouter,
     ItsMemoryShowsTheBytesAtTheAddressTheRouterGivesThem) {
  std::vector<std::uint8_t> shown;
  ASocketToTwoRoutedRams reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};
    memory.Write(ASocketToTwoRoutedRams::kLowRam + 0x10,
                 std::array<std::uint8_t, 4>{1, 2, 3, 4});
    memory.Write(ASocketToTwoRoutedRams::kHighRam + 0x10,
                 std::array<std::uint8_t, 4>{5, 6, 7, 8});

    const std::span<const std::uint8_t> view =
        memory.View(ASocketToTwoRoutedRams::kHighRam + 0x10, 4);
    shown.assign(view.begin(), view.end());
  }};

  reached.platform.Run();

  EXPECT_THAT(shown, ElementsAre(5, 6, 7, 8));
}

TEST(WhenASocketsTargetLetsItsBytesBeWrittenDirectlyAndNotRead,
     ItsMemoryShowsNothing) {
  bool shown = true;
  const ASocketToATargetWrittenDirectlyOnly reached{[&](BusDriver& bus) {
    ItsMemory memory{bus.socket};

    shown = !memory.View(0x10, 4).empty();
  }};

  sc_core::sc_start();

  EXPECT_FALSE(shown);
}

}  // namespace socpuppet
