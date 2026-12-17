#ifndef SPIKES_BLADE_SILKIT_SILKIT_WIRE_H_
#define SPIKES_BLADE_SILKIT_SILKIT_WIRE_H_

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <memory>
#include <span>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "silkit/SilKit.hpp"
#include "silkit/services/pubsub/all.hpp"
#include "spikes/blade/wire.h"

// The process bridge's wire carried by Vector's SIL Kit (milestone M40's
// spike): a publisher and a subscriber of SIL Kit's for each direction,
// with a topic named for the two ends. SIL Kit's registry, a process of
// its own, introduces the two, and they then talk directly (by local
// domain socket, on one machine). Its time keeping is not used: a wire
// only carries messages, free-running or with the bridge's own marks.
namespace blade {

class SilKitWire final : public Wire {
 public:
  // `participant` is this process's, shared by all its wires.
  SilKitWire(SilKit::IParticipant& participant, const std::string& self,
             const std::string& peer) {
    namespace PubSub = SilKit::Services::PubSub;
    const PubSub::PubSubSpec there{self + "->" + peer,
                                   "application/octet-stream"};
    const PubSub::PubSubSpec back{peer + "->" + self,
                                  "application/octet-stream"};
    publisher_ = participant.CreateDataPublisher(self + "->" + peer, there, 0);
    participant.CreateDataSubscriber(
        peer + "->" + self, back,
        [this](PubSub::IDataSubscriber*,
               const PubSub::DataMessageEvent& event) { Arrived(event.data); });
  }

  void Send(const Header& header, std::span<const std::uint8_t> data) override {
    std::vector<std::uint8_t> blob(sizeof(Header) + data.size());
    std::memcpy(blob.data(), &header, sizeof(Header));
    if (!data.empty()) {
      std::memcpy(blob.data() + sizeof(Header), data.data(), data.size());
    }
    publisher_->Publish(blob);
  }

  // SIL Kit drops a message published before the far end's subscriber is
  // known, so each end says hello until it hears an answer: then its
  // messages reach the far end and the far end's reach it. It need not
  // wait for the far end's own hello, which it answers whenever it comes:
  // in a ring, each process starts its wires one at a time, and waiting
  // for a neighbour to start the wire back would wait all the way round.
  void Start() {
    for (int attempt = 0; attempt < 2000; ++attempt) {
      if (heard_answer_) return;
      Send({.kind = kHello}, {});
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    throw std::runtime_error("the far end never answered over SIL Kit");
  }

 private:
  static constexpr Kind kHello = static_cast<Kind>(100);
  static constexpr Kind kHelloAnswered = static_cast<Kind>(101);

  void Arrived(std::span<const std::uint8_t> blob) {
    Message message;
    std::memcpy(&message.header, blob.data(), sizeof(Header));
    if (message.header.kind == kHello) {
      Send({.kind = kHelloAnswered}, {});
      return;
    }
    if (message.header.kind == kHelloAnswered) {
      heard_answer_ = true;
      return;
    }
    message.data.assign(blob.begin() + sizeof(Header), blob.end());
    Delivered(std::move(message));
  }

  SilKit::Services::PubSub::IDataPublisher* publisher_ = nullptr;
  std::atomic<bool> heard_answer_{false};
};

}  // namespace blade

#endif  // SPIKES_BLADE_SILKIT_SILKIT_WIRE_H_
