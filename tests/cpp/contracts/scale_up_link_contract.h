#ifndef TESTS_CPP_CONTRACTS_SCALE_UP_LINK_CONTRACT_H_
#define TESTS_CPP_CONTRACTS_SCALE_UP_LINK_CONTRACT_H_

#include <array>
#include <cstdint>
#include <functional>
#include <memory>
#include <set>
#include <span>
#include <string>
#include <utility>

#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/run_free.h"
#include "socpuppet/models/scale_up_link.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/registry.h"
#include "socpuppet/regs/scale_up_port.h"
#include "socpuppet/regs/scale_up_switch.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/test_components.h"

// What a card's scale-up port may rely on of the switch and of a peer
// (docs/models/scale-up-link.md), whatever stands between them.
//
// Two cards, "a" and "b", each a bus driver in the place of its CPU and its
// tensor engine, with its own memory and its own port, and a switch of two
// ports between them, which a third driver manages in the host's place:
//
//   <card>.driver ─▶ <card>.bus ─┬─ kMemoryBase ─▶ <card>.memory
//                                ├─ kPortBase ───▶ <card>.port.cpu
//                                └─ kPeers ──────▶ <card>.port.engine
//   <card>.port.local ─▶ <card>.bus
//   <card>.port ══ the rig's link ══ the switch's port (a is 0, b is 1)
//   manager ─▶ the switch's host registers
//
// A driver reaches a peer at kPeers plus the address in the peer's window,
// with a ScaleUpRoute that names the peer's ID.
//
// To hold a way of joining a port to the switch to this contract, write a
// rig for it and
//   INSTANTIATE_TYPED_TEST_SUITE_P(Mine, ScaleUpLinkContract,
//                                  ::testing::Types<MyRig>);
// A rig has:
//   static void Register(socpuppet::Registry&, socpuppet::ProcessBridges&)
//       adds whatever it is made of that the built-in components have not
//   static void Join(socpuppet::Platform&, const std::string& card,
//                    std::uint32_t switch_port)
//       joins `card`'s port ("<card>.port") to the switch's port
//       `switch_port` ("fabric.switch"), both ways

namespace scale_up_contract {

using socpuppet::ScaleUpOutcome;

inline constexpr std::uint64_t kMemoryBase = 0x0;
inline constexpr std::uint64_t kMemorySize = 0x1000;
inline constexpr std::uint64_t kPortBase = 0x1000'0000;
inline constexpr std::uint64_t kPeers = 0x2000'0000;
inline constexpr std::uint64_t kPeersSize = 0x1000'0000;
// Each card's window: a piece in the middle of its memory, so that an
// access that lands from the wrong base finds the wrong bytes.
inline constexpr std::uint32_t kWindowBase = 0x400;
inline constexpr std::uint32_t kWindowLength = 0x100;
// The switch's port each card is on.
inline constexpr std::uint32_t kPortOfA = 0;
inline constexpr std::uint32_t kPortOfB = 1;
// The cards' accelerator IDs, and their serial numbers.
inline constexpr std::uint16_t kIdOfA = 0x0A;
inline constexpr std::uint16_t kIdOfB = 0x2B;
inline constexpr std::uint32_t kSerialOfA = 0x5E1A;
inline constexpr std::uint32_t kSerialOfB = 0x5E1B;
// An ID no route leads to.
inline constexpr std::uint16_t kNobody = 0x3FF;

// How long a driver waits between looks at a register it is waiting on.
inline const sc_core::sc_time kAMoment{100, sc_core::SC_NS};

// What the drivers know of each other, standing in for the messages a
// real host and its cards would send: the test's scripts all run in this
// process.
struct Fabric {
  // Both cards have their IDs and windows, and the switch its routes.
  bool ready = false;
};

// A card's script: its own steps, run on its driver once its link is up,
// it has its ID and its window is open, and the switch has its routes.
using CardScript = std::function<void(BusDriver&)>;

// Accesses to a peer, as a card's tensor engine makes them.
inline ScaleUpOutcome PeerRead(BusDriver& bus, std::uint16_t peer,
                               std::uint64_t address,
                               std::span<std::uint8_t> data) {
  socpuppet::ScaleUpRoute route(0, peer);
  return socpuppet::OutcomeOf(bus.ReadShaped(
      kPeers + address, data,
      [&](tlm::tlm_generic_payload& access) { access.set_extension(&route); }));
}

inline ScaleUpOutcome PeerWrite(BusDriver& bus, std::uint16_t peer,
                                std::uint64_t address,
                                std::span<const std::uint8_t> data) {
  socpuppet::ScaleUpRoute route(0, peer);
  return socpuppet::OutcomeOf(bus.WriteShaped(
      kPeers + address, data,
      [&](tlm::tlm_generic_payload& access) { access.set_extension(&route); }));
}

// An atomic on the word at `address` of `peer`'s window. Gives how it went,
// and puts the word's old value in `old`.
inline ScaleUpOutcome PeerAtomic(BusDriver& bus, std::uint16_t peer,
                                 std::uint64_t address,
                                 socpuppet::ScaleUpAtomicOperation operation,
                                 std::uint32_t operand, std::uint32_t compare,
                                 std::uint32_t& old) {
  socpuppet::ScaleUpRoute route(0, peer);
  socpuppet::ScaleUpAtomic atomic(operation, operand, compare);
  std::array<std::uint8_t, 4> was{};
  const ScaleUpOutcome outcome = socpuppet::OutcomeOf(bus.ReadShaped(
      kPeers + address, was, [&](tlm::tlm_generic_payload& access) {
        access.set_extension(&route);
        access.set_extension(&atomic);
      }));
  old = socpuppet::LoadLittleEndian<std::uint32_t>(was);
  return outcome;
}

// The firmware's part: brings the card's link up, and returns once
// training is over, up or not.
inline void TrainTheLink(BusDriver& bus, std::uint32_t serial) {
  bus.Write32(kPortBase + SCALE_UP_PORT_SERIAL_NUMBER, serial);
  bus.Write32(kPortBase + SCALE_UP_PORT_CONTROL, SCALE_UP_PORT_CONTROL_TRAIN);
  while ((bus.Read32(kPortBase + SCALE_UP_PORT_STATUS) &
          SCALE_UP_PORT_STATUS_CHANGED) == 0) {
    bus.WaitFor(kAMoment);
  }
}

inline bool LinkIsUp(BusDriver& bus) {
  return (bus.Read32(kPortBase + SCALE_UP_PORT_STATUS) &
          SCALE_UP_PORT_STATUS_UP) != 0;
}

// The rest of a card's bringing up, as the host's request has its
// firmware do it: its ID, and its window.
inline void TakeIdAndOpenTheWindow(BusDriver& bus, std::uint16_t id) {
  bus.Write32(kPortBase + SCALE_UP_PORT_ACCELERATOR_ID,
              id | SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED);
  bus.Write32(kPortBase + SCALE_UP_PORT_WINDOW_BASE, kMemoryBase + kWindowBase);
  bus.Write32(kPortBase + SCALE_UP_PORT_WINDOW_LENGTH, kWindowLength);
  bus.Write32(kPortBase + SCALE_UP_PORT_WINDOW_CONTROL,
              SCALE_UP_PORT_WINDOW_CONTROL_ENABLED);
}

// The manager's: the register of the switch's `port` in the per-port
// array that starts at `array`, a word each.
inline std::uint64_t OfPort(std::uint64_t array, std::uint32_t port) {
  return array + port * sizeof(std::uint32_t);
}

inline bool SwitchPortIsUp(BusDriver& manager, std::uint32_t port) {
  return (manager.Read32(OfPort(SCALE_UP_SWITCH_PORT_STATUS, port)) &
          SCALE_UP_SWITCH_PORT_STATUS_UP) != 0;
}

inline void HoldPortDown(BusDriver& manager, std::uint32_t port) {
  manager.Write32(OfPort(SCALE_UP_SWITCH_PORT_CONTROL, port),
                  SCALE_UP_SWITCH_PORT_CONTROL_DOWN);
}

inline void LetPortUp(BusDriver& manager, std::uint32_t port) {
  manager.Write32(OfPort(SCALE_UP_SWITCH_PORT_CONTROL, port), 0);
}

// Waits for both links, and writes a route to each card.
inline void RouteBothCards(BusDriver& manager) {
  for (const std::uint32_t port : {kPortOfA, kPortOfB}) {
    while (!SwitchPortIsUp(manager, port)) manager.WaitFor(kAMoment);
  }
  for (const auto& [id, port] :
       {std::pair{kIdOfA, kPortOfA}, std::pair{kIdOfB, kPortOfB}}) {
    manager.Write32(SCALE_UP_SWITCH_ROUTE_ID, id);
    manager.Write32(SCALE_UP_SWITCH_ROUTE, port | SCALE_UP_SWITCH_ROUTE_VALID);
  }
}

template <typename Rig>
class ScaleUpLinkContract : public ::testing::Test {
 protected:
  // The default parts: each card brings its link up and takes its ID and
  // window, the manager routes both, and then each runs its own steps.
  void Run(
      CardScript on_a, CardScript on_b,
      CardScript manager = [](BusDriver&) {}) {
    RunRaw(
        [&](BusDriver& bus) { BringUpThenRun(bus, kSerialOfA, kIdOfA, on_a); },
        [&](BusDriver& bus) { BringUpThenRun(bus, kSerialOfB, kIdOfB, on_b); },
        [&](BusDriver& bus) {
          RouteBothCards(bus);
          fabric_.ready = true;
          manager(bus);
        });
  }

  // Each script as it is, with nothing brought up first.
  void RunRaw(CardScript on_a, CardScript on_b, CardScript manager) {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    socpuppet::ProcessBridges bridges;
    Rig::Register(registry, bridges);
    int still_running = 3;
    const auto then_done = [&](CardScript script) {
      return [&still_running, script = std::move(script)](BusDriver& bus) {
        script(bus);
        --still_running;
      };
    };
    AddBusDriver(registry, "driver_on_a", then_done(std::move(on_a)));
    AddBusDriver(registry, "driver_on_b", then_done(std::move(on_b)));
    AddBusDriver(registry, "manager", then_done(std::move(manager)));
    platform_ = std::make_unique<socpuppet::Platform>(std::move(registry));
    platform_->Add("fabric.switch", "scale_up_switch", {{"port_count", 2}});
    platform_->Add("fabric.manager", "manager");
    platform_->Bind("fabric.manager.socket", "fabric.switch.host");
    AddCard("a", "driver_on_a");
    AddCard("b", "driver_on_b");
    Rig::Join(*platform_, "a", kPortOfA);
    Rig::Join(*platform_, "b", kPortOfB);
    platform_->Elaborate();
    socpuppet::RunFree(*platform_, bridges, [&] { return still_running == 0; });
  }

  // What a card's own memory holds, as a debugger on it sees it.
  std::uint32_t WordInMemoryOf(const std::string& card, std::uint64_t at) {
    std::array<std::uint8_t, 4> bytes{};
    platform_->DebugRead(card + ".driver.socket", kMemoryBase + at,
                         std::as_writable_bytes(std::span{bytes}));
    return socpuppet::LoadLittleEndian<std::uint32_t>(bytes);
  }

  Fabric fabric_;
  std::unique_ptr<socpuppet::Platform> platform_;

 private:
  void BringUpThenRun(BusDriver& bus, std::uint32_t serial, std::uint16_t id,
                      const CardScript& steps) {
    TrainTheLink(bus, serial);
    TakeIdAndOpenTheWindow(bus, id);
    while (!fabric_.ready) bus.WaitFor(kAMoment);
    steps(bus);
  }

  void AddCard(const std::string& card, const std::string& driver) {
    platform_->Add(card + ".driver", driver);
    platform_->Add(card + ".bus", "router",
                   {{"inputs", 2},
                    {"outputs", 3},
                    {"out0.base", kMemoryBase},
                    {"out0.size", kMemorySize},
                    {"out1.base", kPortBase},
                    {"out1.size", SCALE_UP_PORT_SIZE},
                    {"out2.base", kPeers},
                    {"out2.size", kPeersSize}});
    platform_->Add(card + ".memory", "memory", {{"size", kMemorySize}});
    platform_->Add(card + ".port", "scale_up_port");
    platform_->Bind(card + ".driver.socket", card + ".bus.target");
    platform_->Bind(card + ".bus.out0", card + ".memory.socket");
    platform_->Bind(card + ".bus.out1", card + ".port.cpu");
    platform_->Bind(card + ".bus.out2", card + ".port.engine");
    platform_->Bind(card + ".port.local", card + ".bus.in1");
  }
};

TYPED_TEST_SUITE_P(ScaleUpLinkContract);

TYPED_TEST_P(ScaleUpLinkContract, EachLinkComesUpAndEachEndKnowsTheOther) {
  std::uint32_t far_end_of_a = 0xFF;
  std::uint32_t far_end_of_b = 0xFF;
  std::array<std::uint32_t, 2> serials{};

  this->Run(
      [&](BusDriver& a) {
        far_end_of_a = a.Read32(kPortBase + SCALE_UP_PORT_FAR_END);
      },
      [&](BusDriver& b) {
        far_end_of_b = b.Read32(kPortBase + SCALE_UP_PORT_FAR_END);
      },
      [&](BusDriver& manager) {
        for (const std::uint32_t port : {kPortOfA, kPortOfB}) {
          serials[port] =
              manager.Read32(OfPort(SCALE_UP_SWITCH_PORT_FAR_END, port));
        }
      });

  EXPECT_EQ(far_end_of_a, kPortOfA);
  EXPECT_EQ(far_end_of_b, kPortOfB);
  EXPECT_EQ(serials, (std::array{kSerialOfA, kSerialOfB}));
}

TYPED_TEST_P(ScaleUpLinkContract, AWriteToAPeerLandsInItsWindowAndReadsBack) {
  const std::array<std::uint8_t, 8> written{1, 2, 3, 4, 5, 6, 7, 8};
  std::array<std::uint8_t, 8> read_back{};

  this->Run(
      [&](BusDriver& a) {
        PeerWrite(a, kIdOfB, 0x10, written);
        PeerRead(a, kIdOfB, 0x10, read_back);
      },
      [](BusDriver&) {});

  EXPECT_EQ(read_back, written);
  EXPECT_EQ(this->WordInMemoryOf("b", kWindowBase + 0x10), 0x0403'0201U);
}

TYPED_TEST_P(ScaleUpLinkContract, AnAccessReachingPastAPeersWindowIsRefused) {
  std::array<std::uint8_t, 4> read_back{};
  ScaleUpOutcome read = ScaleUpOutcome::kDone;

  this->Run(
      [&](BusDriver& a) {
        read = PeerRead(a, kIdOfB, kWindowLength - 2, read_back);
      },
      [](BusDriver&) {});

  EXPECT_EQ(read, ScaleUpOutcome::kOutsideWindow);
}

TYPED_TEST_P(ScaleUpLinkContract, AnAccessForAnIdWithNoRouteIsRefused) {
  std::array<std::uint8_t, 4> read_back{};
  ScaleUpOutcome read = ScaleUpOutcome::kDone;

  this->Run([&](BusDriver& a) { read = PeerRead(a, kNobody, 0, read_back); },
            [](BusDriver&) {});

  EXPECT_EQ(read, ScaleUpOutcome::kNoRoute);
}

TYPED_TEST_P(ScaleUpLinkContract,
             WhenThePeersLinkIsTakenDownBothEndsKnowAndAnAccessIsRefused) {
  bool held_down = false;
  bool switch_port_is_up = true;
  bool b_is_up = true;
  std::array<std::uint8_t, 4> read_back{};
  ScaleUpOutcome read = ScaleUpOutcome::kDone;

  this->Run(
      [&](BusDriver& a) {
        while (!held_down) a.WaitFor(kAMoment);
        read = PeerRead(a, kIdOfB, 0, read_back);
      },
      [&](BusDriver& b) {
        while (!held_down) b.WaitFor(kAMoment);
        // The switch tells the far end as soon as it can, which is no
        // later than a moment.
        b.WaitFor(kAMoment);
        b_is_up = LinkIsUp(b);
      },
      [&](BusDriver& manager) {
        HoldPortDown(manager, kPortOfB);
        switch_port_is_up = SwitchPortIsUp(manager, kPortOfB);
        held_down = true;
      });

  EXPECT_FALSE(switch_port_is_up);
  EXPECT_FALSE(b_is_up);
  EXPECT_EQ(read, ScaleUpOutcome::kLinkDown);
}

TYPED_TEST_P(ScaleUpLinkContract, APortTheSwitchHoldsDownCannotBeTrained) {
  bool held_down = false;
  bool b_is_up = true;

  this->RunRaw([](BusDriver&) {},
               [&](BusDriver& b) {
                 while (!held_down) b.WaitFor(kAMoment);
                 TrainTheLink(b, kSerialOfB);
                 b_is_up = LinkIsUp(b);
               },
               [&](BusDriver& manager) {
                 HoldPortDown(manager, kPortOfB);
                 held_down = true;
               });

  EXPECT_FALSE(b_is_up);
}

TYPED_TEST_P(ScaleUpLinkContract,
             WhenTheSwitchLetsAPortUpAgainItsLinkTrainsAgainByItself) {
  bool let_up = false;
  bool b_is_up = false;
  std::uint32_t far_end_of_b = 0xFF;

  this->Run([](BusDriver&) {},
            [&](BusDriver& b) {
              while (!let_up) b.WaitFor(kAMoment);
              // Training takes a microsecond, ten moments: b's firmware
              // does nothing meanwhile, and the port trains by itself.
              for (int look = 0; look < 20 && !LinkIsUp(b); ++look) {
                b.WaitFor(kAMoment);
              }
              b_is_up = LinkIsUp(b);
              far_end_of_b = b.Read32(kPortBase + SCALE_UP_PORT_FAR_END);
            },
            [&](BusDriver& manager) {
              HoldPortDown(manager, kPortOfB);
              // The far end is told it is down no later than a moment on.
              manager.WaitFor(kAMoment);
              LetPortUp(manager, kPortOfB);
              let_up = true;
            });

  EXPECT_TRUE(b_is_up);
  EXPECT_EQ(far_end_of_b, kPortOfB);
}

TYPED_TEST_P(ScaleUpLinkContract, ACardWithNoIdCanSendNothing) {
  // Everything else is ready: b is up with its window open, and both are
  // routed. Only a has no ID.
  bool routed = false;
  std::array<std::uint8_t, 4> read_back{};
  ScaleUpOutcome read = ScaleUpOutcome::kDone;

  this->RunRaw(
      [&](BusDriver& a) {
        TrainTheLink(a, kSerialOfA);
        while (!routed) a.WaitFor(kAMoment);
        read = PeerRead(a, kIdOfB, 0, read_back);
      },
      [](BusDriver& b) {
        TrainTheLink(b, kSerialOfB);
        TakeIdAndOpenTheWindow(b, kIdOfB);
      },
      [&](BusDriver& manager) {
        RouteBothCards(manager);
        routed = true;
      });

  EXPECT_EQ(read, ScaleUpOutcome::kNoRoute);
}

TYPED_TEST_P(ScaleUpLinkContract, AnAtomicAddAnswersTheOldValueAndAdds) {
  std::uint32_t old = 0;
  bool stored = false;

  this->Run(
      [&](BusDriver& a) {
        while (!stored) a.WaitFor(kAMoment);
        PeerAtomic(a, kIdOfB, 0x20, socpuppet::ScaleUpAtomicOperation::kAdd, 5,
                   0, old);
      },
      [&](BusDriver& b) {
        b.Write32(kMemoryBase + kWindowBase + 0x20, 37);
        stored = true;
      });

  EXPECT_EQ(old, 37U);
  EXPECT_EQ(this->WordInMemoryOf("b", kWindowBase + 0x20), 42U);
}

TYPED_TEST_P(ScaleUpLinkContract, ACompareAndSwapSwapsOnlyWhatItExpected) {
  std::uint32_t old_when_wrong = 0;
  std::uint32_t old_when_right = 0;
  bool stored = false;

  this->Run(
      [&](BusDriver& a) {
        while (!stored) a.WaitFor(kAMoment);
        PeerAtomic(a, kIdOfB, 0x20,
                   socpuppet::ScaleUpAtomicOperation::kCompareAndSwap, 9, 8,
                   old_when_wrong);
        PeerAtomic(a, kIdOfB, 0x20,
                   socpuppet::ScaleUpAtomicOperation::kCompareAndSwap, 9, 7,
                   old_when_right);
      },
      [&](BusDriver& b) {
        b.Write32(kMemoryBase + kWindowBase + 0x20, 7);
        stored = true;
      });

  EXPECT_EQ(old_when_wrong, 7U);
  EXPECT_EQ(old_when_right, 7U);
  EXPECT_EQ(this->WordInMemoryOf("b", kWindowBase + 0x20), 9U);
}

TYPED_TEST_P(ScaleUpLinkContract, TwoCardsAddingToOneWordLoseNoUpdate) {
  // b adds to its own word through the switch, as a does, so that both
  // cards' adds meet at b's port. Each pauses after each add, so the two
  // take turns; each card's old values say they did.
  constexpr std::uint32_t kAdds = 20;
  std::set<std::uint32_t> olds_of_a;
  std::set<std::uint32_t> olds_of_b;
  const auto add_often = [](std::set<std::uint32_t>& olds) {
    return [&olds](BusDriver& card) {
      for (std::uint32_t add = 0; add < kAdds; ++add) {
        std::uint32_t old = 0;
        PeerAtomic(card, kIdOfB, 0x30, socpuppet::ScaleUpAtomicOperation::kAdd,
                   1, 0, old);
        olds.insert(old);
        card.WaitFor(kAMoment);
      }
    };
  };

  this->Run(add_often(olds_of_a), add_often(olds_of_b));

  std::set<std::uint32_t> every_old = olds_of_a;
  every_old.insert(olds_of_b.begin(), olds_of_b.end());
  EXPECT_EQ(every_old.size(), 2 * kAdds);
  EXPECT_GT(*olds_of_a.rbegin() - *olds_of_a.begin(), kAdds)
      << "a's adds all came before or after b's: they never met";
  EXPECT_EQ(this->WordInMemoryOf("b", kWindowBase + 0x30), 2 * kAdds);
}

REGISTER_TYPED_TEST_SUITE_P(
    ScaleUpLinkContract, EachLinkComesUpAndEachEndKnowsTheOther,
    AWriteToAPeerLandsInItsWindowAndReadsBack,
    AnAccessReachingPastAPeersWindowIsRefused,
    AnAccessForAnIdWithNoRouteIsRefused,
    WhenThePeersLinkIsTakenDownBothEndsKnowAndAnAccessIsRefused,
    APortTheSwitchHoldsDownCannotBeTrained,
    WhenTheSwitchLetsAPortUpAgainItsLinkTrainsAgainByItself,
    ACardWithNoIdCanSendNothing, AnAtomicAddAnswersTheOldValueAndAdds,
    ACompareAndSwapSwapsOnlyWhatItExpected,
    TwoCardsAddingToOneWordLoseNoUpdate);

}  // namespace scale_up_contract

#endif  // TESTS_CPP_CONTRACTS_SCALE_UP_LINK_CONTRACT_H_
