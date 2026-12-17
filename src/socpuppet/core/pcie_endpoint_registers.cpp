#include "socpuppet/core/pcie_endpoint_registers.h"

#include <array>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <vector>

namespace socpuppet {

namespace {

constexpr std::uint64_t kPage = 0x1000;

// Offsets in configuration space, and bits in the registers there.
constexpr std::size_t kVendorId = 0x00;
constexpr std::size_t kDeviceId = 0x02;
constexpr std::size_t kCommand = 0x04;
constexpr std::uint16_t kMemoryDecoding = 1U << 1U;
constexpr std::uint16_t kBusMastering = 1U << 2U;
constexpr std::size_t kStatus = 0x06;
constexpr std::uint16_t kReceivedMasterAbort = 1U << 13U;
constexpr std::size_t kRevisionAndClass = 0x08;
constexpr std::size_t kBar0 = 0x10;
constexpr std::uint64_t kBarKindBits = 0xF;
constexpr std::uint64_t k64BitMemoryBar = 0x4;

// The MSI-X capability: its identifier, and its registers by their offset
// from its start.
constexpr std::uint8_t kMsixIdentifier = 0x11;
constexpr std::size_t kMsixControl = 2;
constexpr std::uint16_t kMsixEveryVectorMasked = 1U << 14U;
constexpr std::uint16_t kMsixEnabled = 1U << 15U;
constexpr std::size_t kMsixTable = 4;
constexpr std::size_t kMsixPending = 8;
// How long it is without its header.
constexpr std::size_t kMsixRegisters = 10;

std::uint64_t RoundUpToAPage(std::uint64_t size) {
  return (size + kPage - 1) / kPage * kPage;
}

// Whether `length` bytes at `offset` are wholly inside a region.
bool Inside(std::uint64_t offset, std::size_t length, std::uint64_t start,
            std::uint64_t size) {
  return offset >= start && offset - start <= size &&
         length <= size - (offset - start);
}

}  // namespace

PcieEndpointRegisters::PcieEndpointRegisters(const Identity& identity,
                                             std::uint64_t function_size,
                                             std::size_t vectors)
    : function_size_(function_size),
      table_(vectors),
      table_offset_(RoundUpToAPage(function_size)),
      pending_offset_(table_offset_ + RoundUpToAPage(table_.Size())) {
  configuration_.Store(kVendorId, identity.vendor_id);
  configuration_.Store(kDeviceId, identity.device_id);
  // The class code is the three bytes above the revision.
  configuration_.Store(kRevisionAndClass, identity.class_code << 8U);
  // The host may switch memory decoding and bus mastering on and off.
  configuration_.LetTheHostWrite(
      kCommand, std::uint16_t{kMemoryDecoding | kBusMastering});
  // BAR0 is 64 bits wide, in two registers. Its low four bits say what
  // kind it is, and the host cannot change them: memory, 64-bit. Nor can
  // it change the address bits below the BAR's size, which stay zero.
  // Writing all ones and reading back therefore tells the host how big
  // the BAR is.
  // The size is a power of two with room for everything behind the BAR.
  const std::uint64_t bar0_size = std::bit_ceil(pending_offset_ + kPage);
  configuration_.Store(kBar0, std::uint64_t{k64BitMemoryBar});
  configuration_.LetTheHostWrite(kBar0, ~(bar0_size - 1));

  // The first capability is MSI-X.
  msix_ = AddCapability(kMsixIdentifier,
                        std::array<std::uint8_t, kMsixRegisters>{});
  // Its control register holds the table's size, counted from zero, and
  // two bits the host can write: on or off, and mask every vector.
  configuration_.Store(msix_ + kMsixControl,
                       static_cast<std::uint16_t>(vectors - 1));
  configuration_.LetTheHostWrite(
      msix_ + kMsixControl,
      std::uint16_t{kMsixEnabled | kMsixEveryVectorMasked});
  // And where the table and the pending bits are: behind BAR0 (the low
  // three bits, which are zero), at these offsets.
  configuration_.Store(msix_ + kMsixTable,
                       static_cast<std::uint32_t>(table_offset_));
  configuration_.Store(msix_ + kMsixPending,
                       static_cast<std::uint32_t>(pending_offset_));
}

std::size_t PcieEndpointRegisters::AddCapability(
    std::uint8_t identifier, std::span<const std::uint8_t> registers) {
  return configuration_.AddCapability(identifier, registers);
}

void PcieEndpointRegisters::ReadConfiguration(
    std::uint64_t offset, std::span<std::uint8_t> out) const {
  configuration_.Read(offset, out);
}

void PcieEndpointRegisters::WriteConfiguration(
    std::uint64_t offset, std::span<const std::uint8_t> in) {
  configuration_.Write(offset, in);
}

PcieEndpointRegisters::Landing PcieEndpointRegisters::Decode(
    std::uint64_t address, std::size_t length) const {
  if ((configuration_.Load<std::uint16_t>(kCommand) & kMemoryDecoding) == 0)
    return {};
  const std::uint64_t base =
      configuration_.Load<std::uint64_t>(kBar0) & ~kBarKindBits;
  if (address < base) return {};
  const std::uint64_t offset = address - base;
  if (Inside(offset, length, 0, function_size_)) {
    return {.owner = Owner::kFunction, .offset = offset};
  }
  if (Inside(offset, length, table_offset_, table_.Size())) {
    return {.owner = Owner::kTable, .offset = offset - table_offset_};
  }
  if (Inside(offset, length, pending_offset_, kPage)) {
    return {.owner = Owner::kPendingBits, .offset = offset - pending_offset_};
  }
  return {};
}

void PcieEndpointRegisters::ReadOwn(const Landing& landing,
                                    std::span<std::uint8_t> out) const {
  if (landing.owner == Owner::kTable) {
    table_.Read(landing.offset, out);
  } else {
    table_.ReadPendingBits(landing.offset, out);
  }
}

void PcieEndpointRegisters::WriteOwn(const Landing& landing,
                                     std::span<const std::uint8_t> in) {
  if (landing.owner == Owner::kTable) table_.Write(landing.offset, in);
}

bool PcieEndpointRegisters::IsBusMaster() const {
  return (configuration_.Load<std::uint16_t>(kCommand) & kBusMastering) != 0;
}

std::optional<PcieEndpointRegisters::Message> PcieEndpointRegisters::Raise(
    std::size_t vector) {
  if (!MsixIsOn()) return {};
  if (!CanSend(vector)) {
    table_.SetPending(vector, true);
    return {};
  }
  return table_.MessageOf(vector);
}

void PcieEndpointRegisters::NoteMasterAbort() {
  configuration_.Store(
      kStatus,
      static_cast<std::uint16_t>(configuration_.Load<std::uint16_t>(kStatus) |
                                 kReceivedMasterAbort));
}

std::vector<PcieEndpointRegisters::Message>
PcieEndpointRegisters::TakePending() {
  std::vector<Message> messages;
  if (!MsixIsOn()) return messages;
  for (std::size_t vector = 0; vector < table_.Vectors(); ++vector) {
    if (table_.IsPending(vector) && CanSend(vector)) {
      table_.SetPending(vector, false);
      messages.push_back(table_.MessageOf(vector));
    }
  }
  return messages;
}

bool PcieEndpointRegisters::MsixIsOn() const {
  return (configuration_.Load<std::uint16_t>(msix_ + kMsixControl) &
          kMsixEnabled) != 0;
}

bool PcieEndpointRegisters::CanSend(std::size_t vector) const {
  const bool every_vector_masked =
      (configuration_.Load<std::uint16_t>(msix_ + kMsixControl) &
       kMsixEveryVectorMasked) != 0;
  return IsBusMaster() && !every_vector_masked && !table_.IsMasked(vector);
}

}  // namespace socpuppet
