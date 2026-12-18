#ifndef TESTS_CPP_SUPPORT_SILKIT_REGISTRY_H_
#define TESTS_CPP_SUPPORT_SILKIT_REGISTRY_H_

#include <memory>
#include <string>

#include "silkit/SilKit.hpp"
#include "silkit/vendor/CreateSilKitRegistry.hpp"

// 🎓 A SIL Kit registry, the service that introduces a simulation's
// participants to each other, in this process: it listens on a port the
// system picks, so that tests running at once do not share one, and stops
// with this process, so that none is left behind.
class SilKitRegistryHere {
 public:
  SilKitRegistryHere()
      : registry_(SilKit::Vendor::Vector::CreateSilKitRegistry(
            SilKit::Config::ParticipantConfigurationFromString(""))),
        uri_(registry_->StartListening("silkit://localhost:0")) {}

  // Where the participants find it: `silkit://localhost:<port>`.
  const std::string& Uri() const { return uri_; }

 private:
  std::unique_ptr<SilKit::Vendor::Vector::ISilKitRegistry> registry_;
  std::string uri_;
};

#endif  // TESTS_CPP_SUPPORT_SILKIT_REGISTRY_H_
