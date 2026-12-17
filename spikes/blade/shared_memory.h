#ifndef SPIKES_BLADE_SHARED_MEMORY_H_
#define SPIKES_BLADE_SHARED_MEMORY_H_

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string>
#include <thread>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_target_socket.h>

// RAM in shared memory (milestone M40's spike): bytes that two processes
// map, so that one's RAM is the other's DMI. 🎓 POSIX shared memory is a
// file with no disk behind it (`shm_open`, in /dev/shm on Linux); each
// process maps it into its own address space, and a byte one writes is
// the byte the other reads.
namespace blade {

class SharedBytes {
 public:
  // Creates `name` of `size` bytes, zeroed, or, as the far end, waits for
  // the owner to have made it and maps it.
  SharedBytes(const std::string& name, std::size_t size, bool owner)
      : name_(name), size_(size), owner_(owner) {
    int fd = -1;
    if (owner) {
      ::shm_unlink(name.c_str());
      fd = ::shm_open(name.c_str(), O_CREAT | O_RDWR, 0600);
      if (fd < 0 || ::ftruncate(fd, static_cast<off_t>(size)) != 0) {
        throw std::runtime_error("cannot make shared memory " + name);
      }
    } else {
      for (int attempt = 0; attempt < 1000 && fd < 0; ++attempt) {
        fd = ::shm_open(name.c_str(), O_RDWR, 0600);
        struct stat status{};
        if (fd >= 0 && (::fstat(fd, &status) != 0 ||
                        static_cast<std::size_t>(status.st_size) < size)) {
          ::close(fd);
          fd = -1;
        }
        if (fd < 0) std::this_thread::sleep_for(std::chrono::milliseconds(10));
      }
      if (fd < 0) throw std::runtime_error("no shared memory " + name);
    }
    void* mapped =
        ::mmap(nullptr, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    ::close(fd);
    if (mapped == MAP_FAILED) throw std::runtime_error("cannot map " + name);
    bytes_ = static_cast<std::uint8_t*>(mapped);
  }
  ~SharedBytes() {
    ::munmap(bytes_, size_);
    if (owner_) ::shm_unlink(name_.c_str());
  }
  SharedBytes(const SharedBytes&) = delete;
  SharedBytes& operator=(const SharedBytes&) = delete;

  std::uint8_t* Bytes() { return bytes_; }
  std::size_t Size() const { return size_; }

 private:
  std::string name_;
  std::size_t size_;
  bool owner_;
  std::uint8_t* bytes_ = nullptr;
};

// socpuppet's Memory, with its bytes somewhere it is handed.
class SharedMemory : public sc_core::sc_module {
 public:
  tlm_utils::simple_target_socket<SharedMemory> socket{"socket"};

  SharedMemory(const sc_core::sc_module_name& name, SharedBytes& bytes)
      : sc_module(name), bytes_(bytes) {
    socket.register_b_transport(this, &SharedMemory::b_transport);
    socket.register_transport_dbg(this, &SharedMemory::transport_dbg);
    socket.register_get_direct_mem_ptr(this, &SharedMemory::get_direct_mem_ptr);
  }

 private:
  bool Access(tlm::tlm_generic_payload& transaction) {
    const std::uint64_t at = transaction.get_address();
    const std::uint32_t length = transaction.get_data_length();
    if (at > bytes_.Size() || length > bytes_.Size() - at) return false;
    if (transaction.is_read()) {
      std::memcpy(transaction.get_data_ptr(), bytes_.Bytes() + at, length);
    } else {
      std::memcpy(bytes_.Bytes() + at, transaction.get_data_ptr(), length);
    }
    return true;
  }
  void b_transport(tlm::tlm_generic_payload& transaction, sc_core::sc_time&) {
    transaction.set_response_status(Access(transaction)
                                        ? tlm::TLM_OK_RESPONSE
                                        : tlm::TLM_ADDRESS_ERROR_RESPONSE);
    transaction.set_dmi_allowed(true);
  }
  unsigned transport_dbg(tlm::tlm_generic_payload& transaction) {
    return Access(transaction) ? transaction.get_data_length() : 0;
  }
  bool get_direct_mem_ptr(tlm::tlm_generic_payload&, tlm::tlm_dmi& dmi) {
    dmi.set_dmi_ptr(bytes_.Bytes());
    dmi.set_start_address(0);
    dmi.set_end_address(bytes_.Size() - 1);
    dmi.allow_read_write();
    return true;
  }

  SharedBytes& bytes_;
};

}  // namespace blade

#endif  // SPIKES_BLADE_SHARED_MEMORY_H_
