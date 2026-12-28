// What socpuppet relies on of the DSP core: the dsp_core's contract. Each
// test runs a small program on it, from tests/cpp/dsp/, which the build
// compiles for the core with tools/dsp_toolchain.py's compiler. The core is
// QEMU's and so is only in a build with a QBox that has it; without it, or
// without the compiler, the tests are skipped and say which is missing.

#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <map>
#include <memory>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>

#include "socpuppet/core/elf_image.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/platform/platform.h"
#include "tests/cpp/dsp/scene.h"
#include "tests/cpp/support/line_driver.h"
#include "tests/cpp/support/recording_target.h"
#include "tests/cpp/support/riscv_program.h"
#include "tests/cpp/support/test_components.h"

using ::testing::AllOf;
using ::testing::Contains;
using ::testing::ElementsAre;
using ::testing::HasSubstr;
using ::testing::IsEmpty;
using ::testing::ThrowsMessage;
using ::testing::UnorderedElementsAre;

namespace {

#if !SOCPUPPET_HAS_DSP_CORE

TEST(WhenTheBuildHasNoDspCore, OneIsRefusedAndTheErrorSaysHowToBuildIt) {
  socpuppet::Platform platform{socpuppet::BuiltinComponents()};

  EXPECT_THAT(
      [&] {
        platform.Add("dsp", "dsp_core",
                     {{"reset_vector", 0}, {"interrupt_controller", 0}});
      },
      ThrowsMessage<std::invalid_argument>(
          AllOf(HasSubstr("tools/build_qbox.py --dsp"),
                HasSubstr("cmake --preset qbox"))));
}

#endif

#if SOCPUPPET_HAS_QBOX

// The core at "dsp", with a RAM and a probe behind a router.
class DspCoreContract : public ::testing::Test {
 protected:
  void SetUp() override {
#if !SOCPUPPET_HAS_DSP_CORE
    GTEST_SKIP() << "This build's QBox has no DSP core: "
                    "`tools/build_qbox.py --dsp` builds one with it.";
#elif !defined(SOCPUPPET_DSP_PROGRAMS)
    GTEST_SKIP() << "This build has no compiler for the DSP core, whose "
                    "programs these tests run: tools/dsp_toolchain.py "
                    "fetches it. Then configure again.";
#endif
  }

  void Build() {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    AddRecordingTarget(registry, "probe", probed_, sc_core::SC_ZERO_TIME);
    AddRecordingTarget(registry, "others_probe", others_probed_,
                       sc_core::SC_ZERO_TIME);
    for (const auto& [input, body] : lines_) {
      AddLineDriver(registry, "drives_" + input, body);
    }
    platform_ = std::make_unique<socpuppet::Platform>(std::move(registry));
    platform_->SetQuantum(quantum_);
    platform_->Add("dsp", "dsp_core",
                   {
                       {"reset_vector", kSceneRam},
                       {"interrupt_controller", kSceneInterruptController},
                   });
    platform_->Add("bus", "router",
                   {
                       {"inputs", bus_masters_},
                       {"outputs", 2},
                       {"out0.base", kSceneRam},
                       {"out0.size", kSceneRamSize},
                       {"out1.base", kSceneProbe},
                       {"out1.size", 0x100},
                   });
    platform_->Add("ram", "memory", {{"size", kSceneRamSize}});
    platform_->Add("probe", "probe");
    platform_->Bind("dsp.socket", "bus.target");
    platform_->Bind("bus.out0", "ram.socket");
    platform_->Bind("bus.out1", "probe.socket");
    for (const auto& [input, body] : lines_) {
      platform_->Add("drives_" + input, "drives_" + input);
      platform_->Bind("drives_" + input + ".line", "dsp." + input);
    }
    AddNeighbours();
    platform_->Elaborate();
  }

  // What else a test wants on the platform.
  virtual void AddNeighbours() {}

  // Puts the program built from tests/cpp/dsp/<name>.c in the RAM of the
  // core whose socket is `via`.
  void Load(const std::string& name, const std::string& via = "dsp.socket") {
#ifdef SOCPUPPET_DSP_PROGRAMS
    const socpuppet::ElfImage image = socpuppet::ReadElfImage(
        std::string(SOCPUPPET_DSP_PROGRAMS) + "/dsp_" + name + ".elf");
    for (const auto& segment : image.segments) {
      ASSERT_TRUE(platform_->DebugWrite(
          via, segment.address, std::as_bytes(std::span(segment.bytes))));
    }
#else
    FAIL() << "There is no " << name << " for " << via;
#endif
  }

  // The letterbox's word number `index`, and what the test leaves there.
  std::uint32_t Letter(std::size_t index) {
    std::uint32_t word = 0;
    EXPECT_TRUE(
        platform_->DebugRead("dsp.socket", kSceneLetterbox + (4 * index),
                             std::as_writable_bytes(std::span(&word, 1))));
    return word;
  }
  // `count` of them, from number `first`.
  std::vector<std::uint32_t> Letters(std::size_t first, std::size_t count) {
    std::vector<std::uint32_t> words;
    for (std::size_t index = first; index < first + count; ++index) {
      words.push_back(Letter(index));
    }
    return words;
  }
  void LeaveLetter(std::size_t index, std::uint32_t word) {
    EXPECT_TRUE(platform_->DebugWrite("dsp.socket",
                                      kSceneLetterbox + (4 * index),
                                      std::as_bytes(std::span(&word, 1))));
  }

  // The words written to the probe so far, in order.
  std::vector<std::uint32_t> Probed() const { return WordsOf(probed_); }
  static std::vector<std::uint32_t> WordsOf(
      const std::vector<RecordedAccess>& accesses) {
    std::vector<std::uint32_t> words;
    for (const RecordedAccess& access : accesses) {
      std::uint32_t word = 0;
      EXPECT_EQ(access.written.size(), sizeof(word));
      std::memcpy(&word, access.written.data(), sizeof(word));
      words.push_back(word);
    }
    return words;
  }

  void RunFor(double microseconds) {
    platform_->Run(sc_core::sc_time(microseconds, sc_core::SC_US));
  }

  // What drives the core's inputs, by their names. An input that is not
  // here is left unconnected.
  std::map<std::string, Drive> lines_;
  sc_core::sc_time quantum_{100, sc_core::SC_US};
  std::uint64_t bus_masters_ = 1;
  std::vector<RecordedAccess> probed_;
  std::vector<RecordedAccess> others_probed_;
  std::unique_ptr<socpuppet::Platform> platform_;
};

class WhenADspCoreIsGivenAProgram : public DspCoreContract {};

TEST_F(WhenADspCoreIsGivenAProgram, ItRunsFromItsResetVectorAndReachesTheBus) {
  Build();
  Load("answer_a_letter");
  LeaveLetter(0, 41);

  RunFor(100);

  EXPECT_EQ(Letter(1), 42);
  EXPECT_THAT(Probed(), ElementsAre(42));
}

class WhenADspCoreAddsVectors : public DspCoreContract {
 protected:
  // What tests/cpp/dsp/add_vectors.c reads and writes, in words.
  static constexpr std::size_t kLanes = 32;
  static constexpr std::size_t kIntegers = 0;
  static constexpr std::size_t kFloats = 3 * kLanes;
};

TEST_F(WhenADspCoreAddsVectors, EachLaneOfIntegersIsTheSumOfItsOwnTwo) {
  Build();
  Load("add_vectors");
  std::vector<std::uint32_t> sums;
  for (std::uint32_t lane = 0; lane < kLanes; ++lane) {
    const std::uint32_t left = 0xFFFF'FFF0U + lane;
    const std::uint32_t right = lane * lane;
    LeaveLetter(kIntegers + lane, left);
    LeaveLetter(kIntegers + kLanes + lane, right);
    sums.push_back(left + right);
  }

  RunFor(100);

  EXPECT_EQ(Letters(kIntegers + (2 * kLanes), kLanes), sums);
}

// 0.1 + 0.2 and its like: a sum that is not exact shows how it is rounded.
TEST_F(WhenADspCoreAddsVectors, EachLaneOfFloatsIsTheSumThisMachineGets) {
  Build();
  Load("add_vectors");
  std::vector<std::uint32_t> sums;
  for (std::size_t lane = 0; lane < kLanes; ++lane) {
    const float left = 0.1F * static_cast<float>(lane + 1);
    const float right = -0.7F / static_cast<float>(lane + 3);
    LeaveLetter(kFloats + lane, std::bit_cast<std::uint32_t>(left));
    LeaveLetter(kFloats + kLanes + lane, std::bit_cast<std::uint32_t>(right));
    sums.push_back(std::bit_cast<std::uint32_t>(left + right));
  }

  RunFor(100);

  EXPECT_EQ(Letters(kFloats + (2 * kLanes), kLanes), sums);
}

sc_core::sc_time Microseconds(double count) { return {count, sc_core::SC_US}; }

class WhenADspCoreSleepsUntilAnInterrupt : public DspCoreContract {};

TEST_F(WhenADspCoreSleepsUntilAnInterrupt, EachRiseOfTheLineWakesItOnce) {
  lines_["irq0"] = [](LineDriver& line) {
    for (int rise = 0; rise < 3; ++rise) {
      line.WaitFor(Microseconds(200));
      line.Set(true);
      line.WaitFor(Microseconds(200));
      line.Set(false);
    }
  };
  Build();
  Load("count_interrupts");

  RunFor(2000);

  EXPECT_THAT(Probed(), ElementsAre(1, 2, 3));
}

TEST_F(WhenADspCoreSleepsUntilAnInterrupt, ItSleepsUntilTheLineRises) {
  lines_["irq0"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(500));
    line.Set(true);
  };
  Build();
  Load("count_interrupts");

  RunFor(2000);

  ASSERT_THAT(Probed(), ElementsAre(1));
  EXPECT_GE(probed_[0].Time(), Microseconds(500));
  EXPECT_LE(probed_[0].Time(), Microseconds(501));
}

TEST_F(WhenADspCoreSleepsUntilAnInterrupt,
       ARiseOfAnInputItHasNotArmedIsKeptUntilItDoes) {
  lines_["irq1"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(200));
    line.Set(true);
  };
  lines_["irq5"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(500));
    line.Set(true);
  };
  Build();
  Load("wait_for_two_inputs");

  RunFor(2000);

  EXPECT_THAT(Probed(), ElementsAre(5, 1));
}

// The start-up code looks whether the interrupt has come and then sleeps.
// One that comes between the two has gone by the time the core sleeps, and
// must wake it all the same. So a second rise comes after the first's
// answer at each distance in turn, with the core in step with the clock.
TEST_F(WhenADspCoreSleepsUntilAnInterrupt,
       ARiseJustBeforeItFallsAsleepIsNotLost) {
  constexpr int kDistances = 100;
  const sc_core::sc_time nanosecond(1, sc_core::SC_NS);
  quantum_ = nanosecond;
  lines_["irq0"] = [&](LineDriver& line) {
    const auto pulse = [&] {
      line.Set(true);
      line.WaitFor(nanosecond);
      line.Set(false);
    };
    for (int distance = 0; distance < kDistances; ++distance) {
      line.WaitFor(Microseconds(2));
      const std::size_t answers = probed_.size();
      pulse();
      while (probed_.size() == answers) line.WaitFor(nanosecond);
      line.WaitFor(distance * nanosecond);
      pulse();
    }
  };
  Build();
  Load("count_interrupts");

  RunFor(1000);

  EXPECT_EQ(probed_.size(), 2 * kDistances);
}

class WhenADspCoreIsInterruptedAtWork : public DspCoreContract {};

// The program sets to work with something in each register the start-up
// code's handler uses. An interrupt comes at each distance in turn after
// that, so that one comes between any two of its instructions.
TEST_F(WhenADspCoreIsInterruptedAtWork, ItsRegistersAreAsItLeftThem) {
  constexpr std::uint32_t kDistances = 100;
  const sc_core::sc_time nanosecond(1, sc_core::SC_NS);
  quantum_ = nanosecond;
  lines_["irq0"] = [&](LineDriver& line) {
    for (std::uint32_t distance = 0; distance < kDistances; ++distance) {
      // Two writes to an interrupt: it sets to work, and then the count.
      while (probed_.size() <= std::size_t{2} * distance) {
        line.WaitFor(nanosecond);
      }
      line.WaitFor(distance * nanosecond);
      line.Set(true);
      line.WaitFor(nanosecond);
      line.Set(false);
    }
  };
  Build();
  Load("watch_its_registers");
  std::vector<std::uint32_t> expected;
  for (std::uint32_t count = 1; count <= kDistances; ++count) {
    expected.insert(expected.end(), {kSceneWorking, count});
  }
  expected.push_back(kSceneWorking);

  RunFor(1000);

  EXPECT_EQ(Probed(), expected);
}

class WhenADspCoreIsReset : public DspCoreContract {};

TEST_F(WhenADspCoreIsReset, HeldThereItRunsNothing) {
  lines_["reset"] = [](LineDriver& line) { line.Set(true); };
  Build();
  Load("count_starts");

  RunFor(1000);

  EXPECT_THAT(Probed(), IsEmpty());
}

TEST_F(WhenADspCoreIsReset, ItStartsWhenItIsLetGo) {
  lines_["reset"] = [](LineDriver& line) {
    line.Set(true);
    line.WaitFor(Microseconds(500));
    line.Set(false);
  };
  Build();
  Load("count_starts");

  RunFor(1000);

  ASSERT_THAT(Probed(), ElementsAre(1));
  EXPECT_GE(probed_[0].Time(), Microseconds(500));
}

TEST_F(WhenADspCoreIsReset, OnceItHasRunItStartsFromItsResetVectorAgain) {
  lines_["reset"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(300));
    line.Set(true);
    line.WaitFor(Microseconds(100));
    line.Set(false);
  };
  Build();
  Load("count_starts");

  RunFor(1000);

  EXPECT_THAT(Probed(), ElementsAre(1, 2));
}

// The program counts its starts in a variable of its own, which the first
// start left at 1. C says it is zero as a program starts.
TEST_F(WhenADspCoreIsReset, ItsProgramsVariablesAreZeroAgain) {
  lines_["reset"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(300));
    line.Set(true);
    line.WaitFor(Microseconds(100));
    line.Set(false);
  };
  Build();
  Load("count_in_its_own_memory");

  RunFor(1000);

  EXPECT_THAT(Probed(), ElementsAre(1, 1));
}

// The program arms the input the first time it starts, and not the second.
TEST_F(WhenADspCoreIsReset, AnInterruptArmedBeforeDoesNotComeAfter) {
  lines_["reset"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(300));
    line.Set(true);
    line.WaitFor(Microseconds(100));
    line.Set(false);
  };
  lines_["irq0"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(700));
    line.Set(true);
  };
  Build();
  Load("count_starts");

  RunFor(2000);

  EXPECT_THAT(Probed(), ElementsAre(1, 2));
}

// Resets the core at each distance in turn after an interrupt: before its
// handler, in it and after it. The program counts from 1 each time it
// starts, so there is a 1 for the first start and for each reset.
TEST_F(WhenADspCoreIsReset, InTheMiddleOfAHandlerItTakesInterruptsAfterIt) {
  constexpr int kDistances = 100;
  const sc_core::sc_time nanosecond(1, sc_core::SC_NS);
  quantum_ = nanosecond;
  sc_core::sc_event interrupted;
  sc_core::sc_event reset_done;
  lines_["irq0"] = [&](LineDriver& line) {
    const auto pulse = [&] {
      line.WaitFor(Microseconds(2));
      line.Set(true);
      sc_core::wait(line.line.value_changed_event());
      interrupted.notify();
      line.WaitFor(nanosecond);
      line.Set(false);
    };
    pulse();
    for (int distance = 0; distance < kDistances; ++distance) {
      pulse();
      sc_core::wait(reset_done);
      pulse();
    }
  };
  lines_["reset"] = [&](LineDriver& line) {
    sc_core::wait(interrupted);
    for (int distance = 0; distance < kDistances; ++distance) {
      sc_core::wait(interrupted);
      line.WaitFor(distance * nanosecond);
      line.Set(true);
      line.WaitFor(Microseconds(1));
      line.Set(false);
      reset_done.notify();
      sc_core::wait(interrupted);
    }
  };
  Build();
  Load("count_interrupts");

  RunFor(2000);

  EXPECT_THAT(Probed(), Contains(1).Times(1 + kDistances));
}

// ⚠️ The bus answers with an error, and QEMU's model of the core drops it.
// Pinned here, so that the day it does not is noticed.
class WhenADspCoreReachesForAnAddressWhereNothingAnswers
    : public DspCoreContract {
 protected:
  // What tests/cpp/dsp/reach_nowhere.c told the probe.
  std::vector<std::uint32_t> AfterReaching(std::uint32_t how, bool mmu_on) {
    Build();
    Load("reach_nowhere");
    LeaveLetter(0, how);
    LeaveLetter(1, mmu_on ? 1 : 0);
    LeaveLetter(2, again_once_told_ ? 1 : 0);
    RunFor(1000);
    return Probed();
  }

  // Whether the program reaches there again as it is told of its fault.
  bool again_once_told_ = false;
};

TEST_F(WhenADspCoreReachesForAnAddressWhereNothingAnswers,
       AStoreIsDroppedAndTheProgramCarriesOn) {
  EXPECT_THAT(AfterReaching(kSceneStore, false), ElementsAre(kSceneCarriedOn));
}

// With the MMU on, a page nobody mapped is a fault of the core's own,
// before the access leaves it. The causes are the architecture's.
TEST_F(WhenADspCoreReachesForAnAddressWhereNothingAnswers,
       WithTheMmuOnAStoreFaultsAndSaysWhere) {
  EXPECT_THAT(AfterReaching(kSceneStore, true),
              ElementsAre(0x71, kSceneNowhere));
}

TEST_F(WhenADspCoreReachesForAnAddressWhereNothingAnswers,
       WithTheMmuOnALoadFaultsAndSaysWhere) {
  EXPECT_THAT(AfterReaching(kSceneLoad, true),
              ElementsAre(0x70, kSceneNowhere));
}

// A fault while the program is told of one would be told for ever. The
// start-up code tells it of the first alone, and the core goes quiet.
TEST_F(WhenADspCoreReachesForAnAddressWhereNothingAnswers,
       AFaultWhileItIsToldOfOneIsToldToNobody) {
  again_once_told_ = true;

  EXPECT_THAT(AfterReaching(kSceneStore, true),
              ElementsAre(0x71, kSceneNowhere));
}

// QEMU has a cause of its own for an instruction that starts a page.
TEST_F(WhenADspCoreReachesForAnAddressWhereNothingAnswers,
       WithTheMmuOnACallFaultsAndSaysWhere) {
  constexpr std::uint32_t kMissingPage = 0x61;
  EXPECT_THAT(AfterReaching(kSceneCall, true),
              ElementsAre(kMissingPage, kSceneNowhere));
}

class WhenADspCoreSpins : public DspCoreContract {
 protected:
  // When each write of tests/cpp/dsp/spin_after_interrupts.c reached the
  // probe, two for each of three interrupts, in picoseconds.
  std::vector<std::uint64_t> Times() {
    lines_["irq0"] = [](LineDriver& line) {
      for (int rise = 0; rise < 3; ++rise) {
        line.WaitFor(Microseconds(170));
        line.Set(true);
        line.WaitFor(Microseconds(170));
        line.Set(false);
      }
    };
    Build();
    Load("spin_after_interrupts");
    RunFor(2000);
    std::vector<std::uint64_t> times;
    times.reserve(probed_.size());
    for (const RecordedAccess& access : probed_) {
      times.push_back(access.Time().value());
    }
    return times;
  }
};

TEST_F(WhenADspCoreSpins, EachPacketOfInstructionsTakesANanosecond) {
  const std::vector<std::uint64_t> times = Times();

  ASSERT_EQ(times.size(), 6);
  const std::uint64_t thousand_packets = 1'000'000;
  const std::uint64_t first = times[1] - times[0];
  const std::uint64_t second = times[3] - times[2];
  const std::uint64_t third = times[5] - times[4];
  EXPECT_EQ(second - first, thousand_packets);
  EXPECT_EQ(third - second, thousand_packets);
}

// A process has one simulation in it, so each run is in a process of its
// own. The test's own has started none, so a fork of it starts afresh.
TEST_F(WhenADspCoreSpins, TwoRunsAgreeToThePicosecond) {
  const auto times_of_a_run = [&] {
    std::array<int, 2> ends{};
    EXPECT_EQ(::pipe(ends.data()), 0);
    const pid_t run = ::fork();
    if (run == 0) {
      const std::vector<std::uint64_t> times = Times();
      const auto bytes = std::as_bytes(std::span(times));
      const bool sent = ::write(ends[1], bytes.data(), bytes.size()) ==
                        static_cast<ssize_t>(bytes.size());
      ::_exit(sent ? 0 : 1);
    }
    ::close(ends[1]);
    std::vector<std::uint64_t> times(100);
    const ssize_t got =
        ::read(ends[0], times.data(), times.size() * sizeof(times[0]));
    ::close(ends[0]);
    int status = 0;
    ::waitpid(run, &status, 0);
    EXPECT_EQ(status, 0);
    times.resize(static_cast<std::size_t>(std::max<ssize_t>(got, 0)) /
                 sizeof(times[0]));
    return times;
  };

  const std::vector<std::uint64_t> once = times_of_a_run();

  EXPECT_EQ(once.size(), 6);
  EXPECT_EQ(times_of_a_run(), once);
}

// A second CPU on the bus, a RISC-V one, whose program is in the same RAM.
class WhenADspCoreSharesItsPlatformWith
    : public DspCoreContract,
      public ::testing::WithParamInterface<const char*> {
 protected:
  // Past the letterbox's words.
  static constexpr std::uint64_t kProgram = kSceneLetterbox + 0x4000;

  WhenADspCoreSharesItsPlatformWith() { bus_masters_ = 2; }
  void AddNeighbours() override {
    platform_->Add("cpu", GetParam(),
                   {{"xlen", 64}, {"reset_vector", kProgram}});
    platform_->Bind("cpu.socket", "bus.in1");
  }
};

TEST_P(WhenADspCoreSharesItsPlatformWith, EachRunsItsOwnProgram) {
  Build();
  Load("answer_a_letter");
  LeaveLetter(0, 41);
  const riscv::Program program = riscv::StoreWordThenSleep(kSceneProbe);
  ASSERT_TRUE(platform_->DebugWrite("cpu.socket", kProgram,
                                    std::as_bytes(std::span(program))));

  RunFor(1000);

  EXPECT_THAT(Probed(), UnorderedElementsAre(0, 42));
}

// Another DSP core, as a card with several engines has, with a bus, a RAM
// and a probe of its own. Each core is a QEMU of its own.
class WhenThereIsAnotherDspCore : public DspCoreContract {
 protected:
  void AddNeighbours() override {
    platform_->Add("other", "dsp_core",
                   {
                       {"reset_vector", kSceneRam},
                       {"interrupt_controller", kSceneInterruptController},
                   });
    platform_->Add("others_bus", "router",
                   {
                       {"inputs", 1},
                       {"outputs", 2},
                       {"out0.base", kSceneRam},
                       {"out0.size", kSceneRamSize},
                       {"out1.base", kSceneProbe},
                       {"out1.size", 0x100},
                   });
    platform_->Add("others_ram", "memory", {{"size", kSceneRamSize}});
    platform_->Add("others_probe", "others_probe");
    platform_->Bind("other.socket", "others_bus.target");
    platform_->Bind("others_bus.out0", "others_ram.socket");
    platform_->Bind("others_bus.out1", "others_probe.socket");
  }
};

TEST_F(WhenThereIsAnotherDspCore, EachRunsItsOwnProgram) {
  lines_["irq0"] = [](LineDriver& line) {
    for (int rise = 0; rise < 2; ++rise) {
      line.WaitFor(Microseconds(200));
      line.Set(true);
      line.WaitFor(Microseconds(200));
      line.Set(false);
    }
  };
  Build();
  Load("count_interrupts");
  Load("count_starts", "other.socket");

  RunFor(1000);

  EXPECT_THAT(Probed(), ElementsAre(1, 2));
  EXPECT_THAT(WordsOf(others_probed_), ElementsAre(1));
}

TEST_F(WhenThereIsAnotherDspCore, AResetOfOneLeavesTheOtherAtWork) {
  lines_["reset"] = [](LineDriver& line) {
    line.WaitFor(Microseconds(300));
    line.Set(true);
    line.WaitFor(Microseconds(100));
    line.Set(false);
  };
  Build();
  Load("count_starts");
  Load("count_starts", "other.socket");

  RunFor(1000);

  EXPECT_THAT(Probed(), ElementsAre(1, 2));
  EXPECT_THAT(WordsOf(others_probed_), ElementsAre(1));
}

INSTANTIATE_TEST_SUITE_P(EachRiscvCpu, WhenADspCoreSharesItsPlatformWith,
                         ::testing::Values("dbt_rise_cpu", "qbox_cpu"),
                         [](const auto& cpu) {
                           return std::string(cpu.param);
                         });

#endif

}  // namespace
