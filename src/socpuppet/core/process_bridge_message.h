#ifndef SOCPUPPET_CORE_PROCESS_BRIDGE_MESSAGE_H_
#define SOCPUPPET_CORE_PROCESS_BRIDGE_MESSAGE_H_

#include <cstdint>
#include <vector>

namespace socpuppet {

// The most bytes one transaction across a process bridge may read or write.
// An end refuses a transaction for more, its own or its far end's, and a
// frame reader refuses a frame that says more data follows.
inline constexpr std::uint32_t kLargestProcessBridgeTransaction = 1U << 20U;

// The most bytes a request's extensions may take.
inline constexpr std::uint32_t kLargestProcessBridgeExtensions = 4096;

// What the two ends of a process bridge say to each other through their
// pipe (core/process_bridge_pipe.h).
struct ProcessBridgeMessage {
  enum class Kind {
    // A transaction from the far end, to be made here.
    kRequest,
    // The answer to a request.
    kReply,
    // The far end will make no more requests: its own work is done.
    kGoodbye,
    // One of the far end's wires has changed: `address` is which, and
    // `data` its level, one byte, 1 or 0.
    kWire,
    // In step, the far end has reached a mark: `id` is how many it has
    // sent, this one counted (models/run_in_step.h).
    kMark,
  };
  enum class Command { kRead, kWrite };

  Kind kind = Kind::kRequest;
  // A request's: what to do, and where and how many bytes.
  Command command = Command::kRead;
  std::uint64_t address = 0;
  std::uint32_t length = 0;
  // A reply's: TLM's response status, as its number.
  std::int8_t status = 0;
  // A request's number; in a reply, the number of the request it answers;
  // in a mark, its count.
  std::uint64_t id = 0;
  // Whether a request is a debugger's (debug transport: no simulated time,
  // no side effects), or a reply is to one. The reply to one says in its
  // `length` how many bytes the far target gave.
  bool debug = false;
  // A write request's bytes, or a read reply's. 💡 The `= {}` of this and
  // of `extensions` is what lets a designated initializer leave them out:
  // without it the compilers warn of a missing field, so it is not redundant.
  // NOLINTNEXTLINE(readability-redundant-member-init)
  std::vector<std::uint8_t> data = {};
  // A request's: what its transaction carries beyond address and bytes, as
  // the link the bridge stands in for writes it
  // (models/process_bridge_extensions.h). The bridge's core does not read
  // them.
  // NOLINTNEXTLINE(readability-redundant-member-init)
  std::vector<std::uint8_t> extensions = {};

  bool operator==(const ProcessBridgeMessage&) const = default;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_PROCESS_BRIDGE_MESSAGE_H_
