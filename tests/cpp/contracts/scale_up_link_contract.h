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
#include <vector>

#include <gtest/gtest.h>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/scale_up_link.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/run_free.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/registry.h"
#include "socpuppet/regs/scale_up_port.h"
#include "socpuppet/regs/scale_up_switch.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/scale_up_card.h"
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
//   a.second_engine ─▶ a.bus, in a test of a card with two engines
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

// The manager's: the register of the switch's `port` in the per-port
// array that starts at `array`, a word each.
inline std::uint64_t OfPort(std::uint64_t array, std::uint32_t port) {
  return array + (port * sizeof(std::uint32_t));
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

inline bool SwitchPortHasChanged(BusDriver& manager, std::uint32_t port) {
  return (manager.Read32(OfPort(SCALE_UP_SWITCH_PORT_STATUS, port)) &
          SCALE_UP_SWITCH_PORT_STATUS_CHANGED) != 0;
}

inline void ClearChanged(BusDriver& manager, std::uint32_t port) {
  manager.Write32(OfPort(SCALE_UP_SWITCH_PORT_STATUS, port),
                  SCALE_UP_SWITCH_PORT_STATUS_CHANGED);
}

// Has the switch interrupt for the links of `ports`, a bit each, alone.
inline void EnableInterrupts(BusDriver& manager, std::uint32_t ports) {
  manager.Write32(SCALE_UP_SWITCH_INTERRUPT_ENABLE, ports);
}
inline constexpr std::uint32_t kBothPorts = (1U << kPortOfA) | (1U << kPortOfB);

// Has the switch interrupt for the links of `ports` that change from now on.
inline void InterruptWhenALinkChanges(BusDriver& manager, std::uint32_t ports) {
  ClearChanged(manager, kPortOfA);
  ClearChanged(manager, kPortOfB);
  EnableInterrupts(manager, ports);
}

// Waits for both links, and writes a route to each card.
inline void RouteBothCards(BusDriver& manager) {
  for (const std::uint32_t port : {kPortOfA, kPortOfB}) {
    while (!SwitchPortIsUp(manager, port)) manager.WaitFor(AMoment());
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
      const CardScript& manager = [](BusDriver&) {}) {
    RunRaw(
        [&](BusDriver& bus) { BringUpThenRun(bus, kSerialOfA, kIdOfA, on_a); },
        [&](BusDriver& bus) { BringUpThenRun(bus, kSerialOfB, kIdOfB, on_b); },
        [&](BusDriver& bus) {
          RouteBothCards(bus);
          fabric_.ready = true;
          manager(bus);
        });
  }

  // Card a has two engines, which share its port: `first` is what one does,
  // on the driver that is the card's CPU too, and `second` the other, on a
  // driver of its own, both at once.
  void RunTwoEnginesOnA(CardScript first, CardScript second) {
    second_engine_ = [this, second = std::move(second)](BusDriver& bus) {
      while (!fabric_.ready) bus.WaitFor(AMoment());
      second(bus);
    };
    Run(std::move(first), [](BusDriver&) {});
  }

  // Each script as it is, with nothing brought up first.
  void RunRaw(CardScript on_a, CardScript on_b, CardScript manager) {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    socpuppet::ProcessBridges bridges;
    Rig::Register(registry, bridges);
    int still_running = second_engine_ ? 4 : 3;
    const auto then_done = [&](CardScript script) {
      return [&still_running, script = std::move(script)](BusDriver& bus) {
        script(bus);
        --still_running;
      };
    };
    AddBusDriver(registry, "driver_on_a", then_done(std::move(on_a)));
    AddBusDriver(registry, "driver_on_b", then_done(std::move(on_b)));
    AddBusDriver(registry, "manager", then_done(std::move(manager)));
    if (second_engine_) {
      AddBusDriver(registry, "second_engine", then_done(second_engine_));
    }
    AddLineWatcher(registry, "line_watcher");
    platform_ = std::make_unique<socpuppet::Platform>(std::move(registry));
    platform_->Add("fabric.switch", "scale_up_switch", {{"port_count", 2}});
    platform_->Add("fabric.manager", "manager");
    platform_->Bind("fabric.manager.socket", "fabric.switch.host");
    platform_->Add("fabric.irq0", "line_watcher");
    platform_->Bind("fabric.switch.irq0", "fabric.irq0.line");
    AddCard("a", "driver_on_a");
    AddCard("b", "driver_on_b");
    if (second_engine_) {
      platform_->Add("a.second_engine", "second_engine");
      platform_->Bind("a.second_engine.socket", "a.bus.in2");
    }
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

  // How many times the switch has interrupted its manager, a moment on: its
  // line rises just after what raises it, and not during it.
  int InterruptsAMomentOn(BusDriver& bus) const {
    bus.WaitFor(AMoment());
    return platform_->template ModuleAt<LineWatcher>("fabric.irq0").Rises();
  }

  Fabric fabric_;
  std::unique_ptr<socpuppet::Platform> platform_;

 private:
  void BringUpThenRun(BusDriver& bus, std::uint32_t serial, std::uint16_t id,
                      const CardScript& steps) {
    TrainTheLink(bus, serial);
    TakeIdAndOpenTheWindow(bus, id);
    while (!fabric_.ready) bus.WaitFor(AMoment());
    steps(bus);
  }

  void AddCard(const std::string& card, const std::string& driver) {
    platform_->Add(card + ".driver", driver);
    platform_->Add(card + ".bus", "router",
                   {
                       {"inputs", second_engine_ && card == "a" ? 3 : 2},
                       {"outputs", 3},
                       {"out0.base", kMemoryBase},
                       {"out0.size", kMemorySize},
                       {"out1.base", kPortBase},
                       {"out1.size", SCALE_UP_PORT_SIZE},
                       {"out2.base", kPeers},
                       {"out2.size", kPeersSize},
                   });
    platform_->Add(card + ".memory", "memory", {{"size", kMemorySize}});
    platform_->Add(card + ".port", "scale_up_port");
    platform_->Bind(card + ".driver.socket", card + ".bus.target");
    platform_->Bind(card + ".bus.out0", card + ".memory.socket");
    platform_->Bind(card + ".bus.out1", card + ".port.cpu");
    platform_->Bind(card + ".bus.out2", card + ".port.engine");
    platform_->Bind(card + ".port.local", card + ".bus.in1");
  }

  // What card a's second engine does, in a test that gives it one.
  CardScript second_engine_;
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
        WaitUntil(a, held_down);
        read = PeerRead(a, kIdOfB, 0, read_back);
      },
      [&](BusDriver& b) {
        WaitUntil(b, held_down);
        // The switch tells the far end as soon as it can, which is no
        // later than a moment.
        b.WaitFor(AMoment());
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
                 WaitUntil(b, held_down);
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
              WaitUntil(b, let_up);
              // Training takes a microsecond, ten moments: b's firmware
              // does nothing meanwhile, and the port trains by itself.
              for (int look = 0; look < 20 && !LinkIsUp(b); ++look) {
                b.WaitFor(AMoment());
              }
              b_is_up = LinkIsUp(b);
              far_end_of_b = b.Read32(kPortBase + SCALE_UP_PORT_FAR_END);
            },
            [&](BusDriver& manager) {
              HoldPortDown(manager, kPortOfB);
              // The far end is told it is down no later than a moment on.
              manager.WaitFor(AMoment());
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
        WaitUntil(a, routed);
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
        WaitUntil(a, stored);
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
        WaitUntil(a, stored);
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
        card.WaitFor(AMoment());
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

// ---- What two engines of one card may rely on, which share its port.

TYPED_TEST_P(ScaleUpLinkContract,
             TwoEnginesOfOneCardAddingToOneWordLoseNoUpdate) {
  constexpr std::uint32_t kAdds = 20;
  std::set<std::uint32_t> olds_of_first;
  std::set<std::uint32_t> olds_of_second;
  const auto add_often = [](std::set<std::uint32_t>& olds) {
    return [&olds](BusDriver& engine) {
      for (std::uint32_t add = 0; add < kAdds; ++add) {
        std::uint32_t old = 0;
        PeerAtomic(engine, kIdOfB, 0x30,
                   socpuppet::ScaleUpAtomicOperation::kAdd, 1, 0, old);
        olds.insert(old);
        engine.WaitFor(AMoment());
      }
    };
  };

  this->RunTwoEnginesOnA(add_often(olds_of_first), add_often(olds_of_second));

  std::set<std::uint32_t> every_old = olds_of_first;
  every_old.insert(olds_of_second.begin(), olds_of_second.end());
  EXPECT_EQ(every_old.size(), 2 * kAdds);
  EXPECT_GT(*olds_of_first.rbegin() - *olds_of_first.begin(), kAdds)
      << "one engine's adds all came before or after the other's: they never "
         "met";
  EXPECT_EQ(this->WordInMemoryOf("b", kWindowBase + 0x30), 2 * kAdds);
}

TYPED_TEST_P(ScaleUpLinkContract,
             TwoEnginesOfOneCardEachHearWhatBecameOfTheirOwnAccesses) {
  constexpr std::size_t kAccesses = 20;
  const std::array<std::uint8_t, 4> sent{0x11, 0x22, 0x33, 0x44};
  std::vector<ScaleUpOutcome> for_b;
  std::vector<ScaleUpOutcome> for_nobody;

  this->RunTwoEnginesOnA(
      [&](BusDriver& engine) {
        for (std::size_t access = 0; access < kAccesses; ++access) {
          for_b.push_back(PeerWrite(engine, kIdOfB, access * 4, sent));
          engine.WaitFor(AMoment());
        }
      },
      [&](BusDriver& engine) {
        for (std::size_t access = 0; access < kAccesses; ++access) {
          for_nobody.push_back(PeerWrite(engine, kNobody, access * 4, sent));
          engine.WaitFor(AMoment());
        }
      });

  EXPECT_EQ(for_b, std::vector(kAccesses, ScaleUpOutcome::kDone));
  EXPECT_EQ(for_nobody, std::vector(kAccesses, ScaleUpOutcome::kNoRoute));
}

// ---- What the switch's manager may rely on of its interrupt.

TYPED_TEST_P(ScaleUpLinkContract,
             ALinkThatGoesDownInterruptsAManagerThatEnabledItsPort) {
  int before = -1;
  int after = -1;

  this->Run([](BusDriver&) {}, [](BusDriver&) {},
            [&](BusDriver& manager) {
              InterruptWhenALinkChanges(manager, kBothPorts);
              before = this->InterruptsAMomentOn(manager);
              HoldPortDown(manager, kPortOfB);
              after = this->InterruptsAMomentOn(manager);
            });

  EXPECT_EQ(before, 0);
  EXPECT_EQ(after, 1);
}

TYPED_TEST_P(ScaleUpLinkContract,
             ALinkThatChangedWhileItsPortWasMaskedInterruptsOnceItIsEnabled) {
  int masked = -1;
  int enabled = -1;

  this->Run([](BusDriver&) {}, [](BusDriver&) {},
            [&](BusDriver& manager) {
              InterruptWhenALinkChanges(manager, 1U << kPortOfA);
              HoldPortDown(manager, kPortOfB);
              masked = this->InterruptsAMomentOn(manager);
              EnableInterrupts(manager, kBothPorts);
              enabled = this->InterruptsAMomentOn(manager);
            });

  EXPECT_EQ(masked, 0);
  EXPECT_EQ(enabled, 1);
}

TYPED_TEST_P(ScaleUpLinkContract,
             TwoLinksThatChangeBeforeTheManagerLooksInterruptOnceAndBothSaySo) {
  int interrupts = -1;
  std::array<bool, 2> changed{};

  this->Run([](BusDriver&) {}, [](BusDriver&) {},
            [&](BusDriver& manager) {
              InterruptWhenALinkChanges(manager, kBothPorts);
              HoldPortDown(manager, kPortOfA);
              manager.WaitFor(AMoment());
              HoldPortDown(manager, kPortOfB);
              interrupts = this->InterruptsAMomentOn(manager);
              for (const std::uint32_t port : {kPortOfA, kPortOfB}) {
                changed[port] = SwitchPortHasChanged(manager, port);
              }
            });

  EXPECT_EQ(interrupts, 1);
  EXPECT_EQ(changed, (std::array{true, true}));
}

// 💡 An interrupt is a message, sent as the line rises. Had the line stayed
// high for the port that is left, no message would say so.
TYPED_TEST_P(ScaleUpLinkContract,
             AManagerThatClearsOneOfTwoChangesIsInterruptedAgainForTheOther) {
  int before = -1;
  int after = -1;

  this->Run([](BusDriver&) {}, [](BusDriver&) {},
            [&](BusDriver& manager) {
              // Both links came up, and nobody has cleared either change.
              EnableInterrupts(manager, kBothPorts);
              before = this->InterruptsAMomentOn(manager);
              ClearChanged(manager, kPortOfA);
              after = this->InterruptsAMomentOn(manager);
            });

  EXPECT_EQ(after, before + 1);
}

TYPED_TEST_P(ScaleUpLinkContract,
             AManagerThatMasksAChangeAndEnablesItAtOnceIsInterruptedAgain) {
  int before = -1;
  int after = -1;

  this->Run([](BusDriver&) {}, [](BusDriver&) {},
            [&](BusDriver& manager) {
              // Both links came up, and nobody has cleared either change.
              EnableInterrupts(manager, kBothPorts);
              before = this->InterruptsAMomentOn(manager);
              EnableInterrupts(manager, 0);
              EnableInterrupts(manager, kBothPorts);
              after = this->InterruptsAMomentOn(manager);
            });

  EXPECT_EQ(after, before + 1);
}

TYPED_TEST_P(ScaleUpLinkContract,
             ACardThatTrainsItsLinkInterruptsTheSwitchsManager) {
  bool enabled = false;
  int before = -1;
  int after = -1;

  this->RunRaw(
      [&](BusDriver& a) {
        WaitUntil(a, enabled);
        TrainTheLink(a, kSerialOfA);
      },
      [](BusDriver&) {},
      [&](BusDriver& manager) {
        EnableInterrupts(manager, kBothPorts);
        before = this->InterruptsAMomentOn(manager);
        enabled = true;
        while (!SwitchPortIsUp(manager, kPortOfA)) manager.WaitFor(AMoment());
        after = this->InterruptsAMomentOn(manager);
      });

  EXPECT_EQ(before, 0);
  EXPECT_EQ(after, 1);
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
    ACompareAndSwapSwapsOnlyWhatItExpected, TwoCardsAddingToOneWordLoseNoUpdate,
    TwoEnginesOfOneCardAddingToOneWordLoseNoUpdate,
    TwoEnginesOfOneCardEachHearWhatBecameOfTheirOwnAccesses,
    ALinkThatGoesDownInterruptsAManagerThatEnabledItsPort,
    ALinkThatChangedWhileItsPortWasMaskedInterruptsOnceItIsEnabled,
    TwoLinksThatChangeBeforeTheManagerLooksInterruptOnceAndBothSaySo,
    AManagerThatClearsOneOfTwoChangesIsInterruptedAgainForTheOther,
    AManagerThatMasksAChangeAndEnablesItAtOnceIsInterruptedAgain,
    ACardThatTrainsItsLinkInterruptsTheSwitchsManager);

}  // namespace scale_up_contract

#endif  // TESTS_CPP_CONTRACTS_SCALE_UP_LINK_CONTRACT_H_
