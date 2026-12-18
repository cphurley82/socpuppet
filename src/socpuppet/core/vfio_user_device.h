#ifndef SOCPUPPET_CORE_VFIO_USER_DEVICE_H_
#define SOCPUPPET_CORE_VFIO_USER_DEVICE_H_

#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <string>

#include "socpuppet/core/pcie_endpoint_registers.h"

// 🐧 A PCI function served to a QEMU guest over a UNIX socket, by the
// vfio-user protocol, through libvfio-user
// (https://github.com/nutanix/libvfio-user).
//
// QEMU is the protocol's client: its `vfio-user-pci` device connects to the
// socket, asks what the function is, and from then on sends it the guest's
// configuration reads and writes, its accesses to the function's registers
// (BAR0), and the guest's memory, which the function's DMA reaches. The
// function's interrupts go back on eventfds QEMU hands over. libvfio-user
// plays the configuration space; everything else is passed to its owner.

namespace socpuppet {

// What the function is: who it says it is, which the guest's driver is
// picked by, how many bytes its register block takes (BAR0), and how many
// interrupt vectors it has, each an MSI-X vector.
struct VfioUserShape {
  PcieEndpointRegisters::Identity identity;
  std::uint64_t function_size = 0;
  std::uint16_t vectors = 0;
};

// An access the guest made to the function's registers: `data.size()`
// bytes at `offset` in BAR0, read into `data` or written from it. It is
// answered by the time the call returns.
using RegisterAccess = std::function<void(
    std::uint64_t offset, std::span<std::uint8_t> data, bool is_write)>;

// What a VfioUserHost needs of libvfio-user: the library in a run, a fake
// in the tests.
class VfioUserDevice {
 public:
  virtual ~VfioUserDevice() = default;

  // A descriptor that is readable when the client has something for the
  // device: a connection, or a message. It may change when a client
  // connects or goes, so it is asked again each time.
  virtual int PollFd() const = 0;

  // Serves what the client has sent, without waiting for more: each of
  // the guest's accesses to the function's registers is handed to
  // `access`, in the order it came. Returns whether there was anything to
  // serve. A client that goes is waited for again.
  virtual bool Serve(const RegisterAccess& access) = 0;

  // Copies between the guest's memory at `address`, an address the guest
  // gave the function, and `data`: into the guest's memory if `to_guest`,
  // out of it if not. Throws std::system_error if the address is not in
  // memory the guest has shared with the device.
  virtual void Dma(std::uint64_t address, std::span<std::uint8_t> data,
                   bool to_guest) = 0;

  // Sends the guest interrupt vector `vector`, as its MSI-X message. A
  // vector the guest's driver has not set up is not sent, as a disabled
  // vector's message is not on a real bus.
  virtual void Interrupt(unsigned vector) = 0;
};

// vfio_user_device.cpp, in a build with libvfio-user only.

// Serves a function in `shape` at the UNIX socket `socket`, which it makes,
// and waits for a client there without blocking. Throws std::system_error,
// naming the step, if libvfio-user refuses.
std::unique_ptr<VfioUserDevice> OpenVfioUserDevice(const std::string& socket,
                                                   const VfioUserShape& shape);

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_VFIO_USER_DEVICE_H_
