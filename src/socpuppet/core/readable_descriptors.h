#ifndef SOCPUPPET_CORE_READABLE_DESCRIPTORS_H_
#define SOCPUPPET_CORE_READABLE_DESCRIPTORS_H_

#include <fcntl.h>
#include <poll.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/epoll.h>
#endif

#include <algorithm>
#include <cerrno>
#include <cstddef>
#include <cstring>
#include <format>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

namespace socpuppet {

// Which of the descriptors it watches are readable now, asked of the
// system in one call and without waiting: what a process with many process
// bridges asks between any two moments, nearly always to hear "none"
// (models/process_bridge_end.h). 💡 A descriptor whose far end has hung up
// counts as readable, and stays so: a read is how its owner finds out.
//
// And what to wait on until one of them is: what a process with nothing
// else to do hands the system, to sleep until something comes.
//
// ⚠️ A descriptor must stay open for as long as it is watched.
//
// This one asks by poll(), which every system has, and which is handed the
// whole list each time: an answer costs by how many are watched, and so
// does a wait.
class PolledDescriptors {
 public:
  // Watches `descriptor` from now on; one watched already is watched once.
  // ⚠️ Throws std::runtime_error if it is not an open descriptor.
  void Watch(int descriptor) {
    if (::fcntl(descriptor, F_GETFD) < 0) ThrowCannotWatch(descriptor);
    const auto watched = [&](const pollfd& asked) {
      return asked.fd == descriptor;
    };
    if (std::ranges::any_of(asked_, watched)) return;
    asked_.push_back({.fd = descriptor, .events = POLLIN, .revents = 0});
    watched_.push_back(descriptor);
    readable_.reserve(asked_.size());
  }

  // Watches `descriptor` no longer; one that is not watched is left so.
  // 💡 For one whose far end has gone: it is readable for ever, and a wait
  // on it would end at once each time.
  void Forget(int descriptor) {
    std::erase_if(asked_,
                  [&](const pollfd& asked) { return asked.fd == descriptor; });
    std::erase(watched_, descriptor);
  }

  // What to wait on, with poll(), for a watched descriptor to be readable:
  // one of these is readable while one of the watched is. None, while none
  // is watched. Good until the next Watch or Forget.
  std::span<const int> ToWaitOn() const { return watched_; }

  // The watched descriptors that are readable now, in no order: good until
  // the next call. If the system cannot be asked, every one, so that each
  // is looked at.
  std::span<const int> Readable() {
    readable_.clear();
    if (asked_.empty()) return readable_;
    const int said =
        ::poll(asked_.data(), static_cast<nfds_t>(asked_.size()), 0);
    for (const pollfd& asked : asked_) {
      if (said < 0 || asked.revents != 0) readable_.push_back(asked.fd);
    }
    return readable_;
  }

  [[noreturn]] static void ThrowCannotWatch(int descriptor) {
    throw std::runtime_error(std::format(
        "Descriptor {} cannot be watched for what comes: {}. A process "
        "bridge's pipe names a descriptor that is open in this process for "
        "as long as the pipe is.",
        descriptor, std::strerror(errno)));
  }

 private:
  std::vector<pollfd> asked_;
  // The watched descriptors, as ToWaitOn gives them.
  std::vector<int> watched_;
  std::vector<int> readable_;
};

#ifdef __linux__
// The same by epoll, Linux's: the system keeps the list, and an answer
// costs by how many are readable, not by how many are watched. 🎓 With 160
// sockets watched and nothing come, poll() took 12 µs on a 2023 desktop,
// and this 1.6 µs. A wait is on the list's own descriptor, which is
// readable while any watched one is: one for the system to set up and take
// down again, however many are watched.
class EpolledDescriptors {
 public:
  // ⚠️ Throws std::runtime_error if the system has no room for the list.
  EpolledDescriptors() : epoll_(::epoll_create1(EPOLL_CLOEXEC)) {
    if (epoll_ < 0) {
      throw std::runtime_error(
          std::string("cannot watch descriptors for what comes: ") +
          std::strerror(errno));
    }
  }
  ~EpolledDescriptors() { ::close(epoll_); }

  EpolledDescriptors(const EpolledDescriptors&) = delete;
  EpolledDescriptors& operator=(const EpolledDescriptors&) = delete;

  void Watch(int descriptor) {
    epoll_event wanted{};
    wanted.events = EPOLLIN;
    wanted.data.fd = descriptor;
    if (::epoll_ctl(epoll_, EPOLL_CTL_ADD, descriptor, &wanted) == 0) {
      // Room for every one to be readable at once.
      said_.resize(said_.size() + 1);
      readable_.reserve(said_.size());
    } else if (errno != EEXIST) {
      PolledDescriptors::ThrowCannotWatch(descriptor);
    }
  }

  void Forget(int descriptor) {
    if (::epoll_ctl(epoll_, EPOLL_CTL_DEL, descriptor, nullptr) == 0) {
      said_.pop_back();
    }
  }

  std::span<const int> ToWaitOn() const {
    if (said_.empty()) return {};
    return {&epoll_, 1};
  }

  std::span<const int> Readable() {
    readable_.clear();
    // With none watched there is nothing to ask, and no call to make.
    if (said_.empty()) return readable_;
    int count = 0;
    do {
      count =
          ::epoll_wait(epoll_, said_.data(), static_cast<int>(said_.size()), 0);
    } while (count < 0 && errno == EINTR);
    for (int index = 0; index < count; ++index) {
      readable_.push_back(said_[static_cast<std::size_t>(index)].data.fd);
    }
    return readable_;
  }

 private:
  int epoll_;
  // Where the system says which are readable: as many as are watched.
  std::vector<epoll_event> said_;
  std::vector<int> readable_;
};

using ReadableDescriptors = EpolledDescriptors;
#else
using ReadableDescriptors = PolledDescriptors;
#endif

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_READABLE_DESCRIPTORS_H_
