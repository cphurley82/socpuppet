#ifndef TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_
#define TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_

#include <map>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "socpuppet/core/in_process_pipe.h"
#include "socpuppet/core/process_bridge_pipe.h"
#include "tests/cpp/support/process_bridge_scene.h"

// Where a process bridge scene's sides run, and what joins the two ends of
// each of its bridges (tests/cpp/support/process_bridge_scene.h). A rig is
// made for one scene, with its sides and its bridges, and has:
//   bool Holds(const std::string& side)   whether this process builds it
//   std::unique_ptr<socpuppet::ProcessBridgePipe> EndAt(near, far)   this
//   process's
//       end of the pipe between `near` and `far`, for the end at `near`
//   void Finish()   called once this process's run is over

// 🎭 Every side in this one kernel, each bridge's two ends joined by an
// in-process pipe: the reference the other placements are held to.
class InOneKernel {
 public:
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

  static void Finish() {}

 private:
  // The far ends of pipes whose near end has been made, by (near, far).
  std::map<std::pair<std::string, std::string>,
           std::unique_ptr<socpuppet::ProcessBridgePipe>>
      waiting_;
};

#endif  // TESTS_CPP_SUPPORT_PROCESS_BRIDGE_RIGS_H_
