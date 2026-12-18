#ifndef TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_
#define TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_

#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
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

// Where a process bridge scene's sides run, and what joins the two ends of
// each of its bridges (tests/cpp/support/process_bridge_scene.h). A rig is
// made for one scene, with its sides and its bridges, and has:
//   bool Holds(const std::string& side)   whether this process builds it
//   bool WaitsForTheFarEnds()   whether this process, its scripts done,
//       goes on answering until each far end has closed its pipe
//   std::unique_ptr<socpuppet::ProcessBridgePipe> EndAt(near, far)
//       this process's end of the pipe between `near` and `far`, for the
//       end at `near`
// It is made before anything else of the scene, and so ends after it.

// 🎭 Every side in this one kernel, each bridge's two ends joined by an
// in-process pipe: the reference the other placements are held to.
class InOneKernel {
 public:
  InOneKernel(const std::vector<std::string>& /*sides*/,
              const std::vector<SceneBridge>& /*bridges*/) {}

  static bool Holds(const std::string& /*side*/) { return true; }

  // Every far end is here, and its scripts are done when this one's are.
  static bool WaitsForTheFarEnds() { return false; }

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
  ProcessEach(const std::vector<std::string>& sides,
              const std::vector<SceneBridge>& bridges) {
    if (std::optional<PlayedSide> played = ThisProcessesSide()) {
      a_copy_ = true;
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

  // A copy does, so as to answer the test's own process for as long as its
  // scripts go on; the test's own process does not, and its pipes close
  // when its scripts are done.
  bool WaitsForTheFarEnds() const { return a_copy_; }

  std::unique_ptr<socpuppet::ProcessBridgePipe> EndAt(
      const std::string& /*near*/, const std::string& far) {
    return std::make_unique<socpuppet::SocketPipe>(sockets_.at(far));
  }

 private:
  // A connected pair of local sockets, neither handed to a program this
  // process starts unless it says so.
  static std::pair<int, int> SocketPair() {
    int ends[2] = {-1, -1};
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, ends) != 0) {
      throw std::runtime_error(std::string("cannot make a socket pair: ") +
                               std::strerror(errno));
    }
    for (const int end : ends) ::fcntl(end, F_SETFD, FD_CLOEXEC);
    return {ends[0], ends[1]};
  }

  // Whether this process is a copy the test's own started.
  bool a_copy_ = false;
  std::string mine_;
  std::map<std::string, int> sockets_;
  std::vector<std::unique_ptr<SideProcess>> far_sides_;
};

#endif  // TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_
