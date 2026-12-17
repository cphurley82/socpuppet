// The blade spike's program (milestone M40): one SoC of a blade in this
// process, or several in its one kernel, joined to SoCs in other processes
// by the process bridge; or every SoC in this one process, for the
// reference run.
//
// Every option is key=value:
//
//   name=P0              what the JSON line calls this process
//   master=cpu           the SoC's bus master: cpu (the hart SOCPUPPET_CPU
//                        names, running Talk), hammer, bulk, or none
//   rounds=1000 every=0  Talk's rounds, and its work between crossings
//   links=listen:/p,connect:/q    socket wires; or silkit:PEER,... with
//                        self= and uri=. The first link carries the window
//                        into the far SoC's RAM; every link's far end can
//                        reach this SoC's RAM.
//   socs=1 masters=cpu,...  how many SoCs this process holds, in a chain
//                        joined in its kernel: the first is reached by
//                        the last link, the last reaches out by the first
//   pace=free|step|silkit  step_us=100   waiting=kernel|stack
//                        silkit: in step kept by SIL Kit's time
//                        synchronization, with participants=N in all
//   reading=sleeps|spins|both|none   how a socket wire is read: by a
//                        thread of its own, or (none) by the thread that
//                        waits, so the process is one thread
//   look_us=1000         free-running, how much simulated time the kernel
//                        runs between looks at the wires (a quantum if
//                        reading=none)
//   silkit_config=YAML   SIL Kit's participant configuration
//   quantum_us=100  ram_kib=1024
//   shared_ram=/name     this SoC's RAM is shared memory of that name
//   shared_far=/name     and the far SoC's, mapped here, is DMI
//   bulk_kib=1024 bulk_count=100
//   one_kernel=N masters=cpu,hammer,...   every SoC in this process
//   pin_threads=1        each thread to a core of the process's own
//   master=busy          a CPU that only computes: done at once, and busy
//
// It prints one line of JSON, marked [blade], and exits 0 if every check
// passed.
#include <sys/resource.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <memory>
#include <numeric>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <systemc>

#include "socpuppet/core/little_endian.h"
#include "socpuppet/models/builtin_components.h"
#include "socpuppet/platform/logging.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "spikes/blade/bridge.h"
#include "spikes/blade/masters.h"
#include "spikes/blade/pacing.h"
#include "spikes/blade/shared_memory.h"
#include "spikes/blade/socket_wire.h"
#include "tests/cpp/support/riscv_program.h"
#include "tests/cpp/support/the_cpu.h"
#ifdef BLADE_WITH_SILKIT
#include "spikes/blade/silkit/silkit_pacing.h"
#include "spikes/blade/silkit/silkit_wire.h"
#endif

namespace {

constexpr std::uint64_t kRamBase = 0x8000'0000;
constexpr std::uint64_t kWindowBase = 0x1'0000'0000;
// Where in a SoC's RAM its neighbour's CPU writes, and its DMA engine.
constexpr std::uint64_t kMailbox = 0x8'0000;
constexpr std::uint64_t kDmaArea = 0x9'0000;

class Options {
 public:
  Options(int argc, char** argv) {
    for (int i = 1; i < argc; ++i) {
      const std::string argument = argv[i];
      const auto equals = argument.find('=');
      if (equals == std::string::npos) {
        throw std::invalid_argument("not key=value: " + argument);
      }
      values_[argument.substr(0, equals)] = argument.substr(equals + 1);
    }
  }
  std::string Get(const std::string& key, const std::string& otherwise) const {
    const auto found = values_.find(key);
    return found == values_.end() ? otherwise : found->second;
  }
  std::uint64_t Number(const std::string& key, std::uint64_t otherwise) const {
    const auto found = values_.find(key);
    return found == values_.end() ? otherwise
                                  : std::stoull(found->second, nullptr, 0);
  }

 private:
  std::map<std::string, std::string> values_;
};

std::vector<std::string> Split(const std::string& list) {
  std::vector<std::string> parts;
  std::stringstream stream(list);
  for (std::string part; std::getline(stream, part, ',');) {
    if (!part.empty()) parts.push_back(part);
  }
  return parts;
}

// What one SoC is: its master, and the platform paths it was given.
struct Soc {
  std::string at;  // "" in a process of its own, "socN." in one kernel
  std::string master;
  std::uint64_t links = 0;
  bool window = false;
};

// The modules the registry made that the run looks at afterwards.
struct Made {
  std::vector<blade::BridgeEnd*> bridges;
  std::vector<blade::Hammer*> hammers;
  std::vector<blade::Bulk*> bulks;
};

// Describes one SoC: its bus, its RAM, its master, and its bus's ports for
// the links (inputs in1.., and the window out1). The links themselves are
// bound by the caller.
void DescribeSoc(socpuppet::Platform& platform, const Soc& soc,
                 const Options& options) {
  const std::uint64_t ram = options.Number("ram_kib", 1024) * 1024;
  const bool has_master = soc.master != "none";
  const std::uint64_t inputs = (has_master ? 1 : 0) + soc.links;
  socpuppet::Config bus{{"inputs", std::max<std::uint64_t>(inputs, 1)},
                        {"outputs", soc.window ? 2 : 1},
                        {"out0.base", kRamBase},
                        {"out0.size", ram}};
  if (soc.window) {
    bus["out1.base"] = kWindowBase;
    bus["out1.size"] = ram;
  }
  platform.Add(soc.at + "bus", "router", bus);
  platform.Add(
      soc.at + "ram",
      options.Get("shared_ram", "").empty() ? "memory" : "shared_memory",
      {{"size", ram}});
  platform.Bind(soc.at + "bus.out0", soc.at + "ram.socket");
  if (soc.master == "cpu" || soc.master == "busy") {
    AddTheCpu(platform, soc.at + "cpu",
              {{"xlen", 64},
               {"reset_vector", kRamBase},
               {"floating_point", 1},
               {"supervisor_mode", 1}});
    platform.Bind(soc.at + "cpu.socket", soc.at + "bus.target");
  } else if (soc.master == "hammer" || soc.master == "bulk") {
    platform.Add(soc.at + "dma", soc.master, {});
    platform.Bind(soc.at + "dma.socket", soc.at + "bus.target");
  }
}

// How many threads this process has now, from /proc.
std::int64_t Threads() {
  std::ifstream status("/proc/self/status");
  for (std::string line; std::getline(status, line);) {
    if (line.starts_with("Threads:")) return std::stoll(line.substr(8));
  }
  return -1;
}

// Says why a combination of options cannot run, and how to fix it.
void Refuse(const std::string& why) { throw std::invalid_argument(why); }

// How many times the kernel took a core from this process's threads while
// they could still run: another task was given the core.
std::int64_t Preempted() {
  rusage usage{};
  ::getrusage(RUSAGE_SELF, &usage);
  return static_cast<std::int64_t>(usage.ru_nivcsw);
}

// The name of the bus input the `index`th link comes in at.
std::string LinkInput(const Soc& soc, std::uint64_t index) {
  const std::uint64_t input = (soc.master != "none" ? 1 : 0) + index;
  return soc.at + "bus." +
         (input == 0 ? "target" : "in" + std::to_string(input));
}

bool CpuFinished(socpuppet::Platform& platform, const Soc& soc,
                 std::uint64_t* result) {
  std::array<std::uint8_t, 4> bytes{};
  platform.DebugRead(soc.at + "cpu.socket", kRamBase + riscv::kResultOffset,
                     std::as_writable_bytes(std::span{bytes}));
  *result = socpuppet::LoadLittleEndian<std::uint32_t>(bytes);
  return *result != 0;
}

double Seconds(std::chrono::steady_clock::duration span) {
  return std::chrono::duration<double>(span).count();
}

int Run(const Options& options) {
  // For a stack trace of a hang under a debugger: SIGALRM stops it there.
  if (options.Number("alarm", 0) > 0) {
    ::alarm(static_cast<unsigned>(options.Number("alarm", 0)));
  }
  const std::string pace_name = options.Get("pace", "free");
  const bool silkit_pace = pace_name == "silkit";
  const blade::Pace pace = pace_name == "step" || silkit_pace
                               ? blade::Pace::kInStep
                               : blade::Pace::kFree;
  const blade::Waiting waiting = options.Get("waiting", "kernel") == "stack"
                                     ? blade::Waiting::kOnTheStack
                                     : blade::Waiting::kInTheKernel;
  const std::string reading_name = options.Get("reading", "sleeps");
  const auto reading =
      reading_name == "spins"  ? blade::SocketWire::Reading::kSpins
      : reading_name == "both" ? blade::SocketWire::Reading::kSpinsThenSleeps
      : reading_name == "none" ? blade::SocketWire::Reading::kPolled
                               : blade::SocketWire::Reading::kSleeps;
  const bool one_thread = reading == blade::SocketWire::Reading::kPolled;
  const std::chrono::microseconds spin(options.Number("spin_us", 0));
  const std::uint64_t one_kernel = options.Number("one_kernel", 0);
  const std::uint64_t ram = options.Number("ram_kib", 1024) * 1024;
  const std::uint64_t quantum_us = options.Number("quantum_us", 100);
  const std::uint64_t look_us =
      options.Number("look_us", one_thread ? quantum_us : 1000);

  // The combinations that cannot run, refused before anything starts.
  const bool any_silkit =
      options.Get("links", "").find("silkit:") != std::string::npos;
  if (one_thread && pace == blade::Pace::kFree &&
      waiting == blade::Waiting::kInTheKernel) {
    Refuse(
        "reading=none with waiting=kernel, free-running: a CPU waiting in "
        "the kernel leaves it asleep in sc_start, and with one thread "
        "nothing would read the wire to wake it. Use waiting=stack, or a "
        "reading thread (reading=sleeps|spins)");
  }
  if (pace == blade::Pace::kInStep && waiting == blade::Waiting::kOnTheStack) {
    Refuse("pace=" + pace_name +
           " with waiting=stack: in step, a request is answered at the end of "
           "the far end's step, and a CPU spinning on the stack never lets "
           "its own step end, so each waits for the other for ever. Use "
           "waiting=kernel");
  }
  if (one_thread && any_silkit) {
    Refuse(
        "reading=none with a silkit link: SIL Kit reads its wire on a "
        "thread of its own. Use reading=none with socket links only");
  }
  if (silkit_pace && !any_silkit) {
    Refuse("pace=silkit needs silkit links: SIL Kit keeps the time");
  }

  // With pin_threads=1, each thread gets a core of the process's own: the
  // kernel's the first, each reading thread the next. Otherwise threads
  // that spin can share a core and take turns at it.
  const std::vector<int> cores = options.Number("pin_threads", 0) > 0
                                     ? blade::AllowedCores()
                                     : std::vector<int>{};

  // The wires first, so that the registry's bridges can be handed one.
  std::vector<std::unique_ptr<blade::Wire>> wires;
  std::vector<std::function<void()>> start_wires;
  const std::vector<std::string> links = Split(options.Get("links", ""));
#ifdef BLADE_WITH_SILKIT
  std::unique_ptr<SilKit::IParticipant> participant;
#endif
  {
    std::vector<std::pair<int, std::string>> listening(links.size(), {-1, ""});
    for (std::size_t i = 0; i < links.size(); ++i) {
      if (links[i].starts_with("listen:")) {
        listening[i] = {blade::SocketWire::Bind(links[i].substr(7)),
                        links[i].substr(7)};
      }
    }
    wires.resize(links.size());
    for (std::size_t i = 0; i < links.size(); ++i) {
      if (links[i].starts_with("connect:")) {
        wires[i] = blade::SocketWire::Connect(links[i].substr(8), reading);
      } else if (links[i].starts_with("silkit:")) {
#ifdef BLADE_WITH_SILKIT
        if (!participant) {
          // SIL Kit's threads are made here and keep the cores they are
          // made with: with pin_threads=1, every core but the kernel's.
          if (cores.size() > 1) {
            blade::PinThisThreadTo({cores.begin() + 1, cores.end()});
          }
          participant = SilKit::CreateParticipant(
              SilKit::Config::ParticipantConfigurationFromString(
                  options.Get("silkit_config", "")),
              options.Get("self", "P0"),
              options.Get("uri", "silkit://localhost:8500"));
        }
        auto wire = std::make_unique<blade::SilKitWire>(
            *participant, options.Get("self", "P0"), links[i].substr(7));
        start_wires.emplace_back([raw = wire.get()] { raw->Start(); });
        wires[i] = std::move(wire);
#else
        throw std::invalid_argument("built without SIL Kit");
#endif
      }
    }
    for (std::size_t i = 0; i < links.size(); ++i) {
      if (listening[i].first >= 0) {
        wires[i] = blade::SocketWire::Accept(listening[i].first,
                                             listening[i].second, reading);
      }
    }
  }

  std::unique_ptr<blade::SharedBytes> shared_ram;
  std::unique_ptr<blade::SharedBytes> shared_far;
  if (!options.Get("shared_ram", "").empty()) {
    shared_ram = std::make_unique<blade::SharedBytes>(
        options.Get("shared_ram", ""), ram, /*owner=*/true);
  }
  if (!options.Get("shared_far", "").empty()) {
    shared_far = std::make_unique<blade::SharedBytes>(
        options.Get("shared_far", ""), ram, /*owner=*/false);
  }

  Made made;
  socpuppet::Registry registry = socpuppet::BuiltinComponents();
  registry.Add(
      "bridge", [&](const char* name, socpuppet::Parameters& parameters) {
        auto& wire = *wires.at(parameters.Required("link"));
        auto module = std::make_unique<blade::BridgeEnd>(name, wire, waiting,
                                                         pace, kRamBase);
        module->SpinFor(spin);
        made.bridges.push_back(module.get());
        std::vector<socpuppet::Port> ports{
            socpuppet::TargetPort("in", module->in, /*required=*/false),
            socpuppet::InitiatorPort("out", module->out, /*required=*/false)};
        return socpuppet::Instance{.module = std::move(module),
                                   .ports = std::move(ports)};
      });
  registry.Add("rebase", [](const char* name, socpuppet::Parameters&) {
    auto module = std::make_unique<blade::Rebase>(name, kRamBase);
    std::vector<socpuppet::Port> ports{
        socpuppet::TargetPort("in", module->in),
        socpuppet::InitiatorPort("out", module->out)};
    return socpuppet::Instance{.module = std::move(module),
                               .ports = std::move(ports)};
  });
  registry.Add("hammer", [&](const char* name, socpuppet::Parameters&) {
    auto module = std::make_unique<blade::Hammer>(
        name, kWindowBase + kDmaArea, options.Number("rounds", 1000));
    made.hammers.push_back(module.get());
    std::vector<socpuppet::Port> ports{
        socpuppet::InitiatorPort("socket", module->socket)};
    return socpuppet::Instance{.module = std::move(module),
                               .ports = std::move(ports)};
  });
  registry.Add("bulk", [&](const char* name, socpuppet::Parameters&) {
    auto module = std::make_unique<blade::Bulk>(
        name, kWindowBase, options.Number("bulk_kib", 1024) * 1024,
        options.Number("bulk_count", 100));
    made.bulks.push_back(module.get());
    std::vector<socpuppet::Port> ports{
        socpuppet::InitiatorPort("socket", module->socket)};
    return socpuppet::Instance{.module = std::move(module),
                               .ports = std::move(ports)};
  });
  registry.Add("shared_memory", [&](const char* name,
                                    socpuppet::Parameters& parameters) {
    if (parameters.Required("size") != shared_ram->Size()) {
      throw std::invalid_argument("the shared RAM is not the size asked");
    }
    auto module = std::make_unique<blade::SharedMemory>(name, *shared_ram);
    std::vector<socpuppet::Port> ports{
        socpuppet::TargetPort("socket", module->socket)};
    return socpuppet::Instance{.module = std::move(module),
                               .ports = std::move(ports)};
  });

  if (one_thread) {
    for (auto& wire : wires) blade::TheWallBell().Read(*wire);
  }

  socpuppet::Platform platform{std::move(registry)};
  platform.SetQuantum(
      sc_core::sc_time(static_cast<double>(quantum_us), sc_core::SC_US));

  std::vector<Soc> socs;
  if (one_kernel > 0) {
    const std::vector<std::string> masters =
        Split(options.Get("masters", "cpu"));
    for (std::uint64_t i = 0; i < one_kernel; ++i) {
      socs.push_back({.at = "soc" + std::to_string(i) + ".",
                      .master = masters[i % masters.size()],
                      .links = 1U,
                      .window = true});
      DescribeSoc(platform, socs.back(), options);
    }
    // A ring: each SoC's window reaches the next one's RAM. One SoC alone
    // reaches its own, which is the work of one SoC with nothing beside it.
    for (std::uint64_t i = 0; i < one_kernel; ++i) {
      const Soc& from = socs[i];
      const Soc& to = socs[(i + 1) % one_kernel];
      platform.Add(from.at + "rebase", "rebase", {});
      platform.Bind(from.at + "bus.out1", from.at + "rebase.in");
      platform.Bind(from.at + "rebase.out", LinkInput(to, 0));
    }
  } else {
    // This process's SoCs, a chain joined in its kernel: SoC j's window
    // reaches SoC j + 1's RAM. The last one's window goes out by the first
    // link, to the next process; the first one is reached by the last
    // link, from the process before (one link: the same, to a process
    // that is both). Each link's far end may reach the SoC it comes in at.
    const std::uint64_t count = options.Number("socs", 1);
    if (count == 0) Refuse("socs=0: a process holds one SoC or more");
    if (links.size() > 2) Refuse("a process has one link or two, a ring's");
    if (links.empty() && count > 1) {
      Refuse("socs=N with no links: for N SoCs in one process, one_kernel=N");
    }
    const std::vector<std::string> masters =
        Split(options.Get("masters", options.Get("master", "cpu")));
    std::vector<std::vector<std::string>> sources(count);
    for (std::uint64_t j = 1; j < count; ++j) {
      sources[j].push_back("soc" + std::to_string(j - 1) + ".rebase.out");
    }
    if (!links.empty()) {
      sources[links.size() == 1 ? 0 : count - 1].push_back("link0.out");
    }
    if (links.size() == 2) sources[0].push_back("link1.out");
    for (std::uint64_t j = 0; j < count; ++j) {
      socs.push_back({.at = count == 1 ? "" : "soc" + std::to_string(j) + ".",
                      .master = masters[j % masters.size()],
                      .links = sources[j].size(),
                      .window = j + 1 < count || !links.empty()});
      DescribeSoc(platform, socs.back(), options);
    }
    for (std::uint64_t j = 0; j + 1 < count; ++j) {
      platform.Add(socs[j].at + "rebase", "rebase", {});
      platform.Bind(socs[j].at + "bus.out1", socs[j].at + "rebase.in");
    }
    for (std::size_t i = 0; i < links.size(); ++i) {
      platform.Add("link" + std::to_string(i), "bridge", {{"link", i}});
    }
    if (!links.empty()) platform.Bind(socs.back().at + "bus.out1", "link0.in");
    for (std::uint64_t j = 0; j < count; ++j) {
      for (std::size_t k = 0; k < sources[j].size(); ++k) {
        platform.Bind(sources[j][k], LinkInput(socs[j], k));
      }
    }
  }
  platform.Elaborate();
  if (shared_far && !made.bridges.empty()) {
    made.bridges.front()->Share(
        {.base = 0, .size = shared_far->Size(), .bytes = shared_far->Bytes()});
  }
  const std::uint64_t far =
      kWindowBase + kMailbox;  // Talk's mailbox, in the window.
  const riscv::Program program = blade::Talk(
      far, options.Number("rounds", 1000), options.Number("every", 0));
  const riscv::Program busy = blade::Busy();
  for (const Soc& soc : socs) {
    if (soc.master != "cpu" && soc.master != "busy") continue;
    platform.DebugWrite(
        soc.at + "cpu.socket", kRamBase,
        std::as_bytes(std::span{soc.master == "cpu" ? program : busy}));
  }
  for (auto& start : start_wires) start();
  std::size_t next_core = 0;
  auto a_core = [&]() -> int {
    return next_core < cores.size() ? cores[next_core++] : -1;
  };
  blade::PinThisThread(a_core());
  for (auto& wire : wires) {
    if (auto* socket = dynamic_cast<blade::SocketWire*>(wire.get())) {
      socket->Start(a_core());
    }
  }

  // Done is when every master of this process has finished.
  std::vector<std::uint64_t> results(socs.size(), 0);
  auto masters_done = [&] {
    bool all = true;
    for (std::size_t i = 0; i < socs.size(); ++i) {
      if (socs[i].master == "cpu") {
        all = CpuFinished(platform, socs[i], &results[i]) && all;
      }
    }
    for (blade::Hammer* hammer : made.hammers) all = hammer->Done() && all;
    for (blade::Bulk* bulk : made.bulks) all = bulk->Done() && all;
    return all;
  };
  const auto started = std::chrono::steady_clock::now();
  std::optional<std::chrono::steady_clock::time_point> worked;
  double worked_simulated_s = -1;
  auto done = [&] {
    if (!worked && masters_done()) {
      worked = std::chrono::steady_clock::now();
      worked_simulated_s = platform.Time().to_seconds();
      for (blade::BridgeEnd* bridge : made.bridges) bridge->SayDone();
    }
    return worked && std::ranges::all_of(made.bridges, [](auto* bridge) {
             return bridge->FarEndIsDone();
           });
  };
  const sc_core::sc_time step(
      static_cast<double>(options.Number("step_us", 100)), sc_core::SC_US);
  std::uint64_t steps = 0;
  if (silkit_pace) {
#ifdef BLADE_WITH_SILKIT
    steps = blade::RunInSilKitStep(
        platform, made.bridges, *participant, options.Get("self", "P0"),
        options.Number("participants", 2), done, step);
#endif
  } else if (pace == blade::Pace::kInStep && !made.bridges.empty()) {
    steps = blade::RunInStep(platform, made.bridges, done, step);
  } else {
    blade::RunFree(
        platform, made.bridges, done,
        sc_core::sc_time(static_cast<double>(look_us), sc_core::SC_US), spin);
  }
  const auto finished = std::chrono::steady_clock::now();

  bool ok = true;
  std::uint64_t wrong = 0;
  for (std::size_t i = 0; i < socs.size(); ++i) {
    if (socs[i].master == "cpu" && results[i] != 1) ok = false;
  }
  for (blade::Hammer* hammer : made.hammers) wrong += hammer->Wrong();
  for (blade::Bulk* bulk : made.bulks) wrong += bulk->Wrong();
  ok = ok && wrong == 0;

  std::uint64_t sent = 0;
  std::uint64_t answered = 0;
  std::uint64_t waited_ns = 0;
  std::uint64_t nested = 0;
  std::uint64_t queued_ns = 0;
  std::uint64_t longest_queued_ns = 0;
  std::uint64_t to_update_ns = 0;
  std::uint64_t longest_to_update_ns = 0;
  std::uint64_t updates = 0;
  std::uint64_t taken_ns = 0;
  std::uint64_t answering_ns = 0;
  std::uint64_t late_marks = 0;
  std::uint64_t digest = 0;
  for (blade::BridgeEnd* bridge : made.bridges) {
    digest = digest * 31 + bridge->Digest();
    late_marks += bridge->LateMarks();
    sent += bridge->Sent();
    answered += bridge->Answered();
    waited_ns += bridge->WaitedNs();
    nested += bridge->Nested();
    queued_ns += bridge->QueuedNs();
    longest_queued_ns = std::max(longest_queued_ns, bridge->LongestQueuedNs());
    to_update_ns += bridge->Bell().WaitedForUpdateNs();
    longest_to_update_ns =
        std::max(longest_to_update_ns, bridge->Bell().LongestWaitForUpdateNs());
    updates += bridge->Bell().Updates();
    taken_ns += bridge->TakenNs();
    answering_ns += bridge->AnsweringNs();
  }
  std::ostringstream line;
  line.precision(6);
  line << "[blade] {"
       << R"("name": ")" << options.Get("name", "P0") << R"(", )"
       << R"("cpu": ")" << TheCpu() << R"(", )"
       << R"("master": ")"
       << (one_kernel > 0
               ? options.Get("masters", "cpu")
               : options.Get("masters", options.Get("master", "cpu")))
       << R"(", )"
       << R"("one_kernel": )" << one_kernel << ", "
       << R"("socs": )" << socs.size() << ", "
       << R"("threads": )" << Threads() << ", "
       << R"("wire": ")"
       << (links.empty() ? "none"
                         : links.front().substr(0, links.front().find(':')))
       << R"(", )"
       << R"("pace": ")" << pace_name << R"(", )"
       << R"("step_us": )"
       << (pace == blade::Pace::kInStep ? options.Number("step_us", 100) : 0)
       << ", "
       << R"("waiting": ")" << options.Get("waiting", "kernel") << R"(", )"
       << R"("reading": ")" << reading_name << R"(", )"
       << R"("spin_us": )" << spin.count() << ", "
       << R"("look_us": )" << look_us << ", "
       << R"("rounds": )" << options.Number("rounds", 1000) << ", "
       << R"("every": )" << options.Number("every", 0) << ", "
       << R"("work_s": )" << (worked ? Seconds(*worked - started) : -1.0)
       << ", "
       << R"("wall_s": )" << Seconds(finished - started) << ", "
       << R"("simulated_s": )" << platform.Time().to_seconds() << ", "
       << R"("work_simulated_s": )" << worked_simulated_s << ", "
       << R"("steps": )" << steps << ", "
       << R"("late_marks": )" << late_marks << ", "
       << R"("digest": ")" << std::hex << digest << std::dec << R"(", )"
       << R"("sent": )" << sent << ", "
       << R"("answered": )" << answered << ", "
       << R"("nested": )" << nested << ", "
       << R"("queued_s": )" << static_cast<double>(queued_ns) * 1e-9 << ", "
       << R"("longest_queued_ms": )"
       << static_cast<double>(longest_queued_ns) * 1e-6 << ", "
       << R"("to_update_s": )" << static_cast<double>(to_update_ns) * 1e-9
       << ", " << R"("longest_to_update_ms": )"
       << static_cast<double>(longest_to_update_ns) * 1e-6 << ", "
       << R"("updates": )" << updates << ", "
       << R"("preempted": )" << Preempted() << ", "
       << R"("taken_s": )" << static_cast<double>(taken_ns) * 1e-9 << ", "
       << R"("answering_s": )" << static_cast<double>(answering_ns) * 1e-9
       << ", "
       << R"("waited_s": )" << (static_cast<double>(waited_ns) / 1e9) << ", ";
  if (!made.bulks.empty() && !made.bulks.front()->Took().empty()) {
    std::vector<double> took = made.bulks.front()->Took();
    std::ranges::sort(took);
    line << R"("bulk_kib": )" << options.Number("bulk_kib", 1024) << ", "
         << R"("bulk_median_us": )" << took[took.size() / 2] << ", "
         << R"("shared": )" << (shared_far ? "true" : "false") << ", ";
  }
  line << R"("ok": )" << (ok ? "true" : "false") << "}";
  std::cout << line.str() << '\n' << std::flush;
  return ok ? 0 : 1;
}

}  // namespace

// libsystemc carries a main() of its own that wants an sc_main; defining
// ours keeps the linker from pulling that one in, as the tests' does.
int main(int argc, char** argv) {
  try {
    socpuppet::InitLogging(false);
    return Run(Options(argc, argv));
  } catch (const std::exception& failure) {
    std::cerr << "blade_spike: " << failure.what() << '\n';
    return 2;
  }
}
