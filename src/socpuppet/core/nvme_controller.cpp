#include "socpuppet/core/nvme_controller.h"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <format>
#include <iterator>
#include <limits>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <utility>
#include <vector>

#include "socpuppet/core/block_store.h"
#include "socpuppet/core/prp.h"
#include "spdk/nvme_spec.h"

namespace socpuppet {

namespace {

// There is one namespace, and namespaces are numbered from 1.
constexpr std::uint32_t kTheNamespace = 1;

// The block size as NVMe gives it, a power of two: 2 to the 9th is 512.
constexpr std::uint32_t kBlockSizeShift = 9;
static_assert(std::size_t{1} << kBlockSizeShift == BlockStore::kBlockSize);

// How long the host is told to wait for the controller to become ready, in
// units of 500 ms: the least a host can be told. 🎓 Linux reads 0 as no
// wait at all, and a real host reaches the model across a bridge, so it
// reads CSTS before the enable has had its answer.
constexpr std::uint8_t kReadyTimeout = 1;

// The bytes of one of SPDK's structures, which are laid out exactly as the
// specification says they are in a register block or in the host's memory.
// (That takes a little-endian machine to build on, as SPDK's structures do.)
template <typename Structure>
std::span<std::uint8_t> BytesOf(Structure& structure) {
  return {reinterpret_cast<std::uint8_t*>(&structure), sizeof structure};
}

// Whether an I/O queue may have this size, which the host gives counted
// from zero. A queue always keeps one slot empty, so that full and empty
// do not look alike, and a queue of one entry could hold nothing. There
// is no upper limit to check: the field's largest value is the largest
// size the controller says it takes (CAP.MQES).
bool IsAQueueSize(std::uint32_t size_from_zero) { return size_from_zero != 0; }

// Where in the host's memory `length` bytes of a command's data are.
std::vector<HostExtent> Extents(MemoryPort& host_memory,
                                const spdk_nvme_cmd& command,
                                std::size_t length) {
  return PrpExtents(command.dptr.prp.prp1, command.dptr.prp.prp2, length,
                    [&host_memory](std::uint64_t address) {
                      std::uint64_t entry = 0;
                      host_memory.Read(address, BytesOf(entry));
                      return entry;
                    });
}

}  // namespace

NvmeController::NvmeController(MemoryPort& host_memory, std::uint64_t blocks,
                               std::size_t vectors, std::uint64_t serial_number)
    : NvmeController(host_memory, std::make_unique<RamBlockStore>(blocks),
                     vectors, serial_number) {}

NvmeController::NvmeController(MemoryPort& host_memory,
                               std::unique_ptr<BlockStore> drive,
                               std::size_t vectors, std::uint64_t serial_number)
    : host_memory_(host_memory),
      vectors_(vectors),
      serial_number_(serial_number),
      drive_(std::move(drive)),
      queues_(host_memory) {}

bool NvmeController::ReadRegister(std::uint64_t offset,
                                  std::span<std::uint8_t> out) const {
  // There is nothing to start up, so the controller is ready as soon as it
  // is enabled, and no longer once it is not. Nor is there anything to
  // keep when the power goes: everything is in RAM, and goes with it. So a
  // shutdown is complete as soon as it is asked for.
  return registers_.Read(
      offset, out,
      {
          .ready_timeout = kReadyTimeout,
          .ready = registers_.Enabled(),
          .shutdown = registers_.Enabled() && registers_.ShutdownAsked()
                          ? NvmeHostRegisters::Shutdown::kComplete
                          : NvmeHostRegisters::Shutdown::kNone,
      });
}

bool NvmeController::WriteRegister(std::uint64_t offset,
                                   std::span<const std::uint8_t> in) {
  // The registers keep what the host told them through a reset, and
  // everything on the drive stays.
  return registers_.Write(offset, in, queues_).has_value();
}

bool NvmeController::CarryOutOne() {
  const std::optional<NvmeQueues::Command> fetched = queues_.Fetch();
  if (!fetched) return false;
  spdk_nvme_cmd command{};
  std::ranges::copy(fetched->bytes, BytesOf(command).begin());
  queues_.Post(*fetched, fetched->queue_id == 0 ? CarryOutAdmin(command)
                                                : CarryOutIo(command));
  return true;
}

NvmeController::Outcome NvmeController::CommandSpecific(std::uint8_t status) {
  return {.status = status, .status_type = SPDK_NVME_SCT_COMMAND_SPECIFIC};
}

NvmeController::Outcome NvmeController::SendToHost(
    const spdk_nvme_cmd& command, std::span<const std::uint8_t> data) {
  std::size_t sent = 0;
  for (const HostExtent& extent : Extents(host_memory_, command, data.size())) {
    if (!host_memory_.Write(extent.address,
                            data.subspan(sent, extent.length))) {
      return {.status = SPDK_NVME_SC_DATA_TRANSFER_ERROR};
    }
    sent += extent.length;
  }
  return {};
}

NvmeController::Outcome NvmeController::FetchFromHost(
    const spdk_nvme_cmd& command, std::span<std::uint8_t> data) {
  std::size_t fetched = 0;
  for (const HostExtent& extent : Extents(host_memory_, command, data.size())) {
    if (!host_memory_.Read(extent.address,
                           data.subspan(fetched, extent.length))) {
      return {.status = SPDK_NVME_SC_DATA_TRANSFER_ERROR};
    }
    fetched += extent.length;
  }
  return {};
}

NvmeController::Outcome NvmeController::CarryOutAdmin(
    const spdk_nvme_cmd& command) {
  switch (command.opc) {
    case SPDK_NVME_OPC_CREATE_IO_CQ:
      return CreateIoCompletionQueue(command);
    case SPDK_NVME_OPC_CREATE_IO_SQ:
      return CreateIoSubmissionQueue(command);
    case SPDK_NVME_OPC_IDENTIFY:
      return Identify(command);
    case SPDK_NVME_OPC_SET_FEATURES:
      return SetFeatures(command);
    default:
      return {.status = SPDK_NVME_SC_INVALID_OPCODE};
  }
}

// Create I/O Completion Queue: the host has set a ring aside in its memory
// and says where it is, how long, and which interrupt vector goes with it.
NvmeController::Outcome NvmeController::CreateIoCompletionQueue(
    const spdk_nvme_cmd& command) {
  const std::size_t queue_id = command.cdw10_bits.create_io_q.qid;
  // Queue 0 is the admin queue, which the host does not create, and a
  // queue that exists is not created again: the host deletes it first.
  if (queue_id == 0 || queue_id >= NvmeQueues::kQueues ||
      queues_.HasCompletionQueue(queue_id)) {
    return CommandSpecific(SPDK_NVME_SC_INVALID_QUEUE_IDENTIFIER);
  }
  if (!IsAQueueSize(command.cdw10_bits.create_io_q.qsize)) {
    return CommandSpecific(SPDK_NVME_SC_INVALID_QUEUE_SIZE);
  }
  // The host is told about this queue's completions on the vector it
  // names, which has to be one the function has a line for.
  if (command.cdw11_bits.create_io_cq.iv >= vectors_) {
    return CommandSpecific(SPDK_NVME_SC_INVALID_INTERRUPT_VECTOR);
  }
  queues_.CreateCompletionQueue(
      queue_id,
      {
          .base = command.dptr.prp.prp1,
          .last =
              static_cast<std::uint16_t>(command.cdw10_bits.create_io_q.qsize),
      },
      static_cast<std::uint16_t>(command.cdw11_bits.create_io_cq.iv));
  return {};
}

// Create I/O Submission Queue: the same for a ring of commands, and which
// completion queue their completions go to. That queue has to exist first,
// so a host creates the completion queue before the submission queue.
NvmeController::Outcome NvmeController::CreateIoSubmissionQueue(
    const spdk_nvme_cmd& command) {
  const std::size_t queue_id = command.cdw10_bits.create_io_q.qid;
  if (queue_id == 0 || queue_id >= NvmeQueues::kQueues ||
      queues_.HasSubmissionQueue(queue_id)) {
    return CommandSpecific(SPDK_NVME_SC_INVALID_QUEUE_IDENTIFIER);
  }
  if (!IsAQueueSize(command.cdw10_bits.create_io_q.qsize)) {
    return CommandSpecific(SPDK_NVME_SC_INVALID_QUEUE_SIZE);
  }
  const std::size_t completion_queue = command.cdw11_bits.create_io_sq.cqid;
  if (!queues_.HasCompletionQueue(completion_queue)) {
    return CommandSpecific(SPDK_NVME_SC_COMPLETION_QUEUE_INVALID);
  }
  queues_.CreateSubmissionQueue(queue_id,
                                {
                                    .base = command.dptr.prp.prp1,
                                    .last = static_cast<std::uint16_t>(
                                        command.cdw10_bits.create_io_q.qsize),
                                },
                                static_cast<std::uint16_t>(completion_queue));
  return {};
}

// Identify: the host asks what the controller is and what it holds, and
// gets a 4 KiB page of description back.
NvmeController::Outcome NvmeController::Identify(const spdk_nvme_cmd& command) {
  switch (command.cdw10_bits.identify.cns) {
    case SPDK_NVME_IDENTIFY_CTRLR: {
      spdk_nvme_ctrlr_data controller{};
      // The serial number is ASCII, padded with spaces. A 64-bit number
      // has no more than 20 digits, which is just room enough.
      static_assert(std::numeric_limits<std::uint64_t>::digits10 + 1 <=
                    sizeof controller.sn);
      const std::string serial_number =
          std::format("{:<{}}", serial_number_, sizeof controller.sn);
      std::ranges::copy(serial_number, std::begin(controller.sn));
      controller.nn = 1;
      return SendToHost(command, BytesOf(controller));
    }
    case SPDK_NVME_IDENTIFY_NS: {
      if (command.nsid != kTheNamespace) {
        return {.status = SPDK_NVME_SC_INVALID_NAMESPACE_OR_FORMAT};
      }
      spdk_nvme_ns_data name_space{};
      // Its size, and its capacity: every block of it can be written.
      name_space.nsze = drive_->Blocks();
      name_space.ncap = drive_->Blocks();
      // One block format, which is therefore the one in use.
      name_space.lbaf[0].lbads = kBlockSizeShift;
      return SendToHost(command, BytesOf(name_space));
    }
    case SPDK_NVME_IDENTIFY_ACTIVE_NS_LIST: {
      // The namespaces in use, in rising order, with a zero after the last.
      spdk_nvme_ns_list list{};
      list.ns_list[0] = 1;
      return SendToHost(command, BytesOf(list));
    }
    default:
      return {.status = SPDK_NVME_SC_INVALID_FIELD};
  }
}

// Set Features: the host changes a setting. The one setting every driver
// changes is how many I/O queues it would like.
NvmeController::Outcome NvmeController::SetFeatures(
    const spdk_nvme_cmd& command) {
  if (command.cdw10_bits.set_features.fid != SPDK_NVME_FEAT_NUMBER_OF_QUEUES) {
    return {.status = SPDK_NVME_SC_INVALID_FIELD};
  }
  // The answer is how many queues the controller has, whatever the host
  // asked for, and the host uses the smaller number. Both counts are from
  // zero: submission queues, then completion queues.
  spdk_nvme_feat_number_of_queues granted{};
  granted.bits.nsqr = NvmeQueues::kIoQueuePairs - 1U;
  granted.bits.ncqr = NvmeQueues::kIoQueuePairs - 1U;
  return {.result = granted.raw};
}

NvmeController::Outcome NvmeController::CarryOutIo(
    const spdk_nvme_cmd& command) {
  switch (command.opc) {
    case SPDK_NVME_OPC_FLUSH:
      // Everything written is already as safe as it gets: it is in RAM,
      // and there is no cache in front of that.
      return {};
    case SPDK_NVME_OPC_READ:
      return Read(command);
    case SPDK_NVME_OPC_WRITE:
      return Write(command);
    default:
      return {.status = SPDK_NVME_SC_INVALID_OPCODE};
  }
}

// Read: the host asks for blocks, and the controller writes them into the
// host's memory.
NvmeController::Outcome NvmeController::Read(const spdk_nvme_cmd& command) {
  if (command.nsid != kTheNamespace) {
    return {.status = SPDK_NVME_SC_INVALID_NAMESPACE_OR_FORMAT};
  }
  const std::optional<BlockRange> blocks = BlocksOf(command);
  if (!blocks) return {.status = SPDK_NVME_SC_LBA_OUT_OF_RANGE};
  std::vector<std::uint8_t> data(blocks->count << kBlockSizeShift);
  drive_->Read(blocks->first, data);
  return SendToHost(command, data);
}

// Write: the other way. The controller reads the blocks out of the host's
// memory and keeps them.
NvmeController::Outcome NvmeController::Write(const spdk_nvme_cmd& command) {
  if (command.nsid != kTheNamespace) {
    return {.status = SPDK_NVME_SC_INVALID_NAMESPACE_OR_FORMAT};
  }
  const std::optional<BlockRange> blocks = BlocksOf(command);
  if (!blocks) return {.status = SPDK_NVME_SC_LBA_OUT_OF_RANGE};
  std::vector<std::uint8_t> data(blocks->count << kBlockSizeShift);
  const Outcome fetched = FetchFromHost(command, data);
  // A write whose data did not all arrive changes nothing on the drive.
  if (fetched.status == SPDK_NVME_SC_SUCCESS) {
    drive_->Write(blocks->first, data);
  }
  return fetched;
}

std::optional<NvmeController::BlockRange> NvmeController::BlocksOf(
    const spdk_nvme_cmd& command) const {
  // The starting block (the LBA, logical block address) is 64 bits in
  // dwords 10 and 11. The number of blocks is the low half of dword 12,
  // counted from zero.
  const std::uint64_t first =
      std::uint64_t{command.cdw11} << 32U | command.cdw10;
  const std::uint64_t count = (command.cdw12 & 0xFFFFU) + std::uint64_t{1};
  // Checked in blocks, before anything is turned into bytes: a block
  // number can be large enough to wrap around as a byte offset.
  const std::uint64_t blocks = drive_->Blocks();
  if (first > blocks || count > blocks - first) return {};
  return BlockRange{.first = first, .count = count};
}

}  // namespace socpuppet
