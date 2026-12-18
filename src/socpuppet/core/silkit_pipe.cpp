#include "socpuppet/core/silkit_pipe.h"

#include <fcntl.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <format>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "silkit/SilKit.hpp"
#include "silkit/services/orchestration/all.hpp"
#include "silkit/services/pubsub/all.hpp"
#include "socpuppet/core/process_bridge_frame.h"
#include "socpuppet/core/process_bridge_message.h"

namespace socpuppet {
namespace {

namespace pubsub = SilKit::Services::PubSub;

// What one of a pipe's SIL Kit messages is: the first byte says.
enum class Tag : std::uint8_t {
  // The rest is one of the bridge's frames (core/process_bridge_frame.h).
  kFrame = 0,
  // This end's subscriber is listening, and the next byte says whether it
  // has heard the far end: 1 if it has.
  kHello = 1,
  // The rest is the frame of this end's goodbye: answer that it came.
  kGoodbye = 2,
  // The far end's goodbye came.
  kGoodbyeCame = 3,
};

// How long a pipe's first send waits for the far end to be listening: for
// its process to start, join the simulation and make its end, which a far
// process building a large platform may take seconds to. And how long a
// goodbye waits to be heard, which SIL Kit's thread there answers at once.
constexpr std::chrono::seconds kFarEndAnswersWithin{60};

// What a hello says after its tag: whether this end has heard the far end.
constexpr std::array<std::uint8_t, 1> kNotHeard{0};
constexpr std::array<std::uint8_t, 1> kHeard{1};

// What a pipe shares with SIL Kit's thread, which hands it what comes and
// says when the far end goes. It may outlive the pipe: SIL Kit's thread may
// be handing it something as the pipe is destroyed.
class Mailbox {
 public:
  Mailbox() {
    std::array<int, 2> ends{};
    if (::pipe(ends.data()) != 0) {
      throw std::runtime_error(
          std::string("cannot make a SIL Kit pipe's descriptor: ") +
          std::strerror(errno));
    }
    for (const int end : ends) {
      int nonblocking = 1;
      ::ioctl(end, FIONBIO, &nonblocking);
      ::fcntl(end, F_SETFD, FD_CLOEXEC);
    }
    wake_read_ = ends[0];
    wake_write_ = ends[1];
  }
  ~Mailbox() {
    ::close(wake_read_);
    ::close(wake_write_);
  }

  Mailbox(const Mailbox&) = delete;
  Mailbox& operator=(const Mailbox&) = delete;

  // From SIL Kit's thread: a frame has come.
  void Deliver(std::span<const std::uint8_t> frame) {
    {
      const std::scoped_lock lock(mutex_);
      come_.emplace_back(frame.begin(), frame.end());
    }
    Wake();
  }

  // From SIL Kit's thread: notes that a hello has come from the far end.
  // Whether it is the first.
  bool NoteHello() {
    const std::scoped_lock lock(mutex_);
    return !std::exchange(heard_, true);
  }

  // From SIL Kit's thread: the far end has heard this end.
  void HelloAnswered() {
    {
      const std::scoped_lock lock(mutex_);
      answered_ = true;
    }
    changed_.notify_all();
  }

  // From SIL Kit's thread: this end's goodbye came to the far end.
  void GoodbyeCame() {
    {
      const std::scoped_lock lock(mutex_);
      goodbye_came_ = true;
    }
    changed_.notify_all();
  }

  // From SIL Kit's thread: the far end's participant has gone.
  void FarEndGone() {
    {
      const std::scoped_lock lock(mutex_);
      gone_ = true;
    }
    changed_.notify_all();
    Wake();
  }

  // Whether the far end's participant has gone.
  bool FarEndHasGone() {
    const std::scoped_lock lock(mutex_);
    return gone_;
  }

  // Whether the far end is listening, waiting `within` for it: not if it
  // has gone, or has not come in time.
  bool WaitUntilAnswered(std::chrono::steady_clock::duration within) {
    std::unique_lock lock(mutex_);
    changed_.wait_for(lock, within, [this] { return answered_ || gone_; });
    return answered_;
  }

  // Waits `within` for this end's goodbye to come to the far end, or for
  // the far end to go.
  void WaitUntilGoodbyeCame(std::chrono::steady_clock::duration within) {
    std::unique_lock lock(mutex_);
    changed_.wait_for(lock, within, [this] { return goodbye_came_ || gone_; });
  }

  // The frames that have come since the last call, and whether the far end
  // had gone once they had: so that it is gone only once they are taken,
  // as a closed socket is.
  std::pair<std::vector<std::vector<std::uint8_t>>, bool> Take() {
    std::array<char, 64> drained{};
    while (::read(wake_read_, drained.data(), drained.size()) > 0) {
    }
    const std::scoped_lock lock(mutex_);
    return {std::exchange(come_, {}), gone_};
  }

  int Descriptor() const { return wake_read_; }

 private:
  // Makes the descriptor readable: a full pipe already is.
  void Wake() const {
    const char byte = 0;
    [[maybe_unused]] const ssize_t written = ::write(wake_write_, &byte, 1);
  }

  std::mutex mutex_;
  std::condition_variable changed_;
  std::vector<std::vector<std::uint8_t>> come_;
  bool heard_ = false;
  bool goodbye_came_ = false;
  bool answered_ = false;
  bool gone_ = false;
  int wake_read_;
  int wake_write_;
};

// Who is listening for each far participant to go, and which have gone:
// shared with SIL Kit's thread, which says so.
struct Roster {
  std::mutex mutex;
  // The mailboxes of the pipes to each far participant, to tell when it
  // goes, and the participants that have gone. A mailbox lives as long as
  // the subscriber that hands it what comes, which is as long as this.
  std::multimap<std::string, std::shared_ptr<Mailbox>> by_far;
  std::set<std::string> gone;

  void Gone(const std::string& far) {
    const std::scoped_lock lock(mutex);
    gone.insert(far);
    const auto [first, last] = by_far.equal_range(far);
    for (auto each = first; each != last; ++each) each->second->FarEndGone();
  }

  void Listen(const std::string& far, const std::shared_ptr<Mailbox>& mailbox) {
    const std::scoped_lock lock(mutex);
    by_far.emplace(far, mailbox);
    if (gone.contains(far)) mailbox->FarEndGone();
  }
};

}  // namespace

// The participant itself, shared by its pipes so that it outlives them.
struct silkit_pipe_detail::Joined {
  std::string name;
  std::unique_ptr<SilKit::IParticipant> participant;
  std::shared_ptr<Roster> roster = std::make_shared<Roster>();
};

namespace {

// A pipe carried by SIL Kit: a publisher each way, on topics named for the
// link and its two ends. 🎓 SIL Kit drops what is published before the far
// end's subscriber is known, so each end says hello, and sends nothing of the
// bridge's until the far end's hello says it has heard this end's. Its
// publisher keeps its last message for a subscriber that comes later, so the
// last hello reaches a far end however late it listens: each hello says all
// the earlier ones did, whether this end has heard the far end.
class SilKitPipe final : public ProcessBridgePipe {
 public:
  SilKitPipe(std::shared_ptr<silkit_pipe_detail::Joined> joined,
             const std::string& near, const std::string& far,
             const std::string& link)
      : joined_(std::move(joined)), far_(far), link_(link) {
    const std::string there = link + "/" + near + "->" + far;
    const std::string back = link + "/" + far + "->" + near;
    publisher_ = joined_->participant->CreateDataPublisher(
        there, pubsub::PubSubSpec{there, "application/octet-stream"},
        /*history=*/1);
    pubsub::IDataPublisher* answer = publisher_;
    joined_->participant->CreateDataSubscriber(
        back, pubsub::PubSubSpec{back, "application/octet-stream"},
        [mailbox = mailbox_, answer](pubsub::IDataSubscriber* /*subscriber*/,
                                     const pubsub::DataMessageEvent& event) {
          const std::span<const std::uint8_t> data{event.data.begin(),
                                                   event.data.end()};
          if (data.empty()) return;
          switch (static_cast<Tag>(data[0])) {
            case Tag::kFrame:
              mailbox->Deliver(data.subspan(1));
              break;
            case Tag::kGoodbye:
              mailbox->Deliver(data.subspan(1));
              Publish(*answer, Tag::kGoodbyeCame, {});
              break;
            case Tag::kGoodbyeCame:
              mailbox->GoodbyeCame();
              break;
            case Tag::kHello: {
              const bool heard_here = data.size() > 1 && data[1] != 0;
              const bool first = mailbox->NoteHello();
              if (heard_here) mailbox->HelloAnswered();
              // Said again while the far end has not heard this one, and
              // once when it first has: then each end has heard the other.
              if (first || !heard_here) {
                Publish(*answer, Tag::kHello, kHeard);
              }
              break;
            }
          }
        });
    joined_->roster->Listen(far, mailbox_);
    Publish(*publisher_, Tag::kHello, kNotHeard);
  }

  // ⚠️ Waits, the first time, until the far end is listening. Throws
  // std::runtime_error, naming the link, if it is not within a minute.
  //
  // And waits, sending a goodbye, until it has come, or the far end has
  // gone, or a minute has passed: SIL Kit sends from a thread of its own,
  // and what it has yet to send when this process ends is lost, where a
  // socket's kernel would still deliver it. 💡 The goodbye is the one
  // message that must come before a process ends. What was sent before it
  // came first; the replies sent after it answer requests whose asker waits
  // for them before its own goodbye; and a far end that has this end's
  // goodbye waits for none of its marks (ProcessBridges::WaitForMarks).
  void Send(const ProcessBridgeMessage& message) override {
    if (!answered_) {
      answered_ = mailbox_->WaitUntilAnswered(kFarEndAnswersWithin);
      // A far end that has gone hears nothing more.
      if (!answered_ && mailbox_->FarEndHasGone()) return;
      if (!answered_) {
        throw std::runtime_error(std::format(
            "The far end of the SIL Kit pipe `{}`, the participant `{}`, did "
            "not answer within {} s: its process has not joined the "
            "simulation at the same registry, or did not make its end.",
            link_, far_, kFarEndAnswersWithin.count()));
      }
    }
    const bool goodbye = message.kind == ProcessBridgeMessage::Kind::kGoodbye;
    Publish(*publisher_, goodbye ? Tag::kGoodbye : Tag::kFrame,
            ProcessBridgeFrame::Of(message));
    if (goodbye) mailbox_->WaitUntilGoodbyeCame(kFarEndAnswersWithin);
  }

  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    auto [frames, gone] = mailbox_->Take();
    for (const std::vector<std::uint8_t>& frame : frames) reader_.Add(frame);
    gone_ = gone;
    std::vector<ProcessBridgeMessage> whole;
    while (std::optional<ProcessBridgeMessage> message = reader_.Next()) {
      whole.push_back(*std::move(message));
    }
    return whole;
  }

  std::optional<int> Descriptor() const override {
    return mailbox_->Descriptor();
  }

  // Gone only once what came before is taken, as a closed socket is.
  bool FarEndHasGone() const override { return gone_; }

 private:
  // 💡 A pipe's hellos and frames share a publisher: the far end's hello
  // proves that its subscriber is known to this publisher, which a second
  // one's would not. So SIL Kit's thread publishes hellos on it while this
  // process's sends frames, as SIL Kit's publishers allow.
  static void Publish(pubsub::IDataPublisher& publisher, Tag tag,
                      std::span<const std::uint8_t> bytes) {
    std::vector<std::uint8_t> message(1 + bytes.size());
    message[0] = static_cast<std::uint8_t>(tag);
    std::ranges::copy(bytes, message.begin() + 1);
    publisher.Publish(message);
  }

  std::shared_ptr<silkit_pipe_detail::Joined> joined_;
  std::shared_ptr<Mailbox> mailbox_ = std::make_shared<Mailbox>();
  pubsub::IDataPublisher* publisher_ = nullptr;
  std::string far_;
  std::string link_;
  bool answered_ = false;
  bool gone_ = false;
  ProcessBridgeFrame::Reader reader_;
};

}  // namespace

SilKitParticipant::SilKitParticipant(const std::string& name,
                                     const std::string& registry_uri)
    : joined_(std::make_shared<silkit_pipe_detail::Joined>()) {
  joined_->name = name;
  try {
    joined_->participant = SilKit::CreateParticipant(
        SilKit::Config::ParticipantConfigurationFromString(""), name,
        registry_uri);
  } catch (const SilKit::SilKitError& error) {
    throw std::runtime_error(std::format(
        "This process cannot join the SIL Kit simulation at {} as `{}`: "
        "{}. Is its registry running there?",
        registry_uri, name, error.what()));
  }
  SilKit::Services::Orchestration::ISystemMonitor* monitor =
      joined_->participant->CreateSystemMonitor();
  // ⚠️ A participant that goes is told of by the connection it went from,
  // after all it sent on it: so a pipe takes what came before it is told
  // the far end has gone (Mailbox::Take). The bridge's contract holds the
  // pipe to that (ProcessBridgeBetweenProcessesContract), as SIL Kit's
  // documentation does not say it.
  monitor->SetParticipantDisconnectedHandler(
      [roster =
           joined_->roster](const SilKit::Services::Orchestration::
                                ParticipantConnectionInformation& information) {
        roster->Gone(information.participantName);
      });
}

SilKitParticipant::~SilKitParticipant() = default;

std::unique_ptr<ProcessBridgePipe> SilKitParticipant::PipeTo(
    const std::string& far, const std::string& link) {
  return std::make_unique<SilKitPipe>(joined_, joined_->name, far, link);
}

}  // namespace socpuppet
