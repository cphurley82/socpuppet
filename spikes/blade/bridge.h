#ifndef SPIKES_BLADE_BRIDGE_H_
#define SPIKES_BLADE_BRIDGE_H_

#include <poll.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <deque>
#include <map>
#include <mutex>
#include <optional>
#include <span>
#include <thread>
#include <utility>
#include <vector>

#include <systemc>
#include <tlm>
#include <tlm_utils/simple_initiator_socket.h>
#include <tlm_utils/simple_target_socket.h>

#include "spikes/blade/wire.h"

// One end of the process bridge (milestone M40's spike): a TLM target
// socket whose transactions are made in another process, and a TLM
// initiator socket through which that process's transactions are made
// here. Two ends, one in each process, joined by a wire, are one
// connection in each direction.
//
// 🎓 A CPU's access is a function call, `b_transport`, that returns with
// the answer. Across processes the answer comes back as a message, so the
// call has to wait for it, and while it waits the far end may ask this
// process for something too: the host reads a device's register just as
// the device writes into the host's memory. So a waiting end keeps
// answering, one way or the other:
//
// - In the kernel: the calling SystemC thread waits on an event. When
//   free-running, the kernel is suspended meanwhile (`sc_suspend_all`:
//   its clock stands still) but keeps running delta cycles, and the far
//   end's requests are answered by a thread of this end's own. A channel
//   attached as suspending keeps the kernel waiting for the wire's thread
//   (`async_request_update`) rather than ending the run.
// - On the stack: the caller spins where it is and answers the far end's
//   requests itself, nested inside its own call. For a caller that may
//   not wait, such as a method process.
namespace blade {

enum class Waiting { kInTheKernel, kOnTheStack };

// How the two processes' clocks are kept: not at all, or in step, a step
// at a time, with what crossed during a step answered at its end.
enum class Pace { kFree, kInStep };

// RAM that both processes map (shared memory): where it is in the
// address space of this end's `in` socket, and where this process mapped
// it. An access there is made here, and DMI to it is given out, so it
// never crosses the wire.
struct SharedWindow {
  std::uint64_t base = 0;
  std::uint64_t size = 0;
  std::uint8_t* bytes = nullptr;
};

// What a loop outside the kernel waits on, for every bridge of the
// process at once: rung whenever any of them has something.
//
// 🧵 With one thread a process, no wire has a thread of its own to ring
// it: the wires are handed to the bell (Read), and whoever looks at the
// bell reads them first (Poll), and whoever waits on it sleeps in
// `poll()` on their sockets, which the system wakes when bytes come.
struct WallBell {
  std::mutex mutex;
  std::condition_variable rung;
  std::atomic<std::uint64_t> rings = 0;
  std::vector<Wire*> polled;

  void Ring() {
    {
      const std::lock_guard lock(mutex);
      ++rings;
    }
    rung.notify_all();
  }
  // A wire no thread reads: the bell reads it.
  void Read(Wire& wire) { polled.push_back(&wire); }
  bool Polls() const { return !polled.empty(); }
  // Reads every wire no thread reads; nothing without them.
  void Poll() {
    for (Wire* wire : polled) wire->ReadWhatHasCome();
  }
  // Cheap enough to spin on.
  std::uint64_t Rings() {
    Poll();
    return rings.load();
  }
  // Waits for a ring after `seen`, for up to `longest`; returns the count.
  std::uint64_t WaitAfter(std::uint64_t seen,
                          std::chrono::nanoseconds longest) {
    if (Polls()) return SleepInPollAfter(seen, longest);
    std::unique_lock lock(mutex);
    rung.wait_for(lock, longest, [&] { return rings != seen; });
    return rings;
  }

 private:
  std::uint64_t SleepInPollAfter(std::uint64_t seen,
                                 std::chrono::nanoseconds longest) {
    const auto until = std::chrono::steady_clock::now() + longest;
    std::vector<pollfd> sockets;
    for (Wire* wire : polled) {
      sockets.push_back(
          {.fd = wire->Descriptor(), .events = POLLIN, .revents = 0});
    }
    for (;;) {
      Poll();
      if (rings != seen) return rings;
      const auto left = until - std::chrono::steady_clock::now();
      if (left <= std::chrono::nanoseconds::zero()) return rings;
      const auto ns =
          std::chrono::duration_cast<std::chrono::nanoseconds>(left).count();
      const timespec timeout{.tv_sec = ns / 1'000'000'000,
                             .tv_nsec = ns % 1'000'000'000};
      ::ppoll(sockets.data(), sockets.size(), &timeout, nullptr);
    }
  }
};

inline WallBell& TheWallBell() {
  static WallBell bell;
  return bell;
}

// The kernel's door to the wire's thread: a ring from that thread, by
// `async_request_update`, notifies `rung` in the kernel's next update.
// Attached as suspending, it keeps a kernel with nothing scheduled
// waiting for a ring rather than ending the run.
class Doorbell : public sc_core::sc_prim_channel {
 public:
  explicit Doorbell(sc_core::sc_event& rung)
      : sc_prim_channel(sc_core::sc_gen_unique_name("doorbell")), rung_(rung) {}
  // Any thread.
  void Ring() {
    std::uint64_t expected = 0;
    rung_at_ns_.compare_exchange_strong(expected, NowNs());
    async_request_update();
  }
  // How long rings waited for the kernel's update phase, in all, and the
  // longest; and how many updates there were.
  std::uint64_t WaitedForUpdateNs() const { return waited_for_update_ns_; }
  std::uint64_t LongestWaitForUpdateNs() const { return longest_ns_; }
  std::uint64_t Updates() const { return updates_; }
  // SystemC's thread.
  void KeepTheKernelWaiting() { async_attach_suspending(); }
  void LetTheKernelGo() { async_detach_suspending(); }

 private:
  static std::uint64_t NowNs() {
    return static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch())
            .count());
  }
  void update() override {
    const std::uint64_t rung_at = rung_at_ns_.exchange(0);
    if (rung_at != 0) {
      const std::uint64_t waited = NowNs() - rung_at;
      waited_for_update_ns_ += waited;
      longest_ns_ = std::max(longest_ns_, waited);
      ++updates_;
    }
    rung_.notify(sc_core::SC_ZERO_TIME);
  }
  sc_core::sc_event& rung_;
  // When the first ring since the last update came, or 0.
  std::atomic<std::uint64_t> rung_at_ns_{0};
  std::uint64_t waited_for_update_ns_ = 0;
  std::uint64_t longest_ns_ = 0;
  std::uint64_t updates_ = 0;
};

class BridgeEnd : public sc_core::sc_module {
 public:
  // In: transactions from this process, to be made in the other.
  tlm_utils::simple_target_socket<BridgeEnd> in{"in"};
  // Out: transactions from the other process, made here. `out_base` is
  // added to their addresses, which arrive as offsets into the window
  // the far end's bus gave the bridge.
  tlm_utils::simple_initiator_socket<BridgeEnd> out{"out"};

  BridgeEnd(const sc_core::sc_module_name& name, Wire& wire, Waiting waiting,
            Pace pace, std::uint64_t out_base)
      : sc_module(name),
        wire_(wire),
        waiting_(waiting),
        pace_(pace),
        out_base_(out_base) {
    in.register_b_transport(this, &BridgeEnd::b_transport);
    in.register_transport_dbg(this, &BridgeEnd::transport_dbg);
    in.register_get_direct_mem_ptr(this, &BridgeEnd::get_direct_mem_ptr);
    wire_.OnMessage([this](Message message) { Arrived(std::move(message)); });
    SC_THREAD(Serve);
    Everyone().push_back(this);
  }
  ~BridgeEnd() override { std::erase(Everyone(), this); }

  void Share(const SharedWindow& window) { shared_ = window; }

  // How long a wait on the wall spins before it sleeps: a sleeper has to
  // be woken, and on a busy machine that can take a millisecond.
  void SpinFor(std::chrono::microseconds spin) { spin_ = spin; }

  // --- For the loop that runs the kernel -------------------------------

  // Free-running: whether a request of the far end's waits to be
  // answered, which the kernel does as soon as it runs.
  bool HasRequests() {
    const std::lock_guard lock(mutex_);
    return !requests_.empty();
  }
  // Whether the far end has said its own work is done.
  bool FarEndIsDone() const { return far_done_; }
  // Says this end's own work is done. Once.
  void SayDone() {
    if (said_done_) return;
    said_done_ = true;
    wire_.Send({.kind = Kind::kBye}, {});
  }

  // In step, at the end of step `step`: says every request of it has
  // been sent. Then AnswerTheStepsRequests, then TakeTheStepsReplies.
  void EndStep(std::uint64_t step) {
    wire_.Send({.kind = Kind::kMark, .status = 0, .id = step}, {});
  }
  // Waits for the far end's mark, then answers what it sent before it, in
  // the order it was sent, and marks that every reply is sent. ⚠️ Made
  // from the loop, outside any process, at the step's end: a target here
  // that waits cannot be reached this way, and nor can a request that
  // itself crosses again.
  void AnswerTheStepsRequests(std::uint64_t step) {
    std::deque<Message> requests;
    WaitOnTheWallUntil([&] { return marked_[0] >= step || gone_; });
    {
      const std::lock_guard lock(mutex_);
      requests.swap(held_requests_);
    }
    for (Message& request : requests) Answer(request);
    wire_.Send({.kind = Kind::kMark, .status = 1, .id = step}, {});
  }
  // Waits for the far end's mark that its replies are sent, and hands them
  // to the threads that wait for them, at the first delta of the next run.
  void TakeTheStepsReplies(std::uint64_t step) {
    WaitOnTheWallUntil([&] { return marked_[1] >= step || gone_; });
    {
      const std::lock_guard lock(mutex_);
      if (held_replies_.empty()) return;
      for (auto& [id, reply] : held_replies_) replies_[id] = std::move(reply);
      held_replies_.clear();
      ++arrivals_;
    }
    doorbell_.Ring();
  }

  // In step kept by someone else (SIL Kit), with one exchange a step
  // rather than three: at the start of step `step` + 1, answers the far
  // end's requests sent in steps up to `step` and hands over its replies
  // sent in them, which have all come once its mark for `step` has. So a
  // request made in step k is answered at the start of k + 1 and its
  // reply taken at the start of k + 2: a crossing takes two steps.
  // Outside any process, as AnswerTheStepsRequests is.
  void ReleaseStep(std::uint64_t step) {
    if (step == 0) return;
    {
      const std::lock_guard lock(mutex_);
      if (marked_[0] < step && !gone_) ++late_marks_;
    }
    WaitOnTheWallUntil([&] { return marked_[0] >= step || gone_; });
    std::deque<Message> requests;
    bool replies = false;
    {
      const std::lock_guard lock(mutex_);
      while (!held_requests_.empty() && held_requests_.front().step <= step) {
        requests.push_back(std::move(held_requests_.front()));
        held_requests_.pop_front();
      }
      for (auto it = held_replies_.begin(); it != held_replies_.end();) {
        if (it->second.step <= step) {
          replies_[it->first] = std::move(it->second);
          it = held_replies_.erase(it);
          replies = true;
        } else {
          ++it;
        }
      }
      if (replies) ++arrivals_;
    }
    for (Message& request : requests) Answer(request);
    if (replies) doorbell_.Ring();
  }

  // --- What it did ------------------------------------------------------

  // In step kept by SIL Kit: how often a step began before the far end's
  // mark for the step before had come, which SIL Kit's ordering should
  // make never.
  std::uint64_t LateMarks() const { return late_marks_; }
  // A digest of every crossing this end made and answered: when, in
  // simulated time, where, and the data. Two runs that cross alike, at the
  // same moments, have the same digest.
  std::uint64_t Digest() const { return digest_; }

  std::uint64_t Sent() const { return sent_; }
  std::uint64_t Answered() const { return answered_; }
  // Wall time spent waiting for replies, in nanoseconds.
  std::uint64_t WaitedNs() const { return waited_ns_; }
  std::uint64_t Nested() const { return nested_; }
  // How long the far end's requests waited here, from the wire's thread
  // having them to being answered: in all, and the longest.
  std::uint64_t QueuedNs() const { return queued_ns_; }
  std::uint64_t LongestQueuedNs() const { return longest_queued_ns_; }
  const Doorbell& Bell() const { return doorbell_; }
  // How long replies waited, once here, to be taken; and how long making
  // the far end's transactions here took.
  std::uint64_t TakenNs() const { return taken_ns_; }
  std::uint64_t AnsweringNs() const { return answering_ns_; }

 private:
  // On the wire's thread.
  void Arrived(Message message) {
    message.arrived = std::chrono::steady_clock::now();
    bool wake_the_kernel = false;
    {
      const std::lock_guard lock(mutex_);
      // The far end marks the end of each step, so what comes after its
      // mark for step k was sent in step k + 1.
      message.step = marked_[0] + 1;
      switch (message.header.kind) {
        case Kind::kRequest:
        case Kind::kDebugRequest:
          if (pace_ == Pace::kInStep && message.header.kind == Kind::kRequest) {
            held_requests_.push_back(std::move(message));
          } else {
            requests_.push_back(std::move(message));
            wake_the_kernel = true;
          }
          break;
        case Kind::kReply:
          if (pace_ == Pace::kInStep && !debug_waiting_) {
            held_replies_.emplace(message.header.id, std::move(message));
          } else {
            replies_.emplace(message.header.id, std::move(message));
            wake_the_kernel = true;
          }
          break;
        case Kind::kMark:
          marked_[message.header.status] = message.header.id;
          break;
        case Kind::kBye:
          far_done_ = true;
          if (message.header.status == 1) gone_ = true;
          break;
      }
      ++arrivals_;
    }
    arrived_on_the_wall_.notify_all();
    TheWallBell().Ring();
    if (wake_the_kernel) doorbell_.Ring();
  }

  // Answers the far end's requests as they arrive.
  void Serve() {
    for (;;) {
      while (std::optional<Message> request = TakeRequest()) Answer(*request);
      sc_core::wait(arrived_);
    }
  }

  std::optional<Message> TakeRequest() {
    const std::lock_guard lock(mutex_);
    if (requests_.empty()) return std::nullopt;
    Message request = std::move(requests_.front());
    requests_.pop_front();
    return request;
  }

  bool TakeReply(std::uint64_t id, Message& reply) {
    const std::lock_guard lock(mutex_);
    auto found = replies_.find(id);
    if (found == replies_.end()) return false;
    reply = std::move(found->second);
    replies_.erase(found);
    return true;
  }

  // Makes the far end's transaction here and sends the reply.
  void Answer(Message& request) {
    const auto queued = std::chrono::steady_clock::now() - request.arrived;
    const auto queued_ns = static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(queued).count());
    queued_ns_ += queued_ns;
    longest_queued_ns_ = std::max(longest_queued_ns_, queued_ns);
    const auto answering_from = std::chrono::steady_clock::now();
    const Header& asked = request.header;
    const bool read = asked.command == 0;
    Mix(sc_core::sc_time_stamp().value());
    Mix(asked.address);
    Mix(asked.command);
    std::vector<std::uint8_t> buffer(read ? asked.length : 0);
    tlm::tlm_generic_payload transaction;
    transaction.set_command(read ? tlm::TLM_READ_COMMAND
                                 : tlm::TLM_WRITE_COMMAND);
    transaction.set_address(asked.address + out_base_);
    transaction.set_data_ptr(read ? buffer.data() : request.data.data());
    transaction.set_data_length(asked.length);
    transaction.set_streaming_width(asked.length);
    transaction.set_response_status(tlm::TLM_INCOMPLETE_RESPONSE);
    if (asked.kind == Kind::kDebugRequest) {
      const unsigned moved = out->transport_dbg(transaction);
      transaction.set_response_status(moved == asked.length
                                          ? tlm::TLM_OK_RESPONSE
                                          : tlm::TLM_ADDRESS_ERROR_RESPONSE);
    } else {
      sc_core::sc_time delay = sc_core::SC_ZERO_TIME;
      out->b_transport(transaction, delay);
    }
    Mix(read ? std::span<const std::uint8_t>{buffer}
             : std::span<const std::uint8_t>{request.data});
    ++answered_;
    answering_ns_ += static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now() - answering_from)
            .count());
    wire_.Send(
        {.kind = Kind::kReply,
         .status = static_cast<std::int8_t>(transaction.get_response_status()),
         .length = read ? asked.length : 0U,
         .id = asked.id},
        buffer);
  }

  // Sends `transaction` across and fills it in from the reply.
  void Cross(tlm::tlm_generic_payload& transaction, Kind kind) {
    const std::uint64_t id = ++next_id_;
    const bool read = transaction.is_read();
    const std::uint32_t length = transaction.get_data_length();
    wire_.Send({.kind = kind,
                .command = static_cast<std::uint8_t>(read ? 0 : 1),
                .length = length,
                .id = id,
                .address = transaction.get_address()},
               read ? std::span<const std::uint8_t>{}
                    : std::span<const std::uint8_t>{transaction.get_data_ptr(),
                                                    length});
    ++sent_;
    Mix(sc_core::sc_time_stamp().value());
    Mix(transaction.get_address());
    Mix(read ? 0 : 1);
    if (!read) Mix({transaction.get_data_ptr(), length});
    const auto from = std::chrono::steady_clock::now();
    Message reply;
    if (kind == Kind::kRequest && waiting_ == Waiting::kInTheKernel &&
        sc_core::sc_get_curr_process_kind() == sc_core::SC_THREAD_PROC_) {
      WaitInTheKernel(id, reply);
    } else {
      WaitOnTheStack(id, reply);
    }
    const auto now = std::chrono::steady_clock::now();
    waited_ns_ += static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(now - from)
            .count());
    if (reply.arrived != std::chrono::steady_clock::time_point{}) {
      taken_ns_ += static_cast<std::uint64_t>(
          std::chrono::duration_cast<std::chrono::nanoseconds>(now -
                                                               reply.arrived)
              .count());
    }
    if (read && reply.data.size() == length) {
      std::memcpy(transaction.get_data_ptr(), reply.data.data(), length);
    }
    Mix(sc_core::sc_time_stamp().value());
    Mix(static_cast<std::uint64_t>(reply.header.status));
    if (read) Mix(reply.data);
    transaction.set_response_status(
        static_cast<tlm::tlm_response_status>(reply.header.status));
  }

  // FNV-1a over the digest's bytes.
  void Mix(std::span<const std::uint8_t> bytes) {
    for (const std::uint8_t byte : bytes) {
      digest_ = (digest_ ^ byte) * 0x100000001b3ULL;
    }
  }
  void Mix(std::uint64_t value) {
    Mix(std::span<const std::uint8_t>{
        reinterpret_cast<const std::uint8_t*>(&value), sizeof(value)});
  }

  // Spins for up to spin_, or until `ready`, which it asks with the lock
  // held, each time something arrives.
  template <typename Ready>
  void SpinUntil(Ready ready) {
    if (spin_.count() == 0) return;
    const auto until = std::chrono::steady_clock::now() + spin_;
    std::uint64_t seen = ~std::uint64_t{0};
    while (std::chrono::steady_clock::now() < until) {
      TheWallBell().Poll();
      const std::uint64_t now = arrivals_.load();
      if (now == seen) continue;
      seen = now;
      const std::lock_guard lock(mutex_);
      if (ready()) return;
    }
  }

  // Spins for up to spin_, then sleeps until `ready`, asked with the lock
  // held: on a condition the wire's thread signals, or, with no such
  // thread, in poll() on the wires.
  template <typename Ready>
  void WaitOnTheWallUntil(Ready ready) {
    SpinUntil(ready);
    if (!TheWallBell().Polls()) {
      std::unique_lock lock(mutex_);
      arrived_on_the_wall_.wait(lock, ready);
      return;
    }
    for (;;) {
      const std::uint64_t seen = TheWallBell().Rings();
      {
        const std::lock_guard lock(mutex_);
        if (ready()) return;
      }
      TheWallBell().WaitAfter(seen, std::chrono::milliseconds(10));
    }
  }

  void WaitInTheKernel(std::uint64_t id, Message& reply) {
    const bool free = pace_ == Pace::kFree;
    // A reply that comes within the spin is taken without the kernel. The
    // spin ends early if a request comes in by any wire: the kernel has to
    // answer it, and the far end may be waiting for that answer first.
    if (free && spin_.count() > 0) {
      const auto until = std::chrono::steady_clock::now() + spin_;
      std::uint64_t seen = ~std::uint64_t{0};
      while (std::chrono::steady_clock::now() < until) {
        const std::uint64_t now = TheWallBell().Rings();
        if (now == seen) continue;
        seen = now;
        if (TakeReply(id, reply)) return;
        if (std::ranges::any_of(Everyone(), [](BridgeEnd* end) {
              return end->HasRequests();
            })) {
          break;
        }
      }
    }
    // Free-running, the clock stands still while the CPU waits: what
    // crosses takes no simulated time, as a call in one kernel takes none.
    // In step, the kernel runs on to the step's end, where the reply is
    // handed over: it must not wait for the wire, which brings nothing
    // until then.
    if (free) {
      sc_core::sc_suspend_all();
      if (waiters_++ == 0) doorbell_.KeepTheKernelWaiting();
    }
    while (!TakeReply(id, reply)) sc_core::wait(arrived_);
    if (free) {
      if (--waiters_ == 0) doorbell_.LetTheKernelGo();
      sc_core::sc_unsuspend_all();
    }
  }

  // Every bridge end in this process. A CPU waiting on the stack has to
  // answer the requests of them all: in a ring, the request that holds up
  // its own reply comes in by another wire.
  static std::vector<BridgeEnd*>& Everyone() {
    static std::vector<BridgeEnd*> everyone;
    return everyone;
  }

  void WaitOnTheStack(std::uint64_t id, Message& reply) {
    debug_waiting_ = pace_ == Pace::kInStep;
    for (;;) {
      // Read the bell before looking, so a ring after the look is seen.
      const std::uint64_t seen = TheWallBell().Rings();
      if (TakeReply(id, reply)) break;
      if (gone_) {
        reply.header.status = tlm::TLM_GENERIC_ERROR_RESPONSE;
        break;
      }
      bool answered = false;
      for (BridgeEnd* end : Everyone()) {
        if (std::optional<Message> request = end->TakeRequest()) {
          ++end->nested_;
          end->Answer(*request);
          answered = true;
        }
      }
      if (answered) continue;
      // Spin until something arrives on any wire; it is a CPU's turn
      // either way. With one thread, spinning reads the wires, and after
      // spin_ the thread sleeps in poll() on them: a process sharing its
      // core with others gives the core back.
      if (!TheWallBell().Polls()) {
        while (TheWallBell().Rings() == seen) {
        }
        continue;
      }
      const auto until = std::chrono::steady_clock::now() + spin_;
      while (TheWallBell().Rings() == seen &&
             std::chrono::steady_clock::now() < until) {
      }
      if (TheWallBell().Rings() == seen) {
        TheWallBell().WaitAfter(seen, std::chrono::milliseconds(10));
      }
    }
    debug_waiting_ = false;
  }

  void b_transport(tlm::tlm_generic_payload& transaction,
                   sc_core::sc_time& /*delay*/) {
    if (InTheSharedWindow(transaction)) {
      Copy(transaction);
      return;
    }
    Cross(transaction, Kind::kRequest);
  }

  unsigned transport_dbg(tlm::tlm_generic_payload& transaction) {
    if (InTheSharedWindow(transaction)) {
      Copy(transaction);
      return transaction.get_data_length();
    }
    Cross(transaction, Kind::kDebugRequest);
    return transaction.is_response_ok() ? transaction.get_data_length() : 0;
  }

  // DMI is given out for the shared window only: elsewhere every access
  // has to cross.
  bool get_direct_mem_ptr(tlm::tlm_generic_payload& transaction,
                          tlm::tlm_dmi& dmi) {
    if (shared_.bytes == nullptr || transaction.get_address() < shared_.base ||
        transaction.get_address() >= shared_.base + shared_.size) {
      dmi.set_start_address(0);
      dmi.set_end_address(~sc_dt::uint64{0});
      dmi.allow_none();
      return false;
    }
    dmi.set_dmi_ptr(shared_.bytes);
    dmi.set_start_address(shared_.base);
    dmi.set_end_address(shared_.base + shared_.size - 1);
    dmi.allow_read_write();
    return true;
  }

  bool InTheSharedWindow(const tlm::tlm_generic_payload& transaction) const {
    const std::uint64_t at = transaction.get_address();
    return shared_.bytes != nullptr && at >= shared_.base &&
           at + transaction.get_data_length() <= shared_.base + shared_.size;
  }

  void Copy(tlm::tlm_generic_payload& transaction) const {
    std::uint8_t* there =
        shared_.bytes + (transaction.get_address() - shared_.base);
    if (transaction.is_read()) {
      std::memcpy(transaction.get_data_ptr(), there,
                  transaction.get_data_length());
    } else {
      std::memcpy(there, transaction.get_data_ptr(),
                  transaction.get_data_length());
    }
    transaction.set_dmi_allowed(true);
    transaction.set_response_status(tlm::TLM_OK_RESPONSE);
  }

  Wire& wire_;
  const Waiting waiting_;
  const Pace pace_;
  const std::uint64_t out_base_;
  SharedWindow shared_;
  std::chrono::microseconds spin_{0};

  sc_core::sc_event arrived_{"arrived"};
  Doorbell doorbell_{arrived_};
  std::mutex mutex_;
  std::condition_variable arrived_on_the_wall_;
  std::deque<Message> requests_;
  std::map<std::uint64_t, Message> replies_;
  // In step, what waits for the step's end.
  std::deque<Message> held_requests_;
  std::map<std::uint64_t, Message> held_replies_;
  std::uint64_t marked_[2] = {0, 0};
  std::atomic<std::uint64_t> arrivals_{0};
  std::atomic<bool> far_done_{false};
  std::atomic<bool> gone_{false};
  bool said_done_ = false;
  // A debugger's access, in step, is answered at once and not held.
  std::atomic<bool> debug_waiting_{false};

  std::uint64_t next_id_ = 0;
  int waiters_ = 0;
  std::uint64_t sent_ = 0;
  std::atomic<std::uint64_t> answered_{0};
  std::uint64_t waited_ns_ = 0;
  std::uint64_t nested_ = 0;
  std::uint64_t queued_ns_ = 0;
  std::uint64_t taken_ns_ = 0;
  std::uint64_t answering_ns_ = 0;
  std::uint64_t longest_queued_ns_ = 0;
  std::uint64_t late_marks_ = 0;
  std::uint64_t digest_ = 0xcbf29ce484222325ULL;
};

}  // namespace blade

#endif  // SPIKES_BLADE_BRIDGE_H_
