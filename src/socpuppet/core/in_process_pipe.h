#ifndef SOCPUPPET_CORE_IN_PROCESS_PIPE_H_
#define SOCPUPPET_CORE_IN_PROCESS_PIPE_H_

#include <array>
#include <cstddef>
#include <memory>
#include <utility>
#include <vector>

#include "socpuppet/core/process_bridge_message.h"
#include "socpuppet/core/process_bridge_pipe.h"

namespace socpuppet {

// 🎭 A pipe whose two ends are in this process: what one end sends, the
// other takes. It joins two process bridge ends in one kernel, the
// reference a bridge between two processes is held to.
class InProcessPipe final : public ProcessBridgePipe {
 public:
  // The two ends of a new pipe.
  static std::pair<std::unique_ptr<InProcessPipe>,
                   std::unique_ptr<InProcessPipe>>
  Pair() {
    auto mailboxes = std::make_shared<Mailboxes>();
    return {std::unique_ptr<InProcessPipe>(new InProcessPipe(mailboxes, 0)),
            std::unique_ptr<InProcessPipe>(new InProcessPipe(mailboxes, 1))};
  }

  void Send(const ProcessBridgeMessage& message) override {
    (*mailboxes_)[1 - mine_].push_back(message);
  }

  std::vector<ProcessBridgeMessage> TakeWhatHasCome() override {
    return std::exchange((*mailboxes_)[mine_], {});
  }

  // What comes is sent from this process.
  std::optional<int> Descriptor() const override { return std::nullopt; }

  // Both ends are in this process, and go together.
  bool FarEndHasGone() const override { return false; }

 private:
  // What has come to each end and not been taken.
  using Mailboxes = std::array<std::vector<ProcessBridgeMessage>, 2>;

  InProcessPipe(std::shared_ptr<Mailboxes> mailboxes, std::size_t mine)
      : mailboxes_(std::move(mailboxes)), mine_(mine) {}

  std::shared_ptr<Mailboxes> mailboxes_;
  std::size_t mine_;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_IN_PROCESS_PIPE_H_
