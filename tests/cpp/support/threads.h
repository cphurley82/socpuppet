#ifndef TESTS_CPP_SUPPORT_THREADS_H_
#define TESTS_CPP_SUPPORT_THREADS_H_

#ifdef __APPLE__
#include <mach/mach.h>
#else
#include <dirent.h>
#endif

#include <cerrno>
#include <cstddef>
#include <cstring>
#include <stdexcept>
#include <string>

// How many threads this process has now. ⚠️ A SystemC built to run its
// processes on threads of their own (SC_USE_PTHREADS) has one for each.
inline std::size_t ThreadsOfThisProcess() {
#ifdef __APPLE__
  thread_act_array_t threads = nullptr;
  mach_msg_type_number_t count = 0;
  ::task_threads(::mach_task_self(), &threads, &count);
  for (mach_msg_type_number_t i = 0; i < count; ++i) {
    ::mach_port_deallocate(::mach_task_self(), threads[i]);
  }
  ::vm_deallocate(::mach_task_self(), reinterpret_cast<vm_address_t>(threads),
                  sizeof(*threads) * count);
  return count;
#else
  // One directory a thread, beside "." and "..".
  std::size_t count = 0;
  DIR* tasks = ::opendir("/proc/self/task");
  if (tasks == nullptr) {
    throw std::runtime_error(
        std::string("cannot count this process's threads: /proc/self/task "
                    "cannot be opened: ") +
        std::strerror(errno));
  }
  while (const dirent* entry = ::readdir(tasks)) {
    if (std::strcmp(entry->d_name, ".") != 0 &&
        std::strcmp(entry->d_name, "..") != 0) {
      ++count;
    }
  }
  ::closedir(tasks);
  return count;
#endif
}

#endif  // TESTS_CPP_SUPPORT_THREADS_H_
