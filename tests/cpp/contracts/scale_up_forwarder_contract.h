#ifndef TESTS_CPP_CONTRACTS_SCALE_UP_FORWARDER_CONTRACT_H_
#define TESTS_CPP_CONTRACTS_SCALE_UP_FORWARDER_CONTRACT_H_

#include <array>
#include <cstdint>
#include <functional>
#include <memory>
#include <ostream>
#include <span>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <gtest/gtest.h>
#include <systemc>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/run_free.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/registry.h"
#include "socpuppet/regs/scale_up_forwarder.h"
#include "socpuppet/regs/scale_up_port.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/scale_up_card.h"
#include "tests/cpp/support/test_components.h"

// What cards that forward for each other may rely on of a card's forwarder
// (docs/models/scale-up-forwarder.md), whatever stands in their links'
// place.
//
// Three cards, "a", "b" and "c", each a bus driver in the place of its CPU,
// its tensor engine and its host, with a memory, a port and a forwarder of
// two neighbours:
//
//   <card>.driver ─▶ <card>.bus ─┬─ kMemoryBase ────▶ <card>.memory
//                                ├─ kPortBase ──────▶ <card>.port.cpu
//                                ├─ kForwarderBase ─▶ <card>.forwarder.host
//                                └─ kPeers ─────────▶ <card>.port.engine
//   <card>.port.local ─▶ <card>.bus
//   <card>.port ══ <card>.forwarder, port 0
//
// They are an L, a to b along a row and b to c along a column, and a's way to
// c is by b. The third side joins c back to a, and only a table that goes
// round uses it:
//
//   a ═1═════1═ b
//   ║2          ║2
//   ╚═════2═ c ═1
//
// To hold a way of joining two forwarders to this contract, write a rig for
// it and
//   INSTANTIATE_TYPED_TEST_SUITE_P(Mine, ScaleUpForwarderContract,
//                                  ::testing::Types<MyRig>);
// A rig has:
//   static void Register(socpuppet::Registry&, socpuppet::ProcessBridges&)
//       adds whatever it is made of that the built-in components have not
//   static void Join(socpuppet::Platform&, const End& one, const End& other)
//       joins the two ends' forwarders, both ways
//   static bool Quiet()
//       whether nothing of the rig's own holds a message on its way: a run
//       goes on, after its scripts are done, until that is so

namespace scale_up_forwarding {

using scale_up_contract::AMoment;
using scale_up_contract::kMemoryBase;
using scale_up_contract::kMemorySize;
using scale_up_contract::kPeers;
using scale_up_contract::kPeersSize;
using scale_up_contract::kPortBase;
using scale_up_contract::kWindowBase;
using scale_up_contract::kWindowLength;
using scale_up_contract::PeerAtomic;
using scale_up_contract::PeerRead;
using scale_up_contract::PeerWrite;
using scale_up_contract::TakeIdAndOpenTheWindow;
using scale_up_contract::TrainTheLink;
using scale_up_contract::WaitUntil;
using socpuppet::ScaleUpOutcome;

// One end of a link: a card, and which of its forwarder's ports.
struct End {
  std::string card;
  std::uint32_t port;
};

inline constexpr std::uint64_t kForwarderBase = 0x1001'0000;
inline constexpr std::uint32_t kPortCount = 3;
// The card's own port, and what each neighbour is on.
inline constexpr std::uint32_t kOwnPort = 0;
inline constexpr std::uint32_t kAsPortToB = 1;
inline constexpr std::uint32_t kAsPortToC = 2;
inline constexpr std::uint32_t kBsPortToA = 1;
inline constexpr std::uint32_t kBsPortToC = 2;
inline constexpr std::uint32_t kCsPortToB = 1;
inline constexpr std::uint32_t kCsPortToA = 2;

inline constexpr std::uint16_t kIdOfA = 0x0A;
inline constexpr std::uint16_t kIdOfB = 0x2B;
inline constexpr std::uint16_t kIdOfC = 0x3C;
// An ID no card has.
inline constexpr std::uint16_t kNobody = 0x3FF;

// A row of a forwarder's table.
struct Row {
  std::uint16_t id;
  std::uint32_t port;
};

struct Card {
  std::string_view name;
  std::uint16_t id;
  std::uint32_t serial;
  std::array<Row, 3> table;
};

// The cards as an L: each table goes by b.
inline constexpr Card kA{
    .name = "a",
    .id = kIdOfA,
    .serial = 0x5E1A,
    .table =
        std::array{
            Row{.id = kIdOfA, .port = kOwnPort},
            Row{.id = kIdOfB, .port = kAsPortToB},
            Row{.id = kIdOfC, .port = kAsPortToB},
        },
};
inline constexpr Card kB{
    .name = "b",
    .id = kIdOfB,
    .serial = 0x5E1B,
    .table =
        std::array{
            Row{.id = kIdOfA, .port = kBsPortToA},
            Row{.id = kIdOfB, .port = kOwnPort},
            Row{.id = kIdOfC, .port = kBsPortToC},
        },
};
inline constexpr Card kC{
    .name = "c",
    .id = kIdOfC,
    .serial = 0x5E1C,
    .table =
        std::array{
            Row{.id = kIdOfA, .port = kCsPortToB},
            Row{.id = kIdOfB, .port = kCsPortToB},
            Row{.id = kIdOfC, .port = kOwnPort},
        },
};

using CardScript = std::function<void(BusDriver&)>;
// What a card with nothing of its own to do does: a script, as a function.
inline void Idle(BusDriver& /*bus*/) {}

// ---- The host's part, on a card's forwarder.

// The register of `port` in the per-port array that starts at `array`.
inline std::uint32_t ReadOfPort(BusDriver& bus, std::uint64_t array,
                                std::uint32_t port) {
  return bus.Read32(kForwarderBase + array + (port * sizeof(std::uint32_t)));
}
inline void WriteOfPort(BusDriver& bus, std::uint64_t array, std::uint32_t port,
                        std::uint32_t value) {
  bus.Write32(kForwarderBase + array + (port * sizeof(std::uint32_t)), value);
}

inline bool PortIsUp(BusDriver& bus, std::uint32_t port) {
  return (ReadOfPort(bus, SCALE_UP_FORWARDER_PORT_STATUS, port) &
          SCALE_UP_FORWARDER_PORT_STATUS_UP) != 0;
}
inline void WaitUntilUp(BusDriver& bus, std::uint32_t port) {
  while (!PortIsUp(bus, port)) bus.WaitFor(AMoment());
}
// How long the cards' links take to train in these tests, and how many
// moments that is.
inline constexpr std::uint64_t kTrainingNs = 1'000;
inline constexpr int kTrainingMoments = 10;
// Whether the link of `port` comes to be up, or down, within far more than a
// training takes: a test of a link that never does fails, and does not hang.
inline bool Becomes(BusDriver& bus, std::uint32_t port, bool up) {
  for (int look = 0; look < 100 * kTrainingMoments; ++look) {
    if (PortIsUp(bus, port) == up) return true;
    bus.WaitFor(AMoment());
  }
  return false;
}
inline bool ComesUp(BusDriver& bus, std::uint32_t port) {
  return Becomes(bus, port, /*up=*/true);
}
inline bool GoesDown(BusDriver& bus, std::uint32_t port) {
  return Becomes(bus, port, /*up=*/false);
}
inline void HoldDown(BusDriver& bus, std::uint32_t port) {
  WriteOfPort(bus, SCALE_UP_FORWARDER_PORT_CONTROL, port,
              SCALE_UP_FORWARDER_PORT_CONTROL_DOWN);
}
inline void LetUp(BusDriver& bus, std::uint32_t port) {
  WriteOfPort(bus, SCALE_UP_FORWARDER_PORT_CONTROL, port, 0);
}

inline void ClearChanged(BusDriver& bus, std::uint32_t port) {
  WriteOfPort(bus, SCALE_UP_FORWARDER_PORT_STATUS, port,
              SCALE_UP_FORWARDER_PORT_STATUS_CHANGED);
}

// Has the forwarder interrupt its host when a neighbour's link changes from
// now on, and for nothing that changed before.
inline constexpr std::uint32_t kNeighboursPorts =
    (1U << kAsPortToB) | (1U << kAsPortToC);
inline void InterruptWhenALinkChanges(BusDriver& bus) {
  for (std::uint32_t port = 0; port < kPortCount; ++port) {
    ClearChanged(bus, port);
  }
  bus.Write32(kForwarderBase + SCALE_UP_FORWARDER_INTERRUPT_ENABLE,
              kNeighboursPorts);
}

inline void WriteRow(BusDriver& bus, const Row& row) {
  bus.Write32(kForwarderBase + SCALE_UP_FORWARDER_ROUTE_ID, row.id);
  bus.Write32(kForwarderBase + SCALE_UP_FORWARDER_ROUTE,
              row.port | SCALE_UP_FORWARDER_ROUTE_VALID);
}
inline void RemoveRow(BusDriver& bus, std::uint16_t id) {
  bus.Write32(kForwarderBase + SCALE_UP_FORWARDER_ROUTE_ID, id);
  bus.Write32(kForwarderBase + SCALE_UP_FORWARDER_ROUTE, 0);
}

// Whether the card's fabric is marked ready, as its forwarder says.
inline bool IsReady(BusDriver& bus) {
  return (bus.Read32(kForwarderBase + SCALE_UP_FORWARDER_READY) &
          SCALE_UP_FORWARDER_READY_READY) != 0;
}
inline void MarkReady(BusDriver& bus, bool ready) {
  bus.Write32(kForwarderBase + SCALE_UP_FORWARDER_READY,
              ready ? SCALE_UP_FORWARDER_READY_READY : 0U);
}

// What a forwarder says of the last access refused.
struct Refusal {
  std::uint32_t reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NONE;
  std::uint32_t id = 0;
  std::uint32_t port = 0;
  bool beyond = false;
  bool operator==(const Refusal&) const = default;
};
// How gtest says one.
inline void PrintTo(const Refusal& refusal, std::ostream* out) {
  *out << "{reason " << refusal.reason << ", ID " << refusal.id << ", port "
       << refusal.port << (refusal.beyond ? ", beyond" : ", here") << "}";
}
// The last refusal of an access that came in by `port`.
inline Refusal LastRefusal(BusDriver& bus, std::uint32_t port) {
  const std::uint32_t said =
      ReadOfPort(bus, SCALE_UP_FORWARDER_PORT_REFUSED, port);
  return {
      .reason = (said & SCALE_UP_FORWARDER_PORT_REFUSED_REASON_MASK) >>
                SCALE_UP_FORWARDER_PORT_REFUSED_REASON_SHIFT,
      .id = said & SCALE_UP_FORWARDER_PORT_REFUSED_ID_MASK,
      .port = (said & SCALE_UP_FORWARDER_PORT_REFUSED_PORT_MASK) >>
              SCALE_UP_FORWARDER_PORT_REFUSED_PORT_SHIFT,
      .beyond = (said & SCALE_UP_FORWARDER_PORT_REFUSED_BEYOND) != 0,
  };
}

// What a forwarder's port has sent.
struct Sent {
  std::uint32_t reads = 0;
  std::uint32_t writes = 0;
  std::uint32_t atomics = 0;
  std::uint32_t bytes = 0;
  std::uint32_t forwarded = 0;
  std::uint32_t forwarded_bytes = 0;
  bool operator==(const Sent&) const = default;
};
inline Sent SentBy(BusDriver& bus, std::uint32_t port) {
  const auto count = [&](std::uint64_t array) {
    return ReadOfPort(bus, array, port);
  };
  return {
      .reads = count(SCALE_UP_FORWARDER_PORT_READS),
      .writes = count(SCALE_UP_FORWARDER_PORT_WRITES),
      .atomics = count(SCALE_UP_FORWARDER_PORT_ATOMICS),
      .bytes = count(SCALE_UP_FORWARDER_PORT_BYTES),
      .forwarded = count(SCALE_UP_FORWARDER_PORT_FORWARDED),
      .forwarded_bytes = count(SCALE_UP_FORWARDER_PORT_FORWARDED_BYTES),
  };
}

// A read by a of c's window that is refused: how it went, and what a's
// forwarder and b's say of it.
struct ARefusedRead {
  ScaleUpOutcome outcome = ScaleUpOutcome::kDone;
  Refusal at_a;
  Refusal at_b;
};

template <typename Rig>
class ScaleUpForwarderContract : public ::testing::Test {
 protected:
  // The default parts: each card's firmware asks for its links and takes its
  // ID and window, its host writes its table, and once every link of every
  // card is up each runs its own steps. A card with none is idle from then
  // on: nothing runs on it.
  void Run(CardScript on_a, CardScript on_b = Idle, CardScript on_c = Idle) {
    RunRaw(AfterBringingUp(kA, std::move(on_a)),
           AfterBringingUp(kB, std::move(on_b)),
           AfterBringingUp(kC, std::move(on_c)));
  }

  // Has a read c's window once `spoil` has been done on b, which stands
  // between them.
  ARefusedRead AReadsCOnceBHas(const CardScript& spoil) {
    ARefusedRead read;
    bool spoiled = false;
    bool a_has_read = false;
    Run(
        [&](BusDriver& a) {
          WaitUntil(a, spoiled);
          std::array<std::uint8_t, 4> bytes{};
          read.outcome = PeerRead(a, kIdOfC, 0, bytes);
          read.at_a = LastRefusal(a, kOwnPort);
          a_has_read = true;
        },
        [&](BusDriver& b) {
          spoil(b);
          spoiled = true;
          WaitUntil(b, a_has_read);
          read.at_b = LastRefusal(b, kBsPortToA);
        });
    return read;
  }

  // Each script as it is, with nothing brought up first.
  void RunRaw(CardScript on_a, CardScript on_b, CardScript on_c) {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    socpuppet::ProcessBridges bridges;
    Rig::Register(registry, bridges);
    int still_running = 3;
    const auto add_driver = [&](const std::string& card, CardScript script) {
      AddBusDriver(registry, "driver_on_" + card,
                   [&still_running, script = std::move(script)](BusDriver& b) {
                     script(b);
                     --still_running;
                   });
      AddLineDriver(registry, "resetter_on_" + card,
                    [this, card = card](LineDriver& line) {
                      for (;;) {
                        line.WaitFor(AMoment());
                        line.Set(reset_asked_ == card);
                        if (reset_asked_ == card) reset_asked_.clear();
                      }
                    });
    };
    add_driver("a", std::move(on_a));
    add_driver("b", std::move(on_b));
    add_driver("c", std::move(on_c));
    AddLineWatcher(registry, "line_watcher");
    platform_ = std::make_unique<socpuppet::Platform>(std::move(registry));
    for (const std::string card : {"a", "b", "c"}) AddCard(card);
    Rig::Join(*platform_, {.card = "a", .port = kAsPortToB},
              {.card = "b", .port = kBsPortToA});
    Rig::Join(*platform_, {.card = "b", .port = kBsPortToC},
              {.card = "c", .port = kCsPortToB});
    Rig::Join(*platform_, {.card = "c", .port = kCsPortToA},
              {.card = "a", .port = kAsPortToC});
    platform_->Elaborate();
    socpuppet::RunFree(*platform_, bridges,
                       [&] { return still_running == 0 && Rig::Quiet(); });
  }

  // From a script: resets the card named `card`, as its host's RESET does,
  // and returns once it has been.
  void Reset(BusDriver& bus, const std::string& card) {
    reset_asked_ = card;
    while (!reset_asked_.empty()) bus.WaitFor(AMoment());
    bus.WaitFor(AMoment());
  }

  // What a card's own memory holds, as a debugger on it sees it.
  std::uint32_t WordInMemoryOf(const std::string& card, std::uint64_t at) {
    std::array<std::uint8_t, 4> bytes{};
    platform_->DebugRead(card + ".driver.socket", kMemoryBase + at,
                         std::as_writable_bytes(std::span{bytes}));
    return socpuppet::LoadLittleEndian<std::uint32_t>(bytes);
  }

  // How many times the forwarder of the card named `card` has interrupted
  // its host, a moment on: its line rises just after what raises it, and not
  // during it.
  int InterruptsAMomentOn(BusDriver& bus, const std::string& card) const {
    bus.WaitFor(AMoment());
    return platform_->template ModuleAt<LineWatcher>(card + ".irq0").Rises();
  }

  static void BringUp(BusDriver& bus, const Card& card) {
    TrainTheLink(bus, card.serial);
    TakeIdAndOpenTheWindow(bus, card.id);
    for (const Row& row : card.table) {
      WriteRow(bus, row);
    }
    for (std::uint32_t port = 0; port < kPortCount; ++port) {
      WaitUntilUp(bus, port);
    }
  }

 private:
  CardScript AfterBringingUp(const Card& card, CardScript steps) {
    return [this, card, steps = std::move(steps)](BusDriver& bus) {
      BringUp(bus, card);
      ++cards_up_;
      while (cards_up_ != 3) bus.WaitFor(AMoment());
      steps(bus);
    };
  }

  void AddCard(const std::string& card) {
    platform_->Add(card + ".driver", "driver_on_" + card);
    platform_->Add(card + ".resetter", "resetter_on_" + card);
    platform_->Add(card + ".bus", "router",
                   {
                       {"inputs", 2},
                       {"outputs", 4},
                       {"out0.base", kMemoryBase},
                       {"out0.size", kMemorySize},
                       {"out1.base", kPortBase},
                       {"out1.size", SCALE_UP_PORT_SIZE},
                       {"out2.base", kPeers},
                       {"out2.size", kPeersSize},
                       {"out3.base", kForwarderBase},
                       {"out3.size", SCALE_UP_FORWARDER_SIZE},
                   });
    platform_->Add(card + ".memory", "memory", {{"size", kMemorySize}});
    platform_->Add(card + ".port", "scale_up_port",
                   {{"training_ns", kTrainingNs}});
    platform_->Add(
        card + ".forwarder", "scale_up_forwarder",
        {{"neighbours", kPortCount - 1}, {"training_ns", kTrainingNs}});
    platform_->Bind(card + ".driver.socket", card + ".bus.target");
    platform_->Bind(card + ".bus.out0", card + ".memory.socket");
    platform_->Bind(card + ".bus.out1", card + ".port.cpu");
    platform_->Bind(card + ".bus.out2", card + ".port.engine");
    platform_->Bind(card + ".bus.out3", card + ".forwarder.host");
    platform_->Bind(card + ".port.local", card + ".bus.in1");
    platform_->Bind(card + ".port.link", card + ".forwarder.from_port0");
    platform_->Bind(card + ".forwarder.to_port0", card + ".port.from_link");
    platform_->Bind(card + ".resetter.line", card + ".port.reset");
    platform_->Bind(card + ".resetter.line", card + ".forwarder.reset");
    platform_->Add(card + ".irq0", "line_watcher");
    platform_->Bind(card + ".forwarder.irq0", card + ".irq0.line");
  }

  int cards_up_ = 0;
  // The card a script wants reset, until it has been.
  std::string reset_asked_;
  std::unique_ptr<socpuppet::Platform> platform_;
};

TYPED_TEST_SUITE_P(ScaleUpForwarderContract);

// ---- The links.

TYPED_TEST_P(ScaleUpForwarderContract,
             EachLinkComesUpAndEachEndKnowsTheCardAtTheOther) {
  std::array<std::uint32_t, kPortCount> at_a{};
  std::array<std::uint32_t, kPortCount> at_b{};
  const auto far_ends = [](std::array<std::uint32_t, kPortCount>& seen) {
    return [&seen](BusDriver& bus) {
      for (std::uint32_t port = 0; port < kPortCount; ++port) {
        seen[port] = ReadOfPort(bus, SCALE_UP_FORWARDER_PORT_FAR_END, port);
      }
    };
  };

  this->Run(far_ends(at_a), far_ends(at_b));

  EXPECT_EQ(at_a, (std::array{kA.serial, kB.serial, kC.serial}));
  EXPECT_EQ(at_b, (std::array{kB.serial, kA.serial, kC.serial}));
}

TYPED_TEST_P(ScaleUpForwarderContract,
             ALinkIsUpOnlyOnceTheFirmwareAtBothItsEndsHasAskedForIt) {
  bool up_before_b_asked = true;
  bool b_may_ask = false;
  bool up_at_a = false;
  bool up_at_b = false;

  this->RunRaw(
      [&](BusDriver& a) {
        TrainTheLink(a, kA.serial);
        a.WaitFor(2 * kTrainingMoments * AMoment());
        up_before_b_asked = PortIsUp(a, kAsPortToB);
        b_may_ask = true;
        up_at_a = ComesUp(a, kAsPortToB);
      },
      [&](BusDriver& b) {
        WaitUntil(b, b_may_ask);
        TrainTheLink(b, kB.serial);
        up_at_b = ComesUp(b, kBsPortToA);
      },
      Idle);

  EXPECT_FALSE(up_before_b_asked);
  EXPECT_TRUE(up_at_a);
  EXPECT_TRUE(up_at_b);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             ALinkHeldDownAtOneEndIsDownAtBothAndTrainsAgainOnceItIsLetUp) {
  bool held = false;
  bool b_has_looked = false;
  bool let_up = false;
  bool down_at_a = false;
  bool down_at_b = false;
  bool up_at_a_after = false;
  bool up_at_b_after = false;

  this->Run(
      [&](BusDriver& a) {
        HoldDown(a, kAsPortToB);
        held = true;
        WaitUntil(a, b_has_looked);
        down_at_a = !PortIsUp(a, kAsPortToB);
        LetUp(a, kAsPortToB);
        let_up = true;
        up_at_a_after = ComesUp(a, kAsPortToB);
      },
      [&](BusDriver& b) {
        WaitUntil(b, held);
        down_at_b = GoesDown(b, kBsPortToA);
        b_has_looked = true;
        WaitUntil(b, let_up);
        up_at_b_after = ComesUp(b, kBsPortToA);
      });

  EXPECT_TRUE(down_at_a);
  EXPECT_TRUE(down_at_b);
  EXPECT_TRUE(up_at_a_after);
  EXPECT_TRUE(up_at_b_after);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             TwoLinksHeldDownOneAfterTheOtherAreBothDownAtTheirFarEnds) {
  bool held = false;
  bool down_at_b = false;
  bool down_at_c = false;

  this->Run(
      [&](BusDriver& a) {
        HoldDown(a, kAsPortToB);
        // On a link that takes its time, b is still being told.
        a.WaitFor(AMoment());
        HoldDown(a, kAsPortToC);
        held = true;
      },
      [&](BusDriver& b) {
        WaitUntil(b, held);
        down_at_b = GoesDown(b, kBsPortToA);
      },
      [&](BusDriver& c) {
        WaitUntil(c, held);
        down_at_c = GoesDown(c, kCsPortToA);
      });

  EXPECT_TRUE(down_at_b);
  EXPECT_TRUE(down_at_c);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             ALinkHeldDownAsItIsComingUpIsDownAtBothEnds) {
  bool b_has_asked = false;
  bool held = false;
  bool down_at_a = false;
  bool down_at_b = false;

  this->RunRaw(
      [&](BusDriver& a) {
        WaitUntil(a, b_has_asked);
        TrainTheLink(a, kA.serial);
        // The forwarder now trains the link. On one that takes its time, b
        // has said yes by then, and a has not heard it yet.
        a.WaitFor((kTrainingMoments + 4) * AMoment());
        HoldDown(a, kAsPortToB);
        held = true;
        a.WaitFor(2 * kTrainingMoments * AMoment());
        down_at_a = !PortIsUp(a, kAsPortToB);
      },
      [&](BusDriver& b) {
        TrainTheLink(b, kB.serial);
        b.WaitFor(2 * kTrainingMoments * AMoment());
        b_has_asked = true;
        WaitUntil(b, held);
        down_at_b = GoesDown(b, kBsPortToA);
      },
      Idle);

  EXPECT_TRUE(down_at_a);
  EXPECT_TRUE(down_at_b);
}

TYPED_TEST_P(ScaleUpForwarderContract, ACardResetForgetsItsTable) {
  std::uint32_t route_after = SCALE_UP_FORWARDER_ROUTE_VALID;

  this->Run(Idle, [&](BusDriver& b) {
    this->Reset(b, "b");
    b.Write32(kForwarderBase + SCALE_UP_FORWARDER_ROUTE_ID, kIdOfC);
    route_after = b.Read32(kForwarderBase + SCALE_UP_FORWARDER_ROUTE);
  });

  EXPECT_EQ(route_after, 0U);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             ACardResetTakesItsLinksDownUntilItsFirmwareAsksAgain) {
  bool b_was_reset = false;
  bool a_has_looked = false;
  bool down_at_a = false;
  bool up_at_a_after = false;

  this->Run(
      [&](BusDriver& a) {
        WaitUntil(a, b_was_reset);
        down_at_a = GoesDown(a, kAsPortToB);
        a_has_looked = true;
        up_at_a_after = ComesUp(a, kAsPortToB);
      },
      [&](BusDriver& b) {
        this->Reset(b, "b");
        b_was_reset = true;
        WaitUntil(b, a_has_looked);
        TrainTheLink(b, kB.serial);
      });

  EXPECT_TRUE(down_at_a);
  EXPECT_TRUE(up_at_a_after);
}

// ---- The mark that the fabric is ready.

TYPED_TEST_P(ScaleUpForwarderContract,
             ACardWithItsTableIsNotReadyUntilItsHostMarksIt) {
  bool with_a_table_alone = true;
  bool once_marked = false;

  this->Run([&](BusDriver& a) {
    with_a_table_alone = IsReady(a);
    MarkReady(a, true);
    once_marked = IsReady(a);
  });

  EXPECT_FALSE(with_a_table_alone);
  EXPECT_TRUE(once_marked);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             ACardIsNoLongerReadyOnceItsHostTakesTheMarkBack) {
  bool once_unmarked = true;

  this->Run([&](BusDriver& a) {
    MarkReady(a, true);
    MarkReady(a, false);
    once_unmarked = IsReady(a);
  });

  EXPECT_FALSE(once_unmarked);
}

TYPED_TEST_P(ScaleUpForwarderContract, ACardResetIsNoLongerReady) {
  bool ready_before = false;
  bool ready_after = true;

  this->Run(Idle, [&](BusDriver& b) {
    MarkReady(b, true);
    ready_before = IsReady(b);
    this->Reset(b, "b");
    ready_after = IsReady(b);
  });

  EXPECT_TRUE(ready_before);
  EXPECT_FALSE(ready_after);
}

// ---- The interrupt.

TYPED_TEST_P(ScaleUpForwarderContract,
             ALinkHeldDownAtTheFarEndInterruptsTheHostOnceAndAgainOnceItIsUp) {
  bool enabled = false;
  bool a_has_looked = false;
  int before = -1;
  int once_down = -1;
  int once_up = -1;

  this->Run(
      [&](BusDriver& a) {
        InterruptWhenALinkChanges(a);
        before = this->InterruptsAMomentOn(a, "a");
        enabled = true;
        GoesDown(a, kAsPortToB);
        once_down = this->InterruptsAMomentOn(a, "a");
        ClearChanged(a, kAsPortToB);
        a_has_looked = true;
        ComesUp(a, kAsPortToB);
        once_up = this->InterruptsAMomentOn(a, "a");
      },
      [&](BusDriver& b) {
        WaitUntil(b, enabled);
        HoldDown(b, kBsPortToA);
        WaitUntil(b, a_has_looked);
        LetUp(b, kBsPortToA);
      });

  EXPECT_EQ(before, 0);
  EXPECT_EQ(once_down, 1);
  EXPECT_EQ(once_up, 2);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             ACardResetInterruptsNobodyUntilItsHostEnablesItAgain) {
  int once_reset = -1;
  int once_up_again = -1;
  int once_enabled = -1;

  this->Run(Idle, [&](BusDriver& b) {
    InterruptWhenALinkChanges(b);
    this->Reset(b, "b");
    once_reset = this->InterruptsAMomentOn(b, "b");
    TrainTheLink(b, kB.serial);
    ComesUp(b, kBsPortToA);
    once_up_again = this->InterruptsAMomentOn(b, "b");
    b.Write32(kForwarderBase + SCALE_UP_FORWARDER_INTERRUPT_ENABLE,
              kNeighboursPorts);
    once_enabled = this->InterruptsAMomentOn(b, "b");
  });

  EXPECT_EQ(once_up_again, once_reset);
  EXPECT_EQ(once_enabled, once_reset + 1);
}

// ---- What is forwarded.

TYPED_TEST_P(ScaleUpForwarderContract,
             AnAccessForACardTwoLinksAwayReachesItsWindowThroughAnIdleCard) {
  const std::array<std::uint8_t, 8> written{1, 2, 3, 4, 5, 6, 7, 8};
  std::array<std::uint8_t, 8> read_back{};

  this->Run([&](BusDriver& a) {
    PeerWrite(a, kIdOfC, 0x10, written);
    PeerRead(a, kIdOfC, 0x10, read_back);
  });

  EXPECT_EQ(read_back, written);
  EXPECT_EQ(this->WordInMemoryOf("c", kWindowBase + 0x10), 0x0403'0201U);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             AnAccessForACardOneLinkAwayReachesItsWindow) {
  this->Run([&](BusDriver& a) {
    PeerWrite(a, kIdOfB, 0x10, std::array<std::uint8_t, 4>{1, 2, 3, 4});
  });

  EXPECT_EQ(this->WordInMemoryOf("b", kWindowBase + 0x10), 0x0403'0201U);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             TwoCardsAddingToOneWordOfAThirdsLoseNoUpdateWhenOneIsForwarded) {
  constexpr std::uint32_t kAdds = 20;
  const CardScript add_often = [](BusDriver& card) {
    for (std::uint32_t add = 0; add < kAdds; ++add) {
      std::uint32_t old = 0;
      PeerAtomic(card, kIdOfC, 0x30, socpuppet::ScaleUpAtomicOperation::kAdd, 1,
                 0, old);
      card.WaitFor(AMoment());
    }
  };

  this->Run(add_often, add_often);

  EXPECT_EQ(this->WordInMemoryOf("c", kWindowBase + 0x30), 2 * kAdds);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             AForwardedAtomicAnswersTheOldValueAndWritesTheNew) {
  std::uint32_t old = 0;
  bool stored = false;

  this->Run(
      [&](BusDriver& a) {
        WaitUntil(a, stored);
        PeerAtomic(a, kIdOfC, 0x20,
                   socpuppet::ScaleUpAtomicOperation::kCompareAndSwap, 9, 7,
                   old);
      },
      Idle,
      [&](BusDriver& c) {
        c.Write32(kMemoryBase + kWindowBase + 0x20, 7);
        stored = true;
      });

  EXPECT_EQ(old, 7U);
  EXPECT_EQ(this->WordInMemoryOf("c", kWindowBase + 0x20), 9U);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             EachPortCountsWhatItSentAndHowMuchOfItWasForwarded) {
  bool a_is_done = false;
  bool b_is_done = false;
  Sent a_to_b;
  Sent b_to_c;
  Sent c_to_its_port;

  this->Run(
      [&](BusDriver& a) {
        std::array<std::uint8_t, 16> bytes{};
        std::uint32_t old = 0;
        PeerRead(a, kIdOfC, 0, bytes);
        PeerWrite(a, kIdOfC, 0, bytes);
        PeerAtomic(a, kIdOfC, 0, socpuppet::ScaleUpAtomicOperation::kAdd, 1, 0,
                   old);
        a_to_b = SentBy(a, kAsPortToB);
        a_is_done = true;
      },
      [&](BusDriver& b) {
        WaitUntil(b, a_is_done);
        PeerWrite(b, kIdOfC, 0, std::array<std::uint8_t, 8>{});
        b_to_c = SentBy(b, kBsPortToC);
        b_is_done = true;
      },
      [&](BusDriver& c) {
        WaitUntil(c, b_is_done);
        c_to_its_port = SentBy(c, kOwnPort);
      });

  EXPECT_EQ(a_to_b, (Sent{.reads = 1, .writes = 1, .atomics = 1, .bytes = 36}));
  EXPECT_EQ(b_to_c, (Sent{.reads = 1,
                          .writes = 2,
                          .atomics = 1,
                          .bytes = 44,
                          .forwarded = 3,
                          .forwarded_bytes = 36}));
  EXPECT_EQ(c_to_its_port,
            (Sent{.reads = 1, .writes = 2, .atomics = 1, .bytes = 44}));
}

// ---- What is refused, and where.

TYPED_TEST_P(ScaleUpForwarderContract,
             WithTheFirstLinkDownAnAccessIsRefusedWhereItStarted) {
  ScaleUpOutcome read = ScaleUpOutcome::kDone;
  Refusal at_a;

  this->Run([&](BusDriver& a) {
    std::array<std::uint8_t, 4> bytes{};
    HoldDown(a, kAsPortToB);
    read = PeerRead(a, kIdOfC, 0, bytes);
    at_a = LastRefusal(a, kOwnPort);
  });

  EXPECT_EQ(read, ScaleUpOutcome::kLinkDown);
  EXPECT_EQ(at_a,
            (Refusal{.reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_LINK_DOWN,
                     .id = kIdOfC,
                     .port = kAsPortToB,
                     .beyond = false}));
}

TYPED_TEST_P(ScaleUpForwarderContract,
             WithTheSecondLinkDownAnAccessIsRefusedByTheCardBetween) {
  const ARefusedRead read =
      this->AReadsCOnceBHas([](BusDriver& b) { HoldDown(b, kBsPortToC); });

  EXPECT_EQ(read.outcome, ScaleUpOutcome::kLinkDown);
  EXPECT_EQ(read.at_a,
            (Refusal{.reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_LINK_DOWN,
                     .id = kIdOfC,
                     .port = kAsPortToB,
                     .beyond = true}));
  EXPECT_EQ(read.at_b,
            (Refusal{.reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_LINK_DOWN,
                     .id = kIdOfC,
                     .port = kBsPortToC,
                     .beyond = false}));
}

TYPED_TEST_P(ScaleUpForwarderContract,
             AnAccessForAnIdWithNoRouteAtItsOwnCardIsRefusedThere) {
  ScaleUpOutcome read = ScaleUpOutcome::kDone;
  Refusal at_a;

  this->Run([&](BusDriver& a) {
    std::array<std::uint8_t, 4> bytes{};
    read = PeerRead(a, kNobody, 0, bytes);
    at_a = LastRefusal(a, kOwnPort);
  });

  EXPECT_EQ(read, ScaleUpOutcome::kNoRoute);
  EXPECT_EQ(at_a,
            (Refusal{.reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NO_ROUTE,
                     .id = kNobody,
                     .port = 0,
                     .beyond = false}));
}

TYPED_TEST_P(ScaleUpForwarderContract,
             AnAccessForAnIdWithNoRouteAtTheCardBetweenIsRefusedByIt) {
  const ARefusedRead read =
      this->AReadsCOnceBHas([](BusDriver& b) { RemoveRow(b, kIdOfC); });

  EXPECT_EQ(read.outcome, ScaleUpOutcome::kNoRoute);
  EXPECT_TRUE(read.at_a.beyond);
  EXPECT_EQ(read.at_b,
            (Refusal{.reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NO_ROUTE,
                     .id = kIdOfC,
                     .port = 0,
                     .beyond = false}));
}

TYPED_TEST_P(ScaleUpForwarderContract,
             AnAccessWhoseRouteLeadsBackTheWayItCameIsRefused) {
  const ARefusedRead read = this->AReadsCOnceBHas(
      [](BusDriver& b) { WriteRow(b, {.id = kIdOfC, .port = kBsPortToA}); });

  EXPECT_EQ(read.outcome, ScaleUpOutcome::kNoRoute);
  EXPECT_EQ(read.at_b,
            (Refusal{.reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NO_ROUTE,
                     .id = kIdOfC,
                     .port = kBsPortToA,
                     .beyond = false}));
}

TYPED_TEST_P(ScaleUpForwarderContract,
             AnAccessTheTablesSendRoundAndRoundIsRefusedInTheEnd) {
  ScaleUpOutcome read = ScaleUpOutcome::kDone;
  bool a_has_read = false;
  Sent c_to_a;
  int rounds_laid = 0;
  const auto then_wait_for_the_others = [&](BusDriver& bus) {
    ++rounds_laid;
    const auto all_are_laid = [&] { return rounds_laid == 3; };
    while (!all_are_laid()) bus.WaitFor(AMoment());
  };

  this->Run(
      [&](BusDriver& a) {
        WriteRow(a, {.id = kNobody, .port = kAsPortToB});
        then_wait_for_the_others(a);
        std::array<std::uint8_t, 4> bytes{};
        read = PeerRead(a, kNobody, 0, bytes);
        a_has_read = true;
      },
      [&](BusDriver& b) {
        WriteRow(b, {.id = kNobody, .port = kBsPortToC});
        then_wait_for_the_others(b);
      },
      [&](BusDriver& c) {
        WriteRow(c, {.id = kNobody, .port = kCsPortToA});
        then_wait_for_the_others(c);
        WaitUntil(c, a_has_read);
        c_to_a = SentBy(c, kCsPortToA);
      });

  EXPECT_EQ(read, ScaleUpOutcome::kNoRoute);
  // It did go round.
  EXPECT_GT(c_to_a.forwarded, 0U);
}

TYPED_TEST_P(ScaleUpForwarderContract,
             AForwardedAccessOutsideTheFarWindowIsRefusedBeyond) {
  ScaleUpOutcome read = ScaleUpOutcome::kDone;
  Refusal at_a;

  this->Run([&](BusDriver& a) {
    std::array<std::uint8_t, 4> bytes{};
    read = PeerRead(a, kIdOfC, kWindowLength - 2, bytes);
    at_a = LastRefusal(a, kOwnPort);
  });

  EXPECT_EQ(read, ScaleUpOutcome::kOutsideWindow);
  EXPECT_EQ(
      at_a,
      (Refusal{.reason = SCALE_UP_FORWARDER_PORT_REFUSED_REASON_OUTSIDE_WINDOW,
               .id = kIdOfC,
               .port = kAsPortToB,
               .beyond = true}));
}

REGISTER_TYPED_TEST_SUITE_P(
    ScaleUpForwarderContract, EachLinkComesUpAndEachEndKnowsTheCardAtTheOther,
    ALinkIsUpOnlyOnceTheFirmwareAtBothItsEndsHasAskedForIt,
    ALinkHeldDownAtOneEndIsDownAtBothAndTrainsAgainOnceItIsLetUp,
    TwoLinksHeldDownOneAfterTheOtherAreBothDownAtTheirFarEnds,
    ALinkHeldDownAsItIsComingUpIsDownAtBothEnds, ACardResetForgetsItsTable,
    ACardResetTakesItsLinksDownUntilItsFirmwareAsksAgain,
    ACardWithItsTableIsNotReadyUntilItsHostMarksIt,
    ACardIsNoLongerReadyOnceItsHostTakesTheMarkBack, ACardResetIsNoLongerReady,
    AnAccessForACardTwoLinksAwayReachesItsWindowThroughAnIdleCard,
    AnAccessForACardOneLinkAwayReachesItsWindow,
    TwoCardsAddingToOneWordOfAThirdsLoseNoUpdateWhenOneIsForwarded,
    AForwardedAtomicAnswersTheOldValueAndWritesTheNew,
    EachPortCountsWhatItSentAndHowMuchOfItWasForwarded,
    WithTheFirstLinkDownAnAccessIsRefusedWhereItStarted,
    WithTheSecondLinkDownAnAccessIsRefusedByTheCardBetween,
    AnAccessForAnIdWithNoRouteAtItsOwnCardIsRefusedThere,
    AnAccessForAnIdWithNoRouteAtTheCardBetweenIsRefusedByIt,
    AnAccessWhoseRouteLeadsBackTheWayItCameIsRefused,
    AnAccessTheTablesSendRoundAndRoundIsRefusedInTheEnd,
    AForwardedAccessOutsideTheFarWindowIsRefusedBeyond,
    ALinkHeldDownAtTheFarEndInterruptsTheHostOnceAndAgainOnceItIsUp,
    ACardResetInterruptsNobodyUntilItsHostEnablesItAgain);

}  // namespace scale_up_forwarding

#endif  // TESTS_CPP_CONTRACTS_SCALE_UP_FORWARDER_CONTRACT_H_
