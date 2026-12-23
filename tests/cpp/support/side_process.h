#ifndef TESTS_CPP_SUPPORT_SIDE_PROCESS_H_
#define TESTS_CPP_SUPPORT_SIDE_PROCESS_H_

#include <signal.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include <spawn.h>
#ifdef __APPLE__
#include <crt_externs.h>
#include <mach-o/dyld.h>
#else
#include <sys/prctl.h>

#include <linux/limits.h>
#endif

#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <map>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

// A side of a process bridge scene played by a process of its own: a copy
// of the test binary that runs only the test that is running here, told
// which side it plays and handed its ends of the sockets between the sides.
//
// 💡 Started with posix_spawn, never fork(): the copy starts from nothing,
// with no SystemC kernel and no thread of this process's in it.

// Where the copy finds which side it plays, and its sockets.
inline constexpr const char* kSideVariable = "SOCPUPPET_SCENE_SIDE";
inline constexpr const char* kSocketsVariable = "SOCPUPPET_SCENE_SOCKETS";

// The side this process plays and its sockets, each by the side at its far
// end; nothing in the test's own process.
struct PlayedSide {
  std::string side;
  std::map<std::string, int> sockets;
};

inline std::optional<PlayedSide> ThisProcessesSide() {
  // NOLINTNEXTLINE(concurrency-mt-unsafe): read before any thread exists.
  const char* side = std::getenv(kSideVariable);
  if (side == nullptr) return std::nullopt;
  PlayedSide played{.side = side, .sockets = {}};
  // NOLINTNEXTLINE(concurrency-mt-unsafe): read before any thread exists.
  const char* handed = std::getenv(kSocketsVariable);
  if (handed == nullptr) {
    throw std::runtime_error(std::string("This process plays the side ") +
                             side + ", and " + kSocketsVariable +
                             " does not say which sockets are its: both are "
                             "set by the test that starts it.");
  }
  std::istringstream sockets(handed);
  for (std::string each; std::getline(sockets, each, ',');) {
    const std::size_t equals = each.find('=');
    played.sockets[each.substr(0, equals)] = std::stoi(each.substr(equals + 1));
  }
#ifndef __APPLE__
  // Ends with the test's own process, however that ends. 🚧 A Mac has no
  // such call: there a side whose test's process is killed runs on, until
  // a bridge notices its far end going away.
  ::prctl(PR_SET_PDEATHSIG, SIGKILL);
#endif
  return played;
}

class SideProcess {
 public:
  // Starts the copy that plays `side`, giving it `sockets`, this process's
  // descriptors for its ends, each by the side at the far end, and
  // `extra` variables in its environment besides this process's, by name.
  SideProcess(const std::string& side,
              const std::map<std::string, int>& sockets,
              const std::map<std::string, std::string>& extra = {})
      : side_(side) {
    const ::testing::TestInfo& test =
        *::testing::UnitTest::GetInstance()->current_test_info();
    const std::string program = ThisProgram();
    const std::string filter = std::string("--gtest_filter=") +
                               test.test_suite_name() + "." + test.name();
    posix_spawn_file_actions_t actions;
    ::posix_spawn_file_actions_init(&actions);
    std::string handed;
    int descriptor = kFirstDescriptor;
    for (const auto& [far, socket] : sockets) {
      ::posix_spawn_file_actions_adddup2(&actions, socket, descriptor);
      handed += (handed.empty() ? "" : ",") + far + "=" +
                std::to_string(descriptor++);
    }
    std::vector<std::string> environment;
    for (char** each = Environment(); *each != nullptr; ++each) {
      environment.emplace_back(*each);
    }
    environment.push_back(std::string(kSideVariable) + "=" + side);
    environment.push_back(std::string(kSocketsVariable) + "=" + handed);
    for (const auto& [name, value] : extra) {
      environment.push_back(std::string(name).append("=").append(value));
    }
    std::vector<char*> arguments{
        const_cast<char*>(program.c_str()),
        const_cast<char*>(filter.c_str()),
        nullptr,
    };
    std::vector<char*> variables;
    variables.reserve(environment.size() + 1);
    for (std::string& each : environment) variables.push_back(each.data());
    variables.push_back(nullptr);
    const int failed = ::posix_spawn(&id_, program.c_str(), &actions, nullptr,
                                     arguments.data(), variables.data());
    ::posix_spawn_file_actions_destroy(&actions);
    if (failed != 0) {
      throw std::runtime_error("cannot start " + program + " to play side " +
                               side + ": " + std::strerror(failed));
    }
  }

  // A copy still running is killed: a test that failed here does not wait
  // for its far sides.
  ~SideProcess() {
    if (ended_) return;
    ::kill(id_, SIGKILL);
    ::waitpid(id_, nullptr, 0);
  }

  SideProcess(const SideProcess&) = delete;
  SideProcess& operator=(const SideProcess&) = delete;

  // Waits for the copy to end. Whether its test passed.
  bool Passed() {
    int status = 0;
    ::waitpid(id_, &status, 0);
    ended_ = true;
    return WIFEXITED(status) && WEXITSTATUS(status) == 0;
  }

  const std::string& Side() const { return side_; }

 private:
  // Where a copy's sockets are put, one after another. ⚠️ The copies are
  // made in order, so this must be past every descriptor this process has
  // open: a socket of its own numbered here could be written over before it
  // is copied. A test opens a few, and the first are low.
  static constexpr int kFirstDescriptor = 100;

  // This process's environment variables, as "name=value".
  static char** Environment() {
#ifdef __APPLE__
    return *::_NSGetEnviron();
#else
    return environ;
#endif
  }

  static std::string ThisProgram() {
#ifdef __APPLE__
    std::uint32_t size = 0;
    ::_NSGetExecutablePath(nullptr, &size);
    std::string path(size, '\0');
    ::_NSGetExecutablePath(path.data(), &size);
    path.resize(std::strlen(path.c_str()));
    return path;
#else
    std::string path(PATH_MAX, '\0');
    const ssize_t length =
        ::readlink("/proc/self/exe", path.data(), path.size());
    path.resize(static_cast<std::size_t>(length));
    return path;
#endif
  }

  std::string side_;
  pid_t id_ = 0;
  bool ended_ = false;
};

#endif  // TESTS_CPP_SUPPORT_SIDE_PROCESS_H_
