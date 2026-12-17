#ifndef SPIKES_BLADE_WIRE_H_
#define SPIKES_BLADE_WIRE_H_

#include <chrono>
#include <cstdint>
#include <functional>
#include <span>
#include <utility>
#include <vector>

// What the process bridge's two ends say to each other, and the wire that
// carries it between two processes (milestone M40's spike).
//
// 🎓 The bridge is a connection between two TLM ports whose ends are in
// two processes, each with a SystemC kernel of its own. A wire is what
// carries its messages: a socket of our own, or SIL Kit. Everything the
// bridge does is the same over either.
namespace blade {

// What a message is.
enum class Kind : std::uint8_t {
  // A transaction from the far end's initiator, to be made here.
  kRequest = 1,
  // The same, as a debugger's access: no time, no side effects.
  kDebugRequest = 2,
  // The answer to a request, with the data a read returned.
  kReply = 3,
  // In step: the sender has finished a step and sent every request of it
  // (status 0), or every reply to the requests it was sent (status 1).
  kMark = 4,
  // The far end's own work is done; it answers until this end's is too.
  // With status 1, from the wire: the far end has gone.
  kBye = 5,
};

// Every message starts with this, then `length` bytes of data: a write's
// bytes in a request, a read's in a reply.
struct Header {
  Kind kind = Kind::kRequest;
  // TLM's command: 0 read, 1 write.
  std::uint8_t command = 0;
  // In a reply, TLM's response status. In a mark, which phase it ends.
  std::int8_t status = 0;
  std::uint8_t unused = 0;
  std::uint32_t length = 0;
  // Which request a reply answers; in a mark, which step it ends.
  std::uint64_t id = 0;
  std::uint64_t address = 0;
};
static_assert(sizeof(Header) == 24);

// How many bytes of data follow a header: a write's in a request, a
// read's in a reply, none in anything else.
inline std::uint32_t DataLength(const Header& header) {
  const bool request =
      header.kind == Kind::kRequest || header.kind == Kind::kDebugRequest;
  if (request) return header.command == 1 ? header.length : 0;
  return header.kind == Kind::kReply ? header.length : 0;
}

struct Message {
  Header header;
  std::vector<std::uint8_t> data;
  // When this process's wire thread had it whole: for the bridge's
  // account of where a crossing's time goes.
  std::chrono::steady_clock::time_point arrived{};
  // In step: the far end's step it was sent in, counted from the marks
  // that came before it. Kept here, never sent.
  std::uint64_t step = 0;
};

// Carries messages between this process and one other, in order.
class Wire {
 public:
  using Deliver = std::function<void(Message)>;

  virtual ~Wire() = default;

  // Sends a message. May be called from any thread; each call's message
  // arrives whole and in the order the calls were made.
  virtual void Send(const Header& header,
                    std::span<const std::uint8_t> data) = 0;

  // Says who to hand each message that arrives to. It is called on a
  // thread of the wire's own, never on SystemC's, one message at a time
  // and in order. Set it before the first message can arrive.
  // A wire with no thread of its own calls it from ReadWhatHasCome.
  void OnMessage(Deliver deliver) { deliver_ = std::move(deliver); }

  // 🧵 One thread a process: a wire with no thread of its own is read by
  // whoever waits, through these two. The descriptor `poll()` can sleep
  // on, or -1 for a wire that a thread of its own reads.
  virtual int Descriptor() const { return -1; }
  // Reads what has come without waiting, and hands on every message that
  // is now whole. On the thread that calls it.
  virtual void ReadWhatHasCome() {}

 protected:
  void Delivered(Message message) { deliver_(std::move(message)); }

 private:
  Deliver deliver_;
};

}  // namespace blade

#endif  // SPIKES_BLADE_WIRE_H_
