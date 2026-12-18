#include "socpuppet/core/vfio_user_device.h"

#include <sys/mman.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <unistd.h>

#include <algorithm>
#include <bit>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <format>
#include <memory>
#include <span>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

extern "C" {
#include <libvfio-user.h>
#include <pci_caps/msix.h>
}

namespace socpuppet {

namespace {

// The BAR the MSI-X table and its pending bits are in, as a real function
// often has them, apart from its registers in BAR0. 🎓 QEMU plays the
// table itself, from what the guest writes to it, and sends the device's
// interrupts on as the table says: the device has to have the BAR, but
// never sees an access to the table.
constexpr int kMsixBar = VFU_PCI_DEV_BAR2_REGION_IDX;
constexpr std::uint64_t kPage = 0x1000;
// What the MSI-X table takes per vector, and its pending bits per 64.
constexpr std::uint64_t kTableEntrySize = 16;
constexpr std::uint64_t kVectorsPerPendingWord = 64;

std::uint64_t PagesFor(std::uint64_t bytes) {
  return (bytes + kPage - 1) / kPage * kPage;
}

// A BAR is a power of two in size, and here at least a page, so that the
// guest maps each on a page of its own.
std::uint64_t BarSizeFor(std::uint64_t bytes) {
  return std::bit_ceil(std::max(bytes, kPage));
}

[[noreturn]] void Refused(const std::string& step) {
  throw std::system_error(errno, std::generic_category(),
                          "libvfio-user refused to " + step);
}

void Check(ssize_t result, const std::string& step) {
  if (result < 0) Refused(step);
}

struct DestroyContext {
  void operator()(vfu_ctx_t* context) const { vfu_destroy_ctx(context); }
};

// A socket at a path, which goes with this: libvfio-user leaves it.
class SocketFile {
 public:
  explicit SocketFile(std::string path) : path_(std::move(path)) {
    // One left by a run before would be in the way of this one's.
    ::unlink(path_.c_str());
  }
  ~SocketFile() { ::unlink(path_.c_str()); }
  SocketFile(const SocketFile&) = delete;
  SocketFile& operator=(const SocketFile&) = delete;

  const char* Path() const { return path_.c_str(); }

 private:
  std::string path_;
};

class LibvfioUserDevice : public VfioUserDevice {
 public:
  LibvfioUserDevice(const std::string& socket, const VfioUserShape& shape)
      : socket_(socket),
        context_(vfu_create_ctx(VFU_TRANS_SOCK, socket_.Path(),
                                LIBVFIO_USER_FLAG_ATTACH_NB, this,
                                VFU_DEV_TYPE_PCI)) {
    if (context_ == nullptr) Refused("make a device at " + socket);
    vfu_ctx_t* context = context_.get();
    Check(vfu_pci_init(context, VFU_PCI_TYPE_CONVENTIONAL,
                       PCI_HEADER_TYPE_NORMAL, 0),
          "make a PCI function");
    const PcieEndpointRegisters::Identity& identity = shape.identity;
    vfu_pci_set_id(context, identity.vendor_id, identity.device_id,
                   identity.vendor_id, identity.device_id);
    vfu_pci_set_class(context, (identity.class_code >> 16) & 0xFF,
                      (identity.class_code >> 8) & 0xFF,
                      identity.class_code & 0xFF);
    Check(vfu_setup_region(context, VFU_PCI_DEV_BAR0_REGION_IDX,
                           BarSizeFor(shape.function_size), &Bar0Access,
                           VFU_REGION_FLAG_RW | VFU_REGION_FLAG_MEM, nullptr, 0,
                           -1, 0),
          "give the function its registers, in BAR0");
    SetUpMsix(shape.vectors);
    Check(vfu_setup_device_dma(context, LIBVFIO_USER_MAX_DMA_REGIONS, &Shared,
                               &Unshared),
          "take the guest's memory");
    Check(vfu_realize_ctx(context), "realize the function");
  }

  LibvfioUserDevice(const LibvfioUserDevice&) = delete;
  LibvfioUserDevice& operator=(const LibvfioUserDevice&) = delete;

  int PollFd() const override { return vfu_get_poll_fd(context_.get()); }

  bool Serve(const RegisterAccess& access) override {
    if (!attached_) {
      if (vfu_attach_ctx(context_.get()) == 0) {
        attached_ = true;
        return true;
      }
      if (errno == EAGAIN || errno == EWOULDBLOCK) return false;
      Refused("take a client");
    }
    access_ = &access;
    const int served = vfu_run_ctx(context_.get());
    access_ = nullptr;
    if (served >= 0) return served > 0;
    // 💡 A client that goes, as QEMU does when the guest powers off, is
    // let go of by libvfio-user, and the next one is waited for.
    if (errno == ENOTCONN) {
      attached_ = false;
      return true;
    }
    Refused("serve the client");
  }

  void Dma(std::uint64_t address, std::span<std::uint8_t> data,
           bool to_guest) override {
    const int protection = to_guest ? PROT_WRITE : PROT_READ;
    const auto at = reinterpret_cast<vfu_dma_addr_t>(address);
    // The run may cross from one piece of memory the guest shared to the
    // next, and libvfio-user says how many pieces it takes: a piece of the
    // list for each, which libvfio-user fills in when there is room for
    // them all.
    std::size_t pieces = 1;
    std::vector<std::byte> list(dma_sg_size());
    auto* sgl = reinterpret_cast<dma_sg_t*>(list.data());
    int found = vfu_addr_to_sgl(context_.get(), at, data.size(), sgl, pieces,
                                protection);
    if (found < -1) {
      pieces = static_cast<std::size_t>(-found - 1);
      list.resize(dma_sg_size() * pieces);
      sgl = reinterpret_cast<dma_sg_t*>(list.data());
      found = vfu_addr_to_sgl(context_.get(), at, data.size(), sgl, pieces,
                              protection);
    }
    if (found < 0) {
      Refused("find the guest's memory at " + std::format("{:#x}", address));
    }
    std::vector<iovec> mapped(pieces);
    if (vfu_sgl_get(context_.get(), sgl, mapped.data(), pieces, 0) != 0) {
      Refused("reach the guest's memory at " + std::format("{:#x}", address) +
              ", which the guest has not shared by a descriptor");
    }
    for (const iovec& piece : mapped) {
      auto* there = static_cast<std::uint8_t*>(piece.iov_base);
      const std::size_t length = std::min(piece.iov_len, data.size());
      if (to_guest) {
        std::memcpy(there, data.data(), length);
      } else {
        std::memcpy(data.data(), there, length);
      }
      data = data.subspan(length);
    }
    vfu_sgl_put(context_.get(), sgl, mapped.data(), pieces);
  }

  void Interrupt(unsigned vector) override {
    // ENOENT: the guest's driver has given this vector no eventfd.
    if (vfu_irq_trigger(context_.get(), vector) < 0 && errno != ENOENT) {
      Refused("send vector " + std::to_string(vector));
    }
  }

 private:
  void SetUpMsix(std::uint16_t vectors) {
    const std::uint64_t table = PagesFor(vectors * kTableEntrySize);
    const std::uint64_t pending = PagesFor(
        (vectors + kVectorsPerPendingWord - 1) / kVectorsPerPendingWord * 8);
    Check(
        vfu_setup_region(context_.get(), kMsixBar, BarSizeFor(table + pending),
                         &MsixAccess, VFU_REGION_FLAG_RW | VFU_REGION_FLAG_MEM,
                         nullptr, 0, -1, 0),
        "make the MSI-X table's BAR");
    msixcap capability{};
    capability.hdr.id = PCI_CAP_ID_MSIX;
    // Fields of 11 and 29 bits: the table's size less one, and where the
    // pending bits start, in 8-byte steps.
    capability.mxc.ts = (vectors - 1U) & 0x7FFU;
    capability.mtab.tbir = kMsixBar;
    capability.mtab.to = 0;
    capability.mpba.pbir = kMsixBar;
    capability.mpba.pbao =
        static_cast<std::uint32_t>(table >> 3) & 0x1FFF'FFFFU;
    Check(vfu_pci_add_capability(context_.get(), 0, 0, &capability),
          "give the function MSI-X");
    Check(vfu_setup_device_nr_irqs(context_.get(), VFU_DEV_MSIX_IRQ, vectors),
          "give the function its vectors");
  }

  static ssize_t Bar0Access(vfu_ctx_t* context, char* buffer, std::size_t count,
                            loff_t offset, bool is_write) {
    auto* self = static_cast<LibvfioUserDevice*>(vfu_get_private(context));
    (*self->access_)(static_cast<std::uint64_t>(offset),
                     {reinterpret_cast<std::uint8_t*>(buffer), count},
                     is_write);
    return static_cast<ssize_t>(count);
  }

  // The MSI-X table and its pending bits, which QEMU plays itself: what
  // reaches the device reads as zero and writes nothing.
  static ssize_t MsixAccess(vfu_ctx_t*, char* buffer, std::size_t count, loff_t,
                            bool is_write) {
    if (!is_write) std::memset(buffer, 0, count);
    return static_cast<ssize_t>(count);
  }

  // The guest's memory comes and goes as the client says, and libvfio-user
  // keeps what is where: the device has nothing to do but be told.
  static void Shared(vfu_ctx_t*, vfu_dma_info_t*) {}
  static void Unshared(vfu_ctx_t*, vfu_dma_info_t*) {}

  // The socket goes after the device that listens on it.
  SocketFile socket_;
  std::unique_ptr<vfu_ctx_t, DestroyContext> context_;
  bool attached_ = false;
  // What a guest's access to BAR0 is handed to, while Serve serves.
  const RegisterAccess* access_ = nullptr;
};

}  // namespace

std::unique_ptr<VfioUserDevice> OpenVfioUserDevice(const std::string& socket,
                                                   const VfioUserShape& shape) {
  return std::make_unique<LibvfioUserDevice>(socket, shape);
}

}  // namespace socpuppet
