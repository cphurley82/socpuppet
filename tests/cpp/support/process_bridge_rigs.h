#ifndef TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_
#define TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_

#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include "socpuppet/core/in_process_pipe.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "socpuppet/core/socket_pipe.h"
#include "tests/cpp/support/process_bridge_scene.h"
#include "tests/cpp/support/side_process.h"
#if SOCPUPPET_HAS_SILKIT
#include "socpuppet/core/silkit_pipe.h"
#include "tests/cpp/support/silkit_registry.h"
#endif

// Where a process bridge scene's sides run, and what joins the two ends of
// each of its bridges (tests/cpp/support/process_bridge_scene.h). A rig is
// made for one scene, with its sides and its bridges, and has:
//   bool Holds(const std::string& side)   whether this process builds it
//   std::unique_ptr<socpuppet::ProcessBridgePipe> EndAt(near, far)
//       this process's end of the pipe between `near` and `far`, for the
//       end at `near`
//   static constexpr bool kInStep         whether the scene runs in step
//                                          (models/run_in_step.h), or free
//   static constexpr std::uint32_t kCrossings
//       how many times a side crosses for the two sides' requests to be
//       sure to meet in flight
// It is made before anything else of the scene, and so ends after it.

// Running free, enough crossings that, over a socket, the sides' requests
// are sure to meet in flight: each side is asked while it waits for its
// own reply.
inline constexpr std::uint32_t kCrossingsToMeetInFlight = 10'000;

// 🎭 Every side in this one kernel, each bridge's two ends joined by an
// in-process pipe: the reference the other placements are held to.
class InOneKernel {
 public:
  static constexpr bool kInStep = false;
  static constexpr std::uint32_t kCrossings = kCrossingsToMeetInFlight;

  InOneKernel(const std::vector<std::string>& /*sides*/,
              const std::vector<SceneBridge>& /*bridges*/) {}

  static bool Holds(const std::string& /*side*/) { return true; }

  std::unique_ptr<socpuppet::ProcessBridgePipe> EndAt(const std::string& near,
                                                      const std::string& far) {
    auto other_end = waiting_.find({far, near});
    if (other_end != waiting_.end()) {
      std::unique_ptr<socpuppet::ProcessBridgePipe> end =
          std::move(other_end->second);
      waiting_.erase(other_end);
      return end;
    }
    auto [here, there] = socpuppet::InProcessPipe::Pair();
    waiting_[{near, far}] = std::move(there);
    return std::move(here);
  }

 private:
  // The far ends of pipes whose near end has been made, by (near, far).
  std::map<std::pair<std::string, std::string>,
           std::unique_ptr<socpuppet::ProcessBridgePipe>>
      waiting_;
};

// A process for each side, each bridge's two ends joined by a local
// socket. The test's own process plays the first side and starts a copy
// of the test for each of the others (tests/cpp/support/side_process.h),
// and once its own run is over it waits for each copy's test to pass.
class ProcessEach {
 public:
  static constexpr bool kInStep = false;
  static constexpr std::uint32_t kCrossings = kCrossingsToMeetInFlight;

  ProcessEach(const std::vector<std::string>& sides,
              const std::vector<SceneBridge>& bridges) {
    if (std::optional<PlayedSide> played = ThisProcessesSide()) {
      mine_ = played->side;
      sockets_ = played->sockets;
      return;
    }
    mine_ = sides.front();
    // Each side's sockets, by the side at the far end.
    std::map<std::string, std::map<std::string, int>> sockets;
    for (const SceneBridge& bridge : bridges) {
      const auto [one, other] = SocketPair();
      sockets[sides[bridge.one]][sides[bridge.other]] = one;
      sockets[sides[bridge.other]][sides[bridge.one]] = other;
    }
    sockets_ = sockets[mine_];
    for (const std::string& side : sides) {
      if (side == mine_) continue;
      far_sides_.push_back(std::make_unique<SideProcess>(side, sockets[side]));
      for (const auto& [far, socket] : sockets[side]) ::close(socket);
    }
  }

  ~ProcessEach() {
    // A far side still running when the test has failed here is killed.
    if (::testing::Test::HasFailure()) return;
    for (const auto& far_side : far_sides_) {
      EXPECT_TRUE(far_side->Passed())
          << "side " << far_side->Side()
          << " failed in its own process: its output is above";
    }
  }

  ProcessEach(const ProcessEach&) = delete;
  ProcessEach& operator=(const ProcessEach&) = delete;

  bool Holds(const std::string& side) const { return side == mine_; }

  std::unique_ptr<socpuppet::ProcessBridgePipe> EndAt(
      const std::string& /*near*/, const std::string& far) {
    return std::make_unique<socpuppet::SocketPipe>(sockets_.at(far));
  }

 private:
  // A connected pair of local sockets, neither handed to a program this
  // process starts unless it says so.
  static std::pair<int, int> SocketPair() {
    std::array<int, 2> ends{-1, -1};
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, ends.data()) != 0) {
      throw std::runtime_error(std::string("cannot make a socket pair: ") +
                               std::strerror(errno));
    }
    for (const int end : ends) ::fcntl(end, F_SETFD, FD_CLOEXEC);
    return {ends[0], ends[1]};
  }

  std::string mine_;
  std::map<std::string, int> sockets_;
  std::vector<std::unique_ptr<SideProcess>> far_sides_;
};

#if SOCPUPPET_HAS_SILKIT
// A process for each side, as ProcessEach, each bridge's two ends joined by
// a SIL Kit pipe (core/silkit_pipe.h). The test's own process runs a SIL Kit
// registry, joins the simulation first, and hands the copies the registry's
// address; each side is a participant named for it.
class OverSilKit {
 public:
  static constexpr bool kInStep = false;
  static constexpr std::uint32_t kCrossings = kCrossingsToMeetInFlight;

  OverSilKit(const std::vector<std::string>& sides,
             const std::vector<SceneBridge>& /*bridges*/) {
    if (std::optional<PlayedSide> played = ThisProcessesSide()) {
      mine_ = played->side;
      // NOLINTNEXTLINE(concurrency-mt-unsafe): read before any thread exists.
      participant_ = std::make_unique<socpuppet::SilKitParticipant>(
          mine_, std::getenv(kRegistryVariable));
      return;
    }
    mine_ = sides.front();
    registry_ = std::make_unique<SilKitRegistryHere>();
    // Joined before any far side is started, so that one that comes and
    // goes at once is seen to go.
    participant_ =
        std::make_unique<socpuppet::SilKitParticipant>(mine_, registry_->Uri());
    for (const std::string& side : sides) {
      if (side == mine_) continue;
      far_sides_.push_back(std::make_unique<SideProcess>(
          side, std::map<std::string, int>{},
          std::map<std::string, std::string>{
              {kRegistryVariable, registry_->Uri()},
          }));
    }
  }

  ~OverSilKit() {
    // A far side still running when the test has failed here is killed.
    if (::testing::Test::HasFailure()) return;
    for (const auto& far_side : far_sides_) {
      EXPECT_TRUE(far_side->Passed())
          << "side " << far_side->Side()
          << " failed in its own process: its output is above";
    }
  }

  OverSilKit(const OverSilKit&) = delete;
  OverSilKit& operator=(const OverSilKit&) = delete;

  bool Holds(const std::string& side) const { return side == mine_; }

  // The link is named for its two sides, in order, so both ends name it
  // the same.
  std::unique_ptr<socpuppet::ProcessBridgePipe> EndAt(const std::string& near,
                                                      const std::string& far) {
    return participant_->PipeTo(far, std::string(std::min(near, far))
                                         .append(".")
                                         .append(std::max(near, far)));
  }

 private:
  // Where a copy finds the registry's address.
  static constexpr const char* kRegistryVariable = "SOCPUPPET_SCENE_REGISTRY";

  std::string mine_;
  // In the order they end in: the far sides, then this participant, then
  // the registry.
  std::unique_ptr<SilKitRegistryHere> registry_;
  std::unique_ptr<socpuppet::SilKitParticipant> participant_;
  std::vector<std::unique_ptr<SideProcess>> far_sides_;
};
#endif

// The same placement, run in step: every side runs to the end of each step
// of SceneStep() before any goes past it. A far side that has not reached a
// step's end after `FarEndTimeoutMs` of the wall ends the run: by default
// the time a platform test may take, so that a side stuck in a step ends its
// test the same way.
template <typename Placement, int FarEndTimeoutMs = 60'000>
class InStep : public Placement {
 public:
  using Placement::Placement;
  static constexpr bool kInStep = true;
  static constexpr std::chrono::milliseconds kFarEndTimeout{FarEndTimeoutMs};
  // A crossing waits for its step's end, where the two sides' requests are
  // released together: they meet in flight on the first.
  static constexpr std::uint32_t kCrossings = 10;
};

#endif  // TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_
