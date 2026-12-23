#include "socpuppet/models/process_bridge_end.h"

#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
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
#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/models/process_bridge_extensions.h"
#include "socpuppet/models/run_free.h"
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
using ::testing::Each;
using Kind = ProcessBridgeMessage::Kind;
using Command = ProcessBridgeMessage::Command;

// 🎭 A far end that is a function of what it is sent: each request this end
// sends is answered with what `answer` gives, a goodbye with a goodbye, and
// `ask` is sent to this end as the far end's requests, once. Given
// `goes_away_when_asked`, it goes away instead of answering a request, and
// hears nothing more; given `answers_a_take_late`, each answer comes a take
// after the request, so that a call is still waiting when what was asked
// comes.
class StandInFarEnd final : public socpuppet::ProcessBridgePipe {
 public:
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

  void Send(const ProcessBridgeMessage& message) override {
    if (gone_) return;
    switch (message.kind) {
      case Kind::kRequest:
        requests.push_back(message);
        if (goes_away_when_asked) {
          gone_ = true;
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
    for (ProcessBridgeMessage& request : std::exchange(ask, {})) {
      coming_.push_back(std::move(request));
    }
    std::vector<ProcessBridgeMessage> taken = std::exchange(coming_, {});
    coming_ = std::exchange(late_, {});
    return taken;
  }

  std::optional<int> Descriptor() const override { return std::nullopt; }

  bool FarEndHasGone() const override { return gone_; }

 private:
  std::vector<ProcessBridgeMessage> coming_;
  // Answers for the take after next.
  std::vector<ProcessBridgeMessage> late_;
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
    socpuppet::ProcessBridges bridges;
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

// 🎭 A pipe that counts how often it is looked at, and whose descriptor
// says whether anything has come: a local socket's end, whose far end the
// test writes a byte to for a goodbye to have come.
class PipeThatCountsItsLooks final : public socpuppet::ProcessBridgePipe {
 public:
  PipeThatCountsItsLooks() {
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets_.data()) != 0) {
      throw std::runtime_error("no pair of sockets");
    }
  }
  ~PipeThatCountsItsLooks() override {
    ::close(sockets_[0]);
    ::close(sockets_[1]);
  }

  void AGoodbyeComes() const {
    const std::uint8_t byte = 0;
    ASSERT_EQ(::send(sockets_[1], &byte, 1, 0), 1);
  }

  void Send(const ProcessBridgeMessage& /*message*/) override {}

  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    ++looks;
    std::uint8_t byte = 0;
    if (::recv(sockets_[0], &byte, 1, MSG_DONTWAIT) != 1) return {};
    return {{.kind = Kind::kGoodbye, .data = {}}};
  }

  std::optional<int> Descriptor() const override { return sockets_[0]; }
  std::optional<int> ReadableIfAnythingHasCome() const override {
    return sockets_[0];
  }
  bool FarEndHasGone() const override { return false; }

  int looks = 0;

 private:
  std::array<int, 2> sockets_{};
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
