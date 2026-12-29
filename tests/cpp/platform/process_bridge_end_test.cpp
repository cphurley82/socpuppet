#include "socpuppet/models/process_bridge_end.h"

#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gmock/gmock.h>
#include <gtest/gtest.h>
#include <systemc>
#include <tlm>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/core/process_bridge_frame.h"
#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/core/socket_pipe.h"
#include "socpuppet/core/spin_before_sleeping.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_extensions.h"
#include "socpuppet/models/run_free.h"
#include "socpuppet/platform/errors.h"
#include "socpuppet/platform/failure.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "socpuppet/platform/transport.h"
#include "tests/cpp/support/bus_driver.h"
#include "tests/cpp/support/error_ending_the_run.h"
#include "tests/cpp/support/recording_target.h"
#include "tests/cpp/support/test_components.h"

// What one process bridge end does with what its far end sends, whatever
// that is: the far end is another process, and this end trusts it no
// further than it must.

namespace {

using socpuppet::ProcessBridgeMessage;
using socpuppet::SpinBeforeSleeping;
using ::testing::Contains;
using ::testing::Each;
using ::testing::ElementsAre;
using ::testing::Gt;
using Kind = ProcessBridgeMessage::Kind;
using Command = ProcessBridgeMessage::Command;

// 🎭 A far end that is a function of what it is sent: each request this end
// sends is answered with what `answer` gives, a goodbye with a goodbye, and
// `ask` is sent to this end as the far end's requests, once. Given
// `goes_away_when_asked`, it goes away instead of answering a request, and
// hears nothing more; given `answers_a_take_late`, each answer comes a take
// after the request, so that a call is still waiting when what was asked
// comes; given `answers_only_a_call_that_sleeps`, each answer comes once
// the call has gone to sleep for it, as one does from a process that is
// waiting for the caller's core.
class StandInFarEnd final : public socpuppet::ProcessBridgePipe {
 public:
  StandInFarEnd() {
    std::array<int, 2> sockets{};
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets.data()) != 0) {
      throw std::runtime_error("no pair of sockets");
    }
    // A socket whose far end has closed is readable from then on.
    ::close(sockets[1]);
    always_readable_ = sockets[0];
  }
  ~StandInFarEnd() override { ::close(always_readable_); }
  StandInFarEnd(const StandInFarEnd&) = delete;
  StandInFarEnd& operator=(const StandInFarEnd&) = delete;

  // A request succeeds, with a read's bytes, unless a test says otherwise.
  std::function<ProcessBridgeMessage(const ProcessBridgeMessage&)> answer =
      [](const ProcessBridgeMessage& request) {
        return ProcessBridgeMessage{
            .kind = Kind::kReply,
            // A debug access's, all the bytes asked.
            .length = request.debug ? request.length : 0,
            .status = static_cast<std::int8_t>(tlm::TLM_OK_RESPONSE),
            .id = request.id,
            .data = std::vector<std::uint8_t>(
                request.command == Command::kRead ? request.length : 0),
        };
      };
  std::vector<ProcessBridgeMessage> ask;
  // The replies this end has sent to the far end's requests.
  std::vector<ProcessBridgeMessage> replies;
  // The requests this end has sent.
  std::vector<ProcessBridgeMessage> requests;
  bool goes_away_when_asked = false;
  bool answers_a_take_late = false;
  bool answers_only_a_call_that_sleeps = false;
  // For each request whose call slept for its answer, how many times this
  // end had been looked at since the request when it did.
  mutable std::vector<int> looks_before_sleeping;

  void Send(const ProcessBridgeMessage& message) override {
    if (gone_) return;
    switch (message.kind) {
      case Kind::kRequest:
        requests.push_back(message);
        looks_since_the_request_ = 0;
        if (goes_away_when_asked) {
          gone_ = true;
        } else if (answers_only_a_call_that_sleeps) {
          for_a_sleeper_.push_back(answer(message));
        } else {
          (answers_a_take_late ? late_ : coming_).push_back(answer(message));
        }
        break;
      case Kind::kReply:
        replies.push_back(message);
        break;
      case Kind::kGoodbye:
        coming_.push_back({.kind = Kind::kGoodbye, .data = {}});
        break;
      case Kind::kWire:
      case Kind::kMark:
        // The stand-in has no wires to hear, nor steps: it runs free.
        break;
    }
  }

  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    ++looks_since_the_request_;
    for (ProcessBridgeMessage& request : std::exchange(ask, {})) {
      coming_.push_back(std::move(request));
    }
    std::vector<ProcessBridgeMessage> taken = std::exchange(coming_, {});
    coming_ = std::exchange(late_, {});
    return taken;
  }

  // 💡 A process that sleeps for what comes asks each pipe for the
  // descriptor to wait on, which is how this one hears that the call has
  // gone to sleep: the answer it kept for a sleeper has then come.
  std::optional<int> Descriptor() const override {
    if (!answers_only_a_call_that_sleeps) return std::nullopt;
    if (!for_a_sleeper_.empty()) {
      looks_before_sleeping.push_back(looks_since_the_request_);
      for (ProcessBridgeMessage& reply : std::exchange(for_a_sleeper_, {})) {
        coming_.push_back(std::move(reply));
      }
    }
    return always_readable_;
  }

  bool FarEndHasGone() const override { return gone_; }

 private:
  // What comes is told by a const call, when a sleeper asks what to wait on.
  mutable std::vector<ProcessBridgeMessage> coming_;
  // Answers for the take after next.
  std::vector<ProcessBridgeMessage> late_;
  // Answers kept until the call has gone to sleep for them.
  mutable std::vector<ProcessBridgeMessage> for_a_sleeper_;
  int looks_since_the_request_ = 0;
  int always_readable_ = -1;
  bool gone_ = false;
};

// A bus driver whose script crosses to the stand-in far end through a
// process bridge end, which has `wires` wires (none, unless a test says
// otherwise) connected to nothing, and whose far end's requests are made on
// a recording target. Runs free until the script is done and the
// far end's requests have been answered.
//
//   driver ─▶ end ══ the stand-in far end
//   end.initiator ─▶ made
class AnEndAndAStandInFarEnd {
 public:
  StandInFarEnd far_end;
  std::vector<RecordedAccess> made;
  // What the link the end stands in for carries: nothing, unless a test
  // says otherwise.
  socpuppet::ProcessBridgeExtensions extensions;
  std::size_t wires = 0;
  // How often the process has been preempted so far, for a test of when
  // its calls spin: the system's own count, unless a test gives one.
  std::function<std::int64_t()> preemptions;

  // Runs the end free until `script` is done and the far end's requests
  // answered, `before_running` having had the platform once it is built.
  void Run(
      const std::function<void(BusDriver&)>& script,
      const std::function<void(socpuppet::Platform&)>& before_running =
          [](socpuppet::Platform&) {}) {
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    bool done = false;
    AddBusDriver(registry, "bus_driver", [&](BusDriver& bus) {
      script(bus);
      done = true;
    });
    AddRecordingTarget(registry, "recording_target", made);
    socpuppet::ProcessBridges bridges{
        preemptions ? SpinBeforeSleeping(preemptions) : SpinBeforeSleeping()};
    registry.Add("process_bridge_end_on_a_test_pipe",
                 [&](const char* name, socpuppet::Parameters&) {
                   auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
                       name, far_end, bridges, extensions, wires);
                   std::vector<socpuppet::Port> ports{
                       socpuppet::TargetPort("target", module->target),
                       socpuppet::InitiatorPort("initiator", module->initiator),
                   };
                   for (std::size_t wire = 0; wire < wires; ++wire) {
                     const std::string number = std::to_string(wire);
                     ports.push_back(socpuppet::WireSinkPort(
                         "wire_in" + number, module->wire_in[wire]));
                     ports.push_back(socpuppet::WireSourcePort(
                         "wire_out" + number, module->wire_out[wire],
                         /*required=*/false));
                   }
                   return socpuppet::Instance{
                       .module = std::move(module),
                       .ports = std::move(ports),
                   };
                 });
    socpuppet::Platform platform{std::move(registry)};
    platform.Add("driver", "bus_driver");
    platform.Add("end", "process_bridge_end_on_a_test_pipe");
    platform.Add("made", "recording_target");
    platform.Bind("driver.socket", "end.target");
    platform.Bind("end.initiator", "made.socket");
    platform.Elaborate();
    before_running(platform);
    socpuppet::RunFree(platform, bridges, [&] {
      return done && far_end.replies.size() == asked_;
    });
  }

  // Has the far end send `request`, as its first.
  void FarEndAsks(ProcessBridgeMessage request) {
    far_end.ask.push_back(std::move(request));
    ++asked_;
  }

 private:
  std::size_t asked_ = 0;
};

// What a reply to `request` carries: `status`, and `bytes` of data.
ProcessBridgeMessage ReplyWithBytes(
    const ProcessBridgeMessage& request, std::size_t bytes,
    tlm::tlm_response_status status = tlm::TLM_OK_RESPONSE) {
  return {
      .kind = Kind::kReply,
      .status = static_cast<std::int8_t>(status),
      .id = request.id,
      .data = std::vector<std::uint8_t>(bytes, 0x5A),
  };
}

// A far end's request to read `length` bytes.
ProcessBridgeMessage FarEndRead(std::uint32_t length) {
  return {
      .kind = Kind::kRequest,
      .command = Command::kRead,
      .address = 0x40,
      .length = length,
      .id = 1,
      .data = {},
  };
}

// A far end's request to write `data`, saying it is `length` bytes.
ProcessBridgeMessage FarEndWrite(std::uint32_t length,
                                 std::vector<std::uint8_t> data) {
  return {
      .kind = Kind::kRequest,
      .command = Command::kWrite,
      .address = 0x40,
      .length = length,
      .id = 1,
      .data = std::move(data),
  };
}

constexpr std::uint8_t kUntouched = 0xAA;

// 🎭 The count of a process on a machine whose cores are wanted: it has
// been preempted again whenever it is asked.
std::function<std::int64_t()> PreemptedAgainEachTimeItIsAsked() {
  return [preemptions = std::int64_t{0}]() mutable { return ++preemptions; };
}

struct ReadAcrossResult {
  tlm::tlm_response_status status;
  // The read's buffer, and as many bytes again past it: all kUntouched
  // before the read.
  std::vector<std::uint8_t> buffer;
};

// Reads `asked` bytes across into the front of a buffer twice that size.
ReadAcrossResult ReadAcross(BusDriver& bus, std::size_t asked) {
  std::vector<std::uint8_t> buffer(2 * asked, kUntouched);
  const tlm::tlm_response_status status =
      bus.Read(0x40, std::span{buffer}.first(asked));
  return {.status = status, .buffer = buffer};
}

struct DebugReadAcrossResult {
  unsigned given;
  // The read's buffer, and as many bytes again past it: all kUntouched
  // before the read.
  std::vector<std::uint8_t> buffer;
};

// Reads `asked` bytes across by debug transport, into the front of a
// buffer twice that size.
DebugReadAcrossResult DebugReadAcross(BusDriver& bus, std::size_t asked) {
  std::vector<std::uint8_t> buffer(2 * asked, kUntouched);
  const unsigned given = bus.DebugRead(0x40, std::span{buffer}.first(asked));
  return {.given = given, .buffer = buffer};
}

TEST(WhenADebugReplySaysItGaveMoreBytesThanAsked,
     NoMoreThanAskedAreGivenOrWritten) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.answer = [](const ProcessBridgeMessage& request) {
    ProcessBridgeMessage reply = ReplyWithBytes(request, request.length);
    reply.length = 2 * request.length;
    return reply;
  };
  DebugReadAcrossResult read{};

  scene.Run([&](BusDriver& bus) { read = DebugReadAcross(bus, 4); });

  EXPECT_EQ(read.given, 4U);
  EXPECT_THAT(std::span{read.buffer}.last(4), Each(kUntouched));
}

TEST(WhenADebugReadsReplyCarriesOtherThanTheBytesAsked,
     NoneAreGivenAndNothingIsWrittenToItsBuffer) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.answer = [](const ProcessBridgeMessage& request) {
    ProcessBridgeMessage reply =
        ReplyWithBytes(request, std::size_t{2} * request.length);
    reply.length = request.length;
    return reply;
  };
  DebugReadAcrossResult read{};

  scene.Run([&](BusDriver& bus) { read = DebugReadAcross(bus, 4); });

  EXPECT_EQ(read.given, 0U);
  EXPECT_THAT(read.buffer, Each(kUntouched));
}

TEST(WhenAReadsReplyCarriesMoreBytesThanAsked,
     TheReadFailsAndNothingIsWrittenToItsBuffer) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.answer = [](const ProcessBridgeMessage& request) {
    return ReplyWithBytes(request, request.length + 4);
  };
  ReadAcrossResult read{};

  scene.Run([&](BusDriver& bus) { read = ReadAcross(bus, 4); });

  EXPECT_EQ(read.status, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_THAT(read.buffer, Each(kUntouched));
}

TEST(WhenAReadsReplyCarriesFewerBytesThanAsked,
     TheReadFailsAndNothingIsWrittenToItsBuffer) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.answer = [](const ProcessBridgeMessage& request) {
    return ReplyWithBytes(request, request.length - 1);
  };
  ReadAcrossResult read{};

  scene.Run([&](BusDriver& bus) { read = ReadAcross(bus, 4); });

  EXPECT_EQ(read.status, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_THAT(read.buffer, Each(kUntouched));
}

TEST(WhenAReadsReplySaysItFailed,
     ItsStatusIsTheReadsAndItsBytesAreNotLookedAt) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.answer = [](const ProcessBridgeMessage& request) {
    return ReplyWithBytes(request, 0, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  };
  ReadAcrossResult read{};

  scene.Run([&](BusDriver& bus) { read = ReadAcross(bus, 4); });

  EXPECT_EQ(read.status, tlm::TLM_ADDRESS_ERROR_RESPONSE);
  EXPECT_THAT(read.buffer, Each(kUntouched));
}

TEST(WhenATransactionHereIsLargerThanTheLargestThatCrosses,
     ItIsRefusedWithABurstErrorAndDoesNotCross) {
  AnEndAndAStandInFarEnd scene;
  tlm::tlm_response_status status{};

  scene.Run([&](BusDriver& bus) {
    std::vector<std::uint8_t> buffer(
        socpuppet::kLargestProcessBridgeTransaction + 1);
    status = bus.Read(0x40, buffer);
  });

  EXPECT_EQ(status, tlm::TLM_BURST_ERROR_RESPONSE);
  EXPECT_TRUE(scene.far_end.requests.empty());
}

TEST(WhenAFarEndAsksToReadMoreThanTheLargestTransaction,
     ItIsRefusedWithABurstErrorAndNotMade) {
  AnEndAndAStandInFarEnd scene;
  scene.FarEndAsks(FarEndRead(socpuppet::kLargestProcessBridgeTransaction + 1));

  scene.Run([](BusDriver&) {});

  ASSERT_EQ(scene.far_end.replies.size(), 1U);
  EXPECT_EQ(scene.far_end.replies.front().status,
            tlm::TLM_BURST_ERROR_RESPONSE);
  EXPECT_TRUE(scene.made.empty());
}

TEST(WhenAFarEndsWriteCarriesOtherThanTheBytesItNames, ItIsRefusedAndNotMade) {
  AnEndAndAStandInFarEnd scene;
  scene.FarEndAsks(FarEndWrite(8, {1, 2, 3, 4}));

  scene.Run([](BusDriver&) {});

  ASSERT_EQ(scene.far_end.replies.size(), 1U);
  EXPECT_EQ(scene.far_end.replies.front().status,
            tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_TRUE(scene.made.empty());
}

// Reads 4 bytes across in a transaction that `shape` changes first.
tlm::tlm_response_status ReadShapedAcross(
    BusDriver& bus,
    const std::function<void(tlm::tlm_generic_payload&)>& shape) {
  std::array<std::uint8_t, 4> bytes{};
  return bus.ReadShaped(0x40, bytes, shape);
}

// What a transaction says beyond its address and bytes is carried or
// refused, never dropped: byte enables do not cross yet.
TEST(WhenATransactionHasByteEnables,
     ItIsRefusedWithAByteEnableErrorAndDoesNotCross) {
  AnEndAndAStandInFarEnd scene;
  std::array<std::uint8_t, 4> enables{0xFF, 0, 0xFF, 0};
  tlm::tlm_response_status status{};

  scene.Run([&](BusDriver& bus) {
    status = ReadShapedAcross(bus, [&](tlm::tlm_generic_payload& read) {
      read.set_byte_enable_ptr(enables.data());
      read.set_byte_enable_length(enables.size());
    });
  });

  EXPECT_EQ(status, tlm::TLM_BYTE_ENABLE_ERROR_RESPONSE);
  EXPECT_TRUE(scene.far_end.requests.empty());
}

// Nor does streaming: the same few bytes of the target read over and over.
TEST(WhenATransactionStreams, ItIsRefusedWithABurstErrorAndDoesNotCross) {
  AnEndAndAStandInFarEnd scene;
  tlm::tlm_response_status status{};

  scene.Run([&](BusDriver& bus) {
    status = ReadShapedAcross(bus, [](tlm::tlm_generic_payload& read) {
      read.set_streaming_width(1);
    });
  });

  EXPECT_EQ(status, tlm::TLM_BURST_ERROR_RESPONSE);
  EXPECT_TRUE(scene.far_end.requests.empty());
}

TEST(WhenATransactionIsNeitherAReadNorAWrite,
     ItIsRefusedWithACommandErrorAndDoesNotCross) {
  AnEndAndAStandInFarEnd scene;
  tlm::tlm_response_status status{};

  scene.Run([&](BusDriver& bus) {
    status = ReadShapedAcross(bus, [](tlm::tlm_generic_payload& access) {
      access.set_command(tlm::TLM_IGNORE_COMMAND);
    });
  });

  EXPECT_EQ(status, tlm::TLM_COMMAND_ERROR_RESPONSE);
  EXPECT_TRUE(scene.far_end.requests.empty());
}

// 🎭 An extension no link here carries.
struct Eggs : tlm::tlm_extension<Eggs> {
  tlm::tlm_extension_base* clone() const override { return new Eggs(*this); }
  void copy_from(const tlm::tlm_extension_base& /*other*/) override {}
};

TEST(WhenATransactionCarriesAnExtensionTheLinkDoesNotCarry,
     ItIsRefusedAndDoesNotCross) {
  AnEndAndAStandInFarEnd scene;
  Eggs eggs;
  tlm::tlm_response_status status{};

  scene.Run([&](BusDriver& bus) {
    status = ReadShapedAcross(bus, [&](tlm::tlm_generic_payload& read) {
      read.set_extension(&eggs);
    });
  });

  EXPECT_EQ(status, tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_TRUE(scene.far_end.requests.empty());
}

// 🎭 An extension of two bytes that a test's link carries.
struct Bacon : tlm::tlm_extension<Bacon> {
  explicit Bacon(std::uint16_t bacon) : value(bacon) {}
  tlm::tlm_extension_base* clone() const override { return new Bacon(*this); }
  void copy_from(const tlm::tlm_extension_base& other) override {
    value = static_cast<const Bacon&>(other).value;
  }
  std::uint16_t value;
};

socpuppet::ProcessBridgeExtensions CarryingBacon() {
  socpuppet::ProcessBridgeExtensions extensions;
  extensions.Carry<Bacon>(
      2,
      [](const Bacon& bacon, std::span<std::uint8_t> bytes) {
        socpuppet::StoreLittleEndian(bacon.value, bytes);
      },
      [](std::span<const std::uint8_t> bytes) {
        return Bacon(socpuppet::LoadLittleEndian<std::uint16_t>(bytes));
      });
  return extensions;
}

// The bytes a far end that carries Bacon sends for one.
std::vector<std::uint8_t> BaconBytes() {
  Bacon bacon{0x4242};
  tlm::tlm_generic_payload read;
  read.set_extension(&bacon);
  // No bytes, should the extensions not carry it: no test expects that.
  std::vector<std::uint8_t> bytes =
      CarryingBacon().BytesOf(read).value_or(std::vector<std::uint8_t>{});
  read.clear_extension(&bacon);
  return bytes;
}

TEST(WhenAFarEndsRequestNamesAnExtensionTheLinkDoesNotCarry,
     ItIsRefusedAndNotMade) {
  AnEndAndAStandInFarEnd scene;
  ProcessBridgeMessage read = FarEndRead(4);
  // Bacon, from a far end whose link carries it, to an end whose carries
  // nothing.
  read.extensions = BaconBytes();
  scene.FarEndAsks(read);

  scene.Run([](BusDriver&) {});

  ASSERT_EQ(scene.far_end.replies.size(), 1U);
  EXPECT_EQ(scene.far_end.replies.front().status,
            tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_TRUE(scene.made.empty());
}

// ⚠️ The far end is another process: an extension's bytes are not read
// past their end, nor taken for the extension if they are not its size,
// nor is one extension put on a transaction twice.
struct MisshapenExtension {
  const char* what;
  // The bytes, made by the test when it runs, as Bacon's own are made.
  std::function<std::vector<std::uint8_t>()> bytes;
};

class WhenAFarEndsRequestCarriesAMisshapenExtension
    : public ::testing::TestWithParam<MisshapenExtension> {};

TEST_P(WhenAFarEndsRequestCarriesAMisshapenExtension, ItIsRefusedAndNotMade) {
  AnEndAndAStandInFarEnd scene;
  scene.extensions = CarryingBacon();
  ProcessBridgeMessage read = FarEndRead(4);
  read.extensions = GetParam().bytes();
  scene.FarEndAsks(read);

  scene.Run([](BusDriver&) {});

  ASSERT_EQ(scene.far_end.replies.size(), 1U);
  EXPECT_EQ(scene.far_end.replies.front().status,
            tlm::TLM_GENERIC_ERROR_RESPONSE);
  EXPECT_TRUE(scene.made.empty());
}

INSTANTIATE_TEST_SUITE_P(
    , WhenAFarEndsRequestCarriesAMisshapenExtension,
    ::testing::Values(
        MisshapenExtension{"CutShort",
                           [] {
                             std::vector<std::uint8_t> bytes = BaconBytes();
                             bytes.pop_back();
                             return bytes;
                           }},
        MisshapenExtension{"WithoutItsLength",
                           [] {
                             std::vector<std::uint8_t> bytes = BaconBytes();
                             bytes.resize(2);
                             return bytes;
                           }},
        MisshapenExtension{"Twice",
                           [] {
                             std::vector<std::uint8_t> bytes = BaconBytes();
                             const std::vector<std::uint8_t> again = bytes;
                             bytes.insert(bytes.end(), again.begin(),
                                          again.end());
                             return bytes;
                           }},
        // Bacon, saying it is one byte where it is two.
        MisshapenExtension{
            "OfTheWrongSize",
            [] { return std::vector<std::uint8_t>{0, 1, 0, 0x42}; }}),
    [](const auto& misshapen) { return std::string(misshapen.param.what); });

// ⚠️ The far end is another process, and may end mid-run: a call waiting
// for it does not wait for ever, and the run says which bridge it was.
TEST(WhenTheFarEndGoesAwayWhileACallWaitsForItsReply,
     TheCallFailsAndTheRunEndsWithAnErrorNamingTheBridge) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.goes_away_when_asked = true;
  tlm::tlm_response_status status{};

  const std::string error = ErrorEndingTheRun([&] {
    scene.Run([&](BusDriver& bus) { status = ReadAcross(bus, 4).status; });
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`end`"));
  EXPECT_EQ(status, tlm::TLM_GENERIC_ERROR_RESPONSE);
}

// ⚠️ A script whose access fails ends the run with an error of its own, a
// hole in the address map say, before the run next looks at its far ends:
// the far end is what went wrong, so it is what the run says.
TEST(WhenAModelEndsTheRunOverACallThatFoundTheFarEndGone,
     TheRunsErrorIsStillThatTheFarEndWentAway) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.goes_away_when_asked = true;

  const std::string error = ErrorEndingTheRun([&] {
    scene.Run([](BusDriver& bus) {
      ReadAcross(bus, 4);
      socpuppet::FailSimulation(socpuppet::BusError("nothing mapped there"));
    });
  });

  EXPECT_THAT(error, ::testing::HasSubstr("`end` went away"));
}

// 🎓 A call spins a little before it sleeps for its reply, which pays
// while the process that answers has a core of its own. Where processes
// outnumber cores, the reply comes only once the call has slept and given
// up its core, and the spin was that much time lost: a process whose
// replies keep coming so, while the system keeps taking its core for
// other programs, stops spinning (core/spin_before_sleeping.h).
TEST(WhenRepliesHaveComeOnlyToCallsThatSleptWhileTheProcesssCoreWasWanted,
     TheNextCallSleepsAfterOneLook) {
  AnEndAndAStandInFarEnd scene;
  scene.preemptions = PreemptedAgainEachTimeItIsAsked();
  scene.far_end.answers_only_a_call_that_sleeps = true;

  scene.Run([&](BusDriver& bus) {
    for (int call = 0; call < SpinBeforeSleeping::kInVainBeforeResting;
         ++call) {
      ReadAcross(bus, 4);
    }
    scene.far_end.looks_before_sleeping.clear();
    ReadAcross(bus, 4);
  });

  EXPECT_THAT(scene.far_end.looks_before_sleeping, ElementsAre(1));
}

// ⚠️ That a call spins shows only in how often it looks before it sleeps,
// and a spin is 50 µs of the wall, of which a busy machine may give one
// call none. So the two tests below ask that some call of many looked more
// than once, where a process that had stopped spinning would have looked
// once each time.

// A reply that is there at a call's first look came while it would have
// spun, so the spins in vain before it no longer count.
TEST(WhenRepliesThatAreThereAtOnceComeBetweenOnesThatComeToASleeper,
     TheCallsGoOnSpinning) {
  constexpr int kPairs = 10;
  static_assert(2 * kPairs < SpinBeforeSleeping::kRest);
  AnEndAndAStandInFarEnd scene;
  scene.preemptions = PreemptedAgainEachTimeItIsAsked();

  scene.Run([&](BusDriver& bus) {
    const auto a_call_that_sleeps_and_one_answered_at_once = [&] {
      scene.far_end.answers_only_a_call_that_sleeps = true;
      ReadAcross(bus, 4);
      scene.far_end.answers_only_a_call_that_sleeps = false;
      ReadAcross(bus, 4);
    };
    // As many sleepers as would stop a process whose replies came to
    // sleepers alone: each of these spins whatever comes between them.
    for (int pair = 0; pair < SpinBeforeSleeping::kInVainBeforeResting;
         ++pair) {
      a_call_that_sleeps_and_one_answered_at_once();
    }
    scene.far_end.looks_before_sleeping.clear();
    for (int pair = 0; pair < kPairs; ++pair) {
      a_call_that_sleeps_and_one_answered_at_once();
    }
  });

  EXPECT_THAT(scene.far_end.looks_before_sleeping, Contains(Gt(1)));
}

// With cores to spare, a reply that comes late comes from a process that
// was busy, and the spin held nobody up.
TEST(WhenRepliesComeOnlyToCallsThatSleepAndTheProcessIsNeverPreempted,
     TheCallsGoOnSpinning) {
  constexpr int kCalls = 10;
  static_assert(kCalls < SpinBeforeSleeping::kRest);
  AnEndAndAStandInFarEnd scene;
  scene.preemptions = [] { return std::int64_t{0}; };
  scene.far_end.answers_only_a_call_that_sleeps = true;

  scene.Run([&](BusDriver& bus) {
    // As many as would stop a process whose core was wanted.
    for (int call = 0; call < SpinBeforeSleeping::kInVainBeforeResting;
         ++call) {
      ReadAcross(bus, 4);
    }
    scene.far_end.looks_before_sleeping.clear();
    for (int call = 0; call < kCalls; ++call) {
      ReadAcross(bus, 4);
    }
  });

  EXPECT_THAT(scene.far_end.looks_before_sleeping, Contains(Gt(1)));
}

// ⚠️ Debug transport may not wait in simulated time, and an ordinary
// transaction may: a debug access waiting for its reply answers the far
// end's debug accesses only. Here a debugger looks from outside the kernel,
// between its steps, where nothing can be made that waits.
TEST(WhenADebugReadWaitsForItsReply, AFarEndsOrdinaryRequestWaitsForTheKernel) {
  AnEndAndAStandInFarEnd scene;
  scene.far_end.answers_a_take_late = true;
  scene.FarEndAsks(FarEndRead(4));
  bool debug_read = false;
  std::size_t made_meanwhile = 0;

  scene.Run([](BusDriver&) {},
            [&](socpuppet::Platform& platform) {
              std::array<std::byte, 4> bytes{};
              debug_read = platform.DebugRead("driver.socket", 0x40, bytes);
              made_meanwhile = scene.made.size();
            });

  EXPECT_TRUE(debug_read);
  EXPECT_EQ(made_meanwhile, 0U);
  EXPECT_EQ(scene.made.size(), 1U);
}

// ⚠️ The two ends of a bridge are given as many wires each: a far end that
// raises one this end does not have was built otherwise.
TEST(WhenAFarEndRaisesAWireThisEndDoesNotHave,
     TheRunEndsWithAnErrorNamingTheBridge) {
  AnEndAndAStandInFarEnd scene;
  // Sent, not asked: a wire has no reply. The scene's end has no wires, so
  // wire 0 is one it does not have.
  scene.far_end.ask.push_back({.kind = Kind::kWire, .address = 0, .data = {1}});

  const std::string error =
      ErrorEndingTheRun([&] { scene.Run([](BusDriver&) {}); });

  EXPECT_THAT(error, ::testing::HasSubstr("`end`"));
}

TEST(WhenAFarEndsWireCarriesOtherThanOneByteOfLevel,
     TheRunEndsWithAnErrorNamingTheBridge) {
  AnEndAndAStandInFarEnd scene;
  scene.wires = 1;
  scene.far_end.ask.push_back(
      {.kind = Kind::kWire, .address = 0, .data = {1, 0}});

  const std::string error =
      ErrorEndingTheRun([&] { scene.Run([](BusDriver&) {}); });

  EXPECT_THAT(error, ::testing::HasSubstr("`end`"));
}

// 🎭 A pipe that counts how often it is looked at and how often it is
// asked for the descriptor that says whether anything has come: a local
// socket's end, whose far end the test writes a byte to for a goodbye to
// have come. The descriptor says so unless a send has read what had come,
// which the pipe's sends do once told to.
class PipeThatCountsItsLooks final : public socpuppet::ProcessBridgePipe {
 public:
  PipeThatCountsItsLooks() {
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets_.data()) != 0) {
      throw std::runtime_error("no pair of sockets");
    }
  }
  ~PipeThatCountsItsLooks() override {
    ::close(sockets_[0]);
    if (sockets_[1] >= 0) ::close(sockets_[1]);
  }

  void AGoodbyeComes() const {
    const std::uint8_t byte = 0;
    ASSERT_EQ(::send(sockets_[1], &byte, 1, 0), 1);
  }

  // The far end closes its end: this one's socket is readable from now on,
  // as a real pipe's is, and the pipe says its far end has gone.
  void FarEndGoes() {
    ::close(sockets_[1]);
    sockets_[1] = -1;
    far_end_has_gone_ = true;
  }

  // From now on a send reads what has come, as a socket's does when it
  // would wait for room: what it read is the pipe's, the descriptor no
  // longer shows it, and until it is taken the pipe names no descriptor.
  void ItsSendsReadWhatHasCome() { sends_read_ = true; }

  // From now on a send fails, after reading what has come if its sends do:
  // as a socket's does when the system refuses it.
  void ItsSendsFail() { sends_fail_ = true; }

  void Send(const ProcessBridgeMessage& /*message*/) override {
    if (sends_read_ && SomethingIsOnTheSocket()) read_by_a_send_ = true;
    if (sends_fail_) throw std::runtime_error("the send failed");
  }

  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    ++looks;
    if (!std::exchange(read_by_a_send_, false) && !SomethingIsOnTheSocket()) {
      return {};
    }
    return {{.kind = Kind::kGoodbye, .data = {}}};
  }

  std::optional<int> Descriptor() const override { return sockets_[0]; }
  std::optional<int> ReadableIfAnythingHasCome() const override {
    ++asks;
    if (read_by_a_send_) return std::nullopt;
    return sockets_[0];
  }
  bool FarEndHasGone() const override { return far_end_has_gone_; }

  int looks = 0;
  // How often it was asked for the descriptor that says whether anything
  // has come.
  mutable int asks = 0;

 private:
  // Takes a byte off the socket, if one has come.
  bool SomethingIsOnTheSocket() const {
    std::uint8_t byte = 0;
    return ::recv(sockets_[0], &byte, 1, MSG_DONTWAIT) == 1;
  }

  std::array<int, 2> sockets_{};
  bool far_end_has_gone_ = false;
  bool sends_read_ = false;
  bool sends_fail_ = false;
  bool read_by_a_send_ = false;
};

// 🎓 A grid of 64 chips on two cores has some 160 bridges in each process,
// and each process looks at them all between any two moments, nearly
// always to find nothing: at a read of each pipe, 23 million reads for the
// 107 thousand messages of one prompt. Pipes that can say by a descriptor
// whether anything has come are asked all at once, from the look after
// the one that first hears each say so.
TEST(WhenNothingHasComeThroughPipesWhoseDescriptorsSaySo, NoneIsLookedAt) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks first_pipe;
  PipeThatCountsItsLooks second_pipe;
  const socpuppet::ProcessBridgeEnd first{"first", first_pipe, bridges};
  const socpuppet::ProcessBridgeEnd second{"second", second_pipe, bridges};
  bridges.TakeWhatHasCome();
  first_pipe.looks = 0;
  second_pipe.looks = 0;

  const bool something_came = bridges.TakeWhatHasCome();

  EXPECT_FALSE(something_came);
  EXPECT_EQ(first_pipe.looks, 0);
  EXPECT_EQ(second_pipe.looks, 0);
}

TEST(WhenSomethingHasComeThroughOneOfSeveralPipes, ThatOneAloneIsLookedAt) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks first_pipe;
  PipeThatCountsItsLooks second_pipe;
  const socpuppet::ProcessBridgeEnd first{"first", first_pipe, bridges};
  const socpuppet::ProcessBridgeEnd second{"second", second_pipe, bridges};
  bridges.TakeWhatHasCome();
  first_pipe.looks = 0;
  second_pipe.looks = 0;
  second_pipe.AGoodbyeComes();

  const bool something_came = bridges.TakeWhatHasCome();

  EXPECT_TRUE(something_came);
  EXPECT_EQ(first_pipe.looks, 0);
  EXPECT_EQ(second_pipe.looks, 1);
  EXPECT_TRUE(second.FarEndHasSaidGoodbye());
}

// ⚠️ What has come by the first look of all is taken at it: nothing has
// asked the system about that pipe's descriptor yet.
TEST(WhenSomethingHasComeByTheFirstLookOfAll, ItIsTaken) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks pipe;
  const socpuppet::ProcessBridgeEnd end{"end", pipe, bridges};
  pipe.AGoodbyeComes();

  EXPECT_TRUE(bridges.TakeWhatHasCome());
  EXPECT_TRUE(end.FarEndHasSaidGoodbye());
}

// 🎓 A process of a grid of 225 chips on eight cores has some 800 pipes,
// and a look that asked each of them anything would be most of what the
// process does: a pipe that has said its descriptor tells is not asked
// again until a send through it may have changed that.
TEST(WhenNothingHasComeThroughPipesWhoseDescriptorsSaySo,
     ALookAsksNothingOfThem) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks first_pipe;
  PipeThatCountsItsLooks second_pipe;
  const socpuppet::ProcessBridgeEnd first{"first", first_pipe, bridges};
  const socpuppet::ProcessBridgeEnd second{"second", second_pipe, bridges};
  bridges.TakeWhatHasCome();
  first_pipe.asks = 0;
  second_pipe.asks = 0;

  bridges.TakeWhatHasCome();

  EXPECT_EQ(first_pipe.asks, 0);
  EXPECT_EQ(second_pipe.asks, 0);
}

// The bridges of one end, whose pipe's descriptor they have begun to ask
// the system about, and whose send has then read the far end's goodbye:
// the descriptor shows nothing, and the pipe names none.
struct AfterASendReadWhatHadCome {
  AfterASendReadWhatHadCome() {
    bridges.TakeWhatHasCome();
    pipe.ItsSendsReadWhatHasCome();
    pipe.AGoodbyeComes();
    bridges.SayGoodbye();
  }

  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks pipe;
  socpuppet::ProcessBridgeEnd end{"end", pipe, bridges};
};

// ⚠️ What a send read is in the pipe, where no descriptor shows it: the
// next look takes it from the pipe itself.
TEST(WhenASendReadWhatHadComeThroughItsPipe, TheNextLookTakesIt) {
  AfterASendReadWhatHadCome scene;

  const bool something_came = scene.bridges.TakeWhatHasCome();

  EXPECT_TRUE(something_came);
  EXPECT_TRUE(scene.end.FarEndHasSaidGoodbye());
}

// ⚠️ A send that fails may have read first: what it read is still in the
// pipe, and whoever catches the failure and looks again takes it.
TEST(WhenASendThatFailedHadReadWhatHadCome, TheNextLookTakesIt) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks pipe;
  const socpuppet::ProcessBridgeEnd end{"end", pipe, bridges};
  // The pipe names its descriptor, so the bridges watch that from here on,
  // and look at the pipe only when it shows something.
  bridges.TakeWhatHasCome();
  pipe.ItsSendsReadWhatHasCome();
  pipe.ItsSendsFail();
  pipe.AGoodbyeComes();
  ASSERT_THROW(bridges.SayGoodbye(), std::runtime_error);

  const bool something_came = bridges.TakeWhatHasCome();

  EXPECT_TRUE(something_came);
  EXPECT_TRUE(end.FarEndHasSaidGoodbye());
}

// More has come since, which the descriptor shows: the pipe is on both
// lists for this look, and is read for one.
TEST(WhenASendReadWhatHadComeThroughItsPipeAndMoreHasComeSince,
     TheNextLookReadsThePipeOnce) {
  AfterASendReadWhatHadCome scene;
  scene.pipe.AGoodbyeComes();
  scene.pipe.looks = 0;

  scene.bridges.TakeWhatHasCome();

  EXPECT_EQ(scene.pipe.looks, 1);
}

TEST(WhenWhatASendReadHasBeenTaken, ThePipeIsNotLookedAtWhileNothingComes) {
  AfterASendReadWhatHadCome scene;
  scene.bridges.TakeWhatHasCome();
  scene.pipe.looks = 0;

  scene.bridges.TakeWhatHasCome();

  EXPECT_EQ(scene.pipe.looks, 0);
}

TEST(WhenWhatASendReadHasBeenTaken, WhatComesThroughThePipeAfterIsTaken) {
  AfterASendReadWhatHadCome scene;
  scene.bridges.TakeWhatHasCome();
  scene.pipe.AGoodbyeComes();

  EXPECT_TRUE(scene.bridges.TakeWhatHasCome());
}

// A wait that ends is over in microseconds, and one that nothing ends
// lasts the time it is given: far longer than the first, to tell a wait
// that ended, and long enough beside it, to tell one that did not.
constexpr std::chrono::seconds kFarLongerThanAWaitThatEnds{10};
constexpr std::chrono::milliseconds kLongEnoughToTellFromAtOnce{20};

// A local socket that something has come to, and so is readable.
class SocketWithSomethingToRead {
 public:
  SocketWithSomethingToRead() {
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets_.data()) != 0) {
      throw std::runtime_error("no pair of sockets");
    }
    const std::uint8_t byte = 0;
    if (::send(sockets_[1], &byte, 1, 0) != 1) {
      throw std::runtime_error("nothing sent");
    }
  }
  ~SocketWithSomethingToRead() {
    ::close(sockets_[0]);
    ::close(sockets_[1]);
  }
  SocketWithSomethingToRead(const SocketWithSomethingToRead&) = delete;
  SocketWithSomethingToRead& operator=(const SocketWithSomethingToRead&) =
      delete;

  int Descriptor() const { return sockets_[0]; }

 private:
  std::array<int, 2> sockets_{};
};

// How long a wait for what comes through `bridges`' pipes lasted, given
// `at_most`, and `others` to wait on beside them.
std::chrono::steady_clock::duration WaitedFor(
    socpuppet::ProcessBridges& bridges,
    std::chrono::steady_clock::duration at_most,
    std::span<const int> others = {}) {
  const auto began = std::chrono::steady_clock::now();
  bridges.WaitForWhatComes(began + at_most, others);
  return std::chrono::steady_clock::now() - began;
}

// 🎓 A process with nothing to do sleeps until something comes through one
// of its pipes, however many it has: a grid of 225 chips on eight cores
// has some 800 in each process.
TEST(WhenAProcessWaitsForWhatComesThroughItsPipes,
     WhatComesThroughAnyOneEndsTheWait) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks first_pipe;
  PipeThatCountsItsLooks second_pipe;
  const socpuppet::ProcessBridgeEnd first{"first", first_pipe, bridges};
  const socpuppet::ProcessBridgeEnd second{"second", second_pipe, bridges};
  second_pipe.AGoodbyeComes();

  EXPECT_LT(WaitedFor(bridges, kFarLongerThanAWaitThatEnds),
            kFarLongerThanAWaitThatEnds);
}

TEST(WhenAProcessWaitsForWhatComesThroughItsPipes,
     WithNothingComingItWaitsOutTheTimeItWasGiven) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks pipe;
  const socpuppet::ProcessBridgeEnd end{"end", pipe, bridges};

  EXPECT_GE(WaitedFor(bridges, kLongEnoughToTellFromAtOnce),
            kLongEnoughToTellFromAtOnce);
}

// 🐧 A far end outside the simulation, a QEMU guest say, has a descriptor
// of its own, which the run hands the wait.
TEST(WhenAProcessWaitsForWhatComesThroughItsPipes,
     WhatComesToADescriptorItWasHandedEndsTheWait) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks pipe;
  const socpuppet::ProcessBridgeEnd end{"end", pipe, bridges};
  const SocketWithSomethingToRead outside;
  const std::array<int, 1> others{outside.Descriptor()};

  EXPECT_LT(WaitedFor(bridges, kFarLongerThanAWaitThatEnds, others),
            kFarLongerThanAWaitThatEnds);
}

// ⚠️ A socket whose far end has closed is readable for ever: a wait on it
// would end at once each time, and a process waiting for another far end
// would spin.
TEST(WhenAFarEndHasGone, AWaitForWhatComesIsNotEndedByItsPipe) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks gone_pipe;
  PipeThatCountsItsLooks other_pipe;
  const socpuppet::ProcessBridgeEnd gone{"gone", gone_pipe, bridges};
  const socpuppet::ProcessBridgeEnd other{"other", other_pipe, bridges};
  gone_pipe.FarEndGoes();

  EXPECT_GE(WaitedFor(bridges, kLongEnoughToTellFromAtOnce),
            kLongEnoughToTellFromAtOnce);
}

// A wait on every pipe, over at once: each pipe has been waited on since.
void AWaitHasBeenOnItsPipes(socpuppet::ProcessBridges& bridges) {
  bridges.WaitForWhatComes(std::chrono::steady_clock::now());
}

TEST(WhenAFarEndGoesAfterAWaitOnItsPipe, TheNextWaitIsNotEndedByIt) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks gone_pipe;
  PipeThatCountsItsLooks other_pipe;
  const socpuppet::ProcessBridgeEnd gone{"gone", gone_pipe, bridges};
  const socpuppet::ProcessBridgeEnd other{"other", other_pipe, bridges};
  AWaitHasBeenOnItsPipes(bridges);
  gone_pipe.FarEndGoes();

  EXPECT_GE(WaitedFor(bridges, kLongEnoughToTellFromAtOnce),
            kLongEnoughToTellFromAtOnce);
}

TEST(WhenAFarEndGoesAfterAWaitOnItsPipe,
     WhatComesThroughAnotherStillEndsTheWait) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks gone_pipe;
  PipeThatCountsItsLooks other_pipe;
  const socpuppet::ProcessBridgeEnd gone{"gone", gone_pipe, bridges};
  const socpuppet::ProcessBridgeEnd other{"other", other_pipe, bridges};
  AWaitHasBeenOnItsPipes(bridges);
  gone_pipe.FarEndGoes();
  other_pipe.AGoodbyeComes();

  EXPECT_LT(WaitedFor(bridges, kFarLongerThanAWaitThatEnds),
            kFarLongerThanAWaitThatEnds);
}

// ⚠️ With no time given, a wait that nothing can end is an error, not a
// process asleep for good.
TEST(WhenEveryFarEndHasGone, AWaitWithNoTimeGivenThrowsNamingABridge) {
  socpuppet::ProcessBridges bridges;
  PipeThatCountsItsLooks pipe;
  const socpuppet::ProcessBridgeEnd end{"end", pipe, bridges};
  pipe.FarEndGoes();

  EXPECT_THAT([&] { bridges.WaitForWhatComes(); },
              ::testing::ThrowsMessage<std::runtime_error>(
                  ::testing::HasSubstr("`end` has gone")));
}

// ⚠️ A socket's pipe may see the far end's leaving one look after its
// last message: the look after still reads that pipe, whose socket the
// system says is readable, so the far end is not waited on for good.
TEST(WhenAFarEndSaidGoodbyeThroughASocketAndLeft, TheNextLookFindsItGone) {
  std::array<int, 2> sockets{};
  ASSERT_EQ(::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets.data()), 0);
  socpuppet::ProcessBridges bridges;
  // The pipe closes the first socket, and the test the second.
  const socpuppet::ProcessBridgeEnd end{
      "end", std::make_unique<socpuppet::SocketPipe>(sockets[0]), bridges};
  const std::vector<std::uint8_t> goodbye =
      socpuppet::ProcessBridgeFrame::Of({.kind = Kind::kGoodbye, .data = {}});
  ASSERT_EQ(::send(sockets[1], goodbye.data(), goodbye.size(), 0),
            static_cast<ssize_t>(goodbye.size()));
  ::close(sockets[1]);

  bridges.TakeWhatHasCome();
  bridges.TakeWhatHasCome();

  EXPECT_TRUE(end.FarEndHasGone());
}

// 🎭 A far end in step, whose debugger asks for more than a transaction
// may carry, which this end refuses with a reply of its own, so that the
// scene needs nothing for the request to be made on. Its mark for the step
// comes as that reply is sent: the send reads it, as a socket's does when
// it would wait for room, so nothing shows that it has come. It gives no
// descriptor: a wait on it lasts as long as the wait is given.
class FarEndWhoseMarkComesAsItsDebuggerIsAnswered final
    : public socpuppet::ProcessBridgePipe {
 public:
  void Send(const ProcessBridgeMessage& message) override {
    if (message.kind != Kind::kReply) return;
    coming_.push_back({.kind = Kind::kMark, .id = 1, .data = {}});
  }
  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    return std::exchange(coming_, {});
  }
  std::optional<int> Descriptor() const override { return std::nullopt; }
  bool FarEndHasGone() const override { return false; }

 private:
  std::vector<ProcessBridgeMessage> coming_{
      {
          .kind = Kind::kRequest,
          .command = Command::kRead,
          .address = 0x40,
          .length = socpuppet::kLargestProcessBridgeTransaction + 1,
          .id = 1,
          .debug = true,
          .data = {},
      },
  };
};

// ⚠️ In step, a process waiting for the far ends' marks answers their
// debuggers meanwhile, and an answer's send may read the very mark it
// waits for: a round that answered looks again before it waits.
TEST(WhenAnAnswerToADebuggerReadTheMarkAProcessWaitsFor,
     TheWaitForMarksEndsWithoutWaitingOutItsTime) {
  socpuppet::ProcessBridges bridges;
  FarEndWhoseMarkComesAsItsDebuggerIsAnswered far_end;
  const socpuppet::ProcessBridgeEnd end{"end", far_end, bridges};
  bridges.KeepInStep();

  const auto began = std::chrono::steady_clock::now();
  bridges.WaitForMarks(1, kFarLongerThanAWaitThatEnds,
                       sc_core::sc_time(1, sc_core::SC_US));
  const auto waited = std::chrono::steady_clock::now() - began;

  EXPECT_LT(waited, kFarLongerThanAWaitThatEnds);
}

// What passes between three far ends of one process, and what they saw.
struct BetweenThreeFarEnds {
  // The third's debugger asks, from when the first says.
  bool the_debugger_asks = false;
  bool the_debugger_was_answered = false;
  // A crossing to the second waits for its reply.
  bool a_crossing_is_held_up = false;
  bool the_debugger_was_answered_while_the_crossing_waited = false;
};

// A goodbye, with which each of the three answers one, for the run to end.
ProcessBridgeMessage AGoodbye() { return {.kind = Kind::kGoodbye, .data = {}}; }

// A reply that `request` succeeded, with a read's bytes.
ProcessBridgeMessage ItSucceeded(const ProcessBridgeMessage& request) {
  return {
      .kind = Kind::kReply,
      .status = static_cast<std::int8_t>(tlm::TLM_OK_RESPONSE),
      .id = request.id,
      .data = std::vector<std::uint8_t>(request.length),
  };
}

// 🎭 The first of three far ends: when this process crosses to it, it asks
// something of its own before it replies, and has the third's debugger ask
// at the same moment. It replies once its own request is answered.
class FarEndThatAsksBeforeItReplies final
    : public socpuppet::ProcessBridgePipe {
 public:
  explicit FarEndThatAsksBeforeItReplies(BetweenThreeFarEnds& between)
      : between_(between) {}

  void Send(const ProcessBridgeMessage& message) override {
    if (message.kind == Kind::kRequest) {
      reply_ = ItSucceeded(message);
      coming_.push_back(FarEndRead(4));
      between_.the_debugger_asks = true;
    } else if (message.kind == Kind::kReply) {
      coming_.push_back(reply_);
    } else if (message.kind == Kind::kGoodbye) {
      coming_.push_back(AGoodbye());
    }
  }
  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    return std::exchange(coming_, {});
  }
  std::optional<int> Descriptor() const override { return std::nullopt; }
  bool FarEndHasGone() const override { return false; }

 private:
  BetweenThreeFarEnds& between_;
  std::vector<ProcessBridgeMessage> coming_;
  ProcessBridgeMessage reply_;
};

// 🎭 The second: its process is stopped in the third's debugger, so it
// replies to a request only once that debugger has been answered. So that
// a test ends either way, it gives in when the call that waits for it goes
// to sleep, which it hears as StandInFarEnd does.
class FarEndHeldUpByADebugger final : public socpuppet::ProcessBridgePipe {
 public:
  explicit FarEndHeldUpByADebugger(BetweenThreeFarEnds& between)
      : between_(between) {
    std::array<int, 2> sockets{};
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets.data()) != 0) {
      throw std::runtime_error("no pair of sockets");
    }
    // A socket whose far end has closed is readable from then on.
    ::close(sockets[1]);
    always_readable_ = sockets[0];
  }
  ~FarEndHeldUpByADebugger() override { ::close(always_readable_); }
  FarEndHeldUpByADebugger(const FarEndHeldUpByADebugger&) = delete;
  FarEndHeldUpByADebugger& operator=(const FarEndHeldUpByADebugger&) = delete;

  void Send(const ProcessBridgeMessage& message) override {
    if (message.kind == Kind::kGoodbye) coming_.push_back(AGoodbye());
    if (message.kind != Kind::kRequest) return;
    held_up_.push_back(ItSucceeded(message));
    between_.a_crossing_is_held_up = true;
  }
  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    if (between_.the_debugger_was_answered || gave_in_) {
      if (!held_up_.empty()) between_.a_crossing_is_held_up = false;
      coming_.insert(coming_.end(), held_up_.begin(), held_up_.end());
      held_up_.clear();
    }
    return std::exchange(coming_, {});
  }
  std::optional<int> Descriptor() const override {
    if (!held_up_.empty()) gave_in_ = true;
    return always_readable_;
  }
  bool FarEndHasGone() const override { return false; }

 private:
  BetweenThreeFarEnds& between_;
  std::vector<ProcessBridgeMessage> held_up_;
  std::vector<ProcessBridgeMessage> coming_;
  // Told by a const call, when a sleeper asks what to wait on.
  mutable bool gave_in_ = false;
  int always_readable_ = -1;
};

// 🎭 The third: its debugger asks once, when the first far end says, and it
// notes whether the answer came while the crossing to the second waited.
class FarEndWithADebugger final : public socpuppet::ProcessBridgePipe {
 public:
  explicit FarEndWithADebugger(BetweenThreeFarEnds& between)
      : between_(between) {}

  void Send(const ProcessBridgeMessage& message) override {
    if (message.kind == Kind::kGoodbye) coming_.push_back(AGoodbye());
    if (message.kind != Kind::kReply) return;
    between_.the_debugger_was_answered = true;
    between_.the_debugger_was_answered_while_the_crossing_waited =
        between_.a_crossing_is_held_up;
  }
  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    if (between_.the_debugger_asks && !std::exchange(has_asked_, true)) {
      ProcessBridgeMessage debuggers = FarEndRead(4);
      debuggers.debug = true;
      coming_.push_back(std::move(debuggers));
    }
    return std::exchange(coming_, {});
  }
  std::optional<int> Descriptor() const override { return std::nullopt; }
  bool FarEndHasGone() const override { return false; }

 private:
  BetweenThreeFarEnds& between_;
  std::vector<ProcessBridgeMessage> coming_;
  bool has_asked_ = false;
};

// A process with three ends, whose far ends are the three above. What the
// first far end asks is made on the second end, so the answer to it is a
// crossing of its own; what the third's debugger asks is made on a
// recording target. ⚠️ The ends join the process's bridges in the order
// they are added, and the debugger's must be after the one being answered:
// that is the case these far ends are for.
//
//   driver ─▶ first ══ asks before it replies
//   first.initiator ─▶ second ══ held up by the debugger
//   third ══ the debugger
//   third.initiator ─▶ made
class ThreeEndsWhoseSecondIsHeldUpByTheThirdsDebugger {
 public:
  BetweenThreeFarEnds between;

  // Runs free until `script` is done.
  void Run(const std::function<void(BusDriver&)>& script) {
    FarEndThatAsksBeforeItReplies first_far_end{between};
    FarEndHeldUpByADebugger second_far_end{between};
    FarEndWithADebugger third_far_end{between};
    std::vector<RecordedAccess> made;
    socpuppet::Registry registry = socpuppet::BuiltinComponents();
    bool done = false;
    AddBusDriver(registry, "bus_driver", [&](BusDriver& bus) {
      script(bus);
      done = true;
    });
    AddRecordingTarget(registry, "recording_target", made);
    socpuppet::ProcessBridges bridges;
    const auto add_end = [&](const std::string& implementation,
                             socpuppet::ProcessBridgePipe& far_end) {
      registry.Add(
          implementation, [&](const char* name, socpuppet::Parameters&) {
            auto module = std::make_unique<socpuppet::ProcessBridgeEnd>(
                name, far_end, bridges);
            std::vector<socpuppet::Port> ports{
                socpuppet::TargetPort("target", module->target,
                                      /*required=*/false),
                socpuppet::InitiatorPort("initiator", module->initiator,
                                         /*required=*/false),
            };
            return socpuppet::Instance{
                .module = std::move(module),
                .ports = std::move(ports),
            };
          });
    };
    add_end("first_end", first_far_end);
    add_end("second_end", second_far_end);
    add_end("third_end", third_far_end);
    socpuppet::Platform platform{std::move(registry)};
    platform.Add("driver", "bus_driver");
    platform.Add("first", "first_end");
    platform.Add("second", "second_end");
    platform.Add("third", "third_end");
    platform.Add("made", "recording_target");
    platform.Bind("driver.socket", "first.target");
    platform.Bind("first.initiator", "second.target");
    platform.Bind("third.initiator", "made.socket");
    platform.Elaborate();
    socpuppet::RunFree(platform, bridges, [&] { return done; });
  }
};

// ⚠️ A call that waits answers what the far ends ask, and an answer may
// make a crossing of its own, which waits in its turn: that wait must
// still answer what the ends after the one being answered have been
// asked. Here the first end's answer crosses to a process that is stopped
// in a debugger, whose request is at the third end.
TEST(WhenAnAnswerCrossesToAProcessHeldUpByADebuggersRequestAtALaterEnd,
     TheDebuggerIsAnsweredWhileTheCrossingWaits) {
  ThreeEndsWhoseSecondIsHeldUpByTheThirdsDebugger scene;

  scene.Run([](BusDriver& bus) { ReadAcross(bus, 4); });

  EXPECT_TRUE(
      scene.between.the_debugger_was_answered_while_the_crossing_waited);
}

// 🎓 A link's list is fixed when it is built, so what cannot cross is
// found then, not when a transaction comes to need it.
TEST(AListOfALinksExtensions,
     RefusesAsItIsBuiltOneWhoseExtensionsCouldOverrunAFrame) {
  socpuppet::ProcessBridgeExtensions extensions;
  EXPECT_THROW(extensions.Carry<Bacon>(
                   socpuppet::kLargestProcessBridgeExtensions,
                   [](const Bacon&, std::span<std::uint8_t>) {},
                   [](std::span<const std::uint8_t>) { return Bacon(0); }),
               std::logic_error);
}

TEST(AListOfALinksExtensions, RefusesAsItIsBuiltAnExtensionCarriedTwice) {
  socpuppet::ProcessBridgeExtensions extensions = CarryingBacon();
  EXPECT_THROW(extensions.Carry<Bacon>(
                   2, [](const Bacon&, std::span<std::uint8_t>) {},
                   [](std::span<const std::uint8_t>) { return Bacon(0); }),
               std::logic_error);
}

// 🎭 The `Number`th of many extensions of one byte.
template <std::size_t Number>
struct Numbered : tlm::tlm_extension<Numbered<Number>> {
  tlm::tlm_extension_base* clone() const override {
    return new Numbered(*this);
  }
  void copy_from(const tlm::tlm_extension_base& /*other*/) override {}
};

template <std::size_t... Numbers>
void CarryEach(socpuppet::ProcessBridgeExtensions& extensions,
               std::index_sequence<Numbers...> /*numbers*/) {
  (extensions.Carry<Numbered<Numbers>>(
       1, [](const Numbered<Numbers>&, std::span<std::uint8_t>) {},
       [](std::span<const std::uint8_t>) { return Numbered<Numbers>(); }),
   ...);
}

// A record names its extension in one byte.
TEST(AListOfALinksExtensions, RefusesAsItIsBuiltMoreThanAByteCanName) {
  socpuppet::ProcessBridgeExtensions extensions;
  CarryEach(extensions, std::make_index_sequence<256>());
  EXPECT_THROW(extensions.Carry<Bacon>(
                   2, [](const Bacon&, std::span<std::uint8_t>) {},
                   [](std::span<const std::uint8_t>) { return Bacon(0); }),
               std::logic_error);
}

}  // namespace
