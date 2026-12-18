#ifndef TESTS_CPP_SUPPORT_FAKE_VFIO_USER_DEVICE_H_
#define TESTS_CPP_SUPPORT_FAKE_VFIO_USER_DEVICE_H_

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <span>
#include <string>
#include <system_error>
#include <vector>

#include "socpuppet/core/vfio_user_device.h"

// One access of the guest's to the function's registers: a write carries
// its bytes, and a read has as many as it asks for, which hold what it read
// once it is served.
struct GuestAccess {
  std::uint64_t offset = 0;
  std::vector<std::uint8_t> data;
  bool is_write = false;
};

// 🎭 A QEMU guest as a VfioUserHost's tests stand it in: what a test sets
// up and looks at, in place of QEMU on the far end of the socket. The test
// keeps it, and the host is given a FakeVfioUserDevice that works on it.
struct FakeVfioUser {
  // The socket and the shape the host's device was opened with, and
  // whether it has been.
  bool opened = false;
  std::string socket;
  socpuppet::VfioUserShape opened_as;
  // The descriptor the device says the client has something on.
  int poll_fd = -1;
  // The guest's accesses that have come and are not yet served, and those
  // served, in the order they were.
  std::deque<GuestAccess> sent;
  std::vector<GuestAccess> served;
  // The guest's memory, from address 0, as the function's DMA reaches it.
  std::vector<std::uint8_t> memory = std::vector<std::uint8_t>(0x1000);
  // Whether the device refuses the function's DMA, as it does an address
  // the guest has not shared.
  bool refuses_dma = false;
  // The interrupt vectors sent to the guest, in the order they were sent.
  std::vector<unsigned> interrupts;
};

// A VfioUserDevice that works on a FakeVfioUser, for a test to hand a
// VfioUserHost.
class FakeVfioUserDevice : public socpuppet::VfioUserDevice {
 public:
  FakeVfioUserDevice(FakeVfioUser& guest, const std::string& socket,
                     const socpuppet::VfioUserShape& shape)
      : guest_(guest) {
    guest_.opened = true;
    guest_.socket = socket;
    guest_.opened_as = shape;
  }

  int PollFd() const override { return guest_.poll_fd; }

  bool Serve(const socpuppet::RegisterAccess& access) override {
    if (guest_.sent.empty()) return false;
    while (!guest_.sent.empty()) {
      GuestAccess each = guest_.sent.front();
      guest_.sent.pop_front();
      access(each.offset, each.data, each.is_write);
      guest_.served.push_back(each);
    }
    return true;
  }

  void Dma(std::uint64_t address, std::span<std::uint8_t> data,
           bool to_guest) override {
    if (guest_.refuses_dma) {
      throw std::system_error(std::make_error_code(std::errc::bad_address),
                              "DMA");
    }
    const auto there =
        guest_.memory.begin() + static_cast<std::ptrdiff_t>(address);
    if (to_guest) {
      std::ranges::copy(data, there);
    } else {
      std::copy_n(there, data.size(), data.begin());
    }
  }

  void Interrupt(unsigned vector) override {
    guest_.interrupts.push_back(vector);
  }

 private:
  FakeVfioUser& guest_;
};

#endif  // TESTS_CPP_SUPPORT_FAKE_VFIO_USER_DEVICE_H_
