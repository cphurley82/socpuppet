// The Hexagon engine on socpuppet's Platform, one job at a time. The host's
// side of the doorbell is either a script, which times the job from the
// ring to the interrupt, or a RISC-V CPU in the same simulation, which
// rings and polls. It prints a line of JSON. bench.py runs it and has the
// arithmetic to compare with; README.md has the command lines.

#include <array>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <functional>
#include <iostream>
#include <iterator>
#include <map>
#include <memory>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <systemc>

#include "socpuppet/models/builtin_components.h"
#include "socpuppet/platform/logging.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/regs/tensor_descriptor.h"
#include "spikes/hexagon-engine/hexagon_engine.h"
#include "spikes/hexagon-engine/operations.h"
#include "spikes/npu/doorbell.h"
#include "tests/cpp/support/riscv_program.h"
#include "tests/cpp/support/test_components.h"

namespace {

using Clock = std::chrono::steady_clock;

// The card, as the host's CPU and the engine both see it.
constexpr std::uint64_t kListHead = 0x1000;
constexpr std::uint64_t kList = 0x2000;
constexpr std::uint64_t kHostProgram = 0x4000;
constexpr std::uint64_t kHostSays = 0x5000;
constexpr std::uint64_t kCrash = 0x0700'0000 - 8;
constexpr std::uint64_t kA = 0x0010'0000;
constexpr std::uint64_t kB = 0x0800'0000;
constexpr std::uint64_t kC = 0x1800'0000;
constexpr std::uint64_t kRam = 0x1C00'0000;
constexpr std::uint64_t kDoorbell = 0x4000'0000;

// The command line: --name value, each with a default.
class Options {
 public:
  Options(int argc, char** argv) {
    for (int at = 1; at + 1 < argc; at += 2) {
      given_[std::string(argv[at]).substr(2)] = argv[at + 1];
    }
  }
  std::string Text(const std::string& name, const std::string& otherwise) {
    const auto found = given_.find(name);
    return found == given_.end() ? otherwise : found->second;
  }
  std::uint32_t Number(const std::string& name, std::uint32_t otherwise) {
    const std::string text = Text(name, "");
    return text.empty()
               ? otherwise
               : static_cast<std::uint32_t>(std::stoul(text, nullptr, 0));
  }

 private:
  std::map<std::string, std::string> given_;
};

std::vector<std::byte> FileOf(const std::string& path) {
  std::ifstream file(path, std::ios::binary);
  if (!file) throw std::runtime_error("There is no file " + path);
  const std::vector<char> bytes(std::istreambuf_iterator<char>(file), {});
  const auto view = std::as_bytes(std::span(bytes));
  return {view.begin(), view.end()};
}

template <typename Range>
std::span<const std::byte> BytesOf(const Range& range) {
  return std::as_bytes(std::span(range));
}

// Rings the doorbell from a CPU that knows RISC-V's base instructions, and
// counts, as it polls, how often it looked.
riscv::Program RingAndPoll() {
  using riscv::Addi;
  using riscv::Bne;
  using riscv::Jal;
  using riscv::kT0;
  using riscv::kT1;
  using riscv::kT2;
  using riscv::kT3;
  using riscv::kT4;
  using riscv::kT5;
  using riscv::kT6;
  using riscv::kZero;
  using riscv::Li;
  using riscv::Lui;
  using riscv::Lw;
  using riscv::Sw;
  const auto offset = [](std::uint64_t reg) {
    return static_cast<std::int32_t>(reg);
  };
  return {
      Lui(kT0, kDoorbell >> 12U),
      Lui(kT1, kListHead >> 12U),
      Lui(kT5, kHostSays >> 12U),
      Sw(kT1, kT0, offset(spike::kDoorbellDescriptorLow)),
      Li(kT2, 1),
      Sw(kT2, kT0, offset(spike::kDoorbellCommand)),
      Li(kT3, 0),
      Li(kT6, spike::kDoorbellStatusBusy),
      // Looks again, from here, while the status is BUSY and nothing else.
      Addi(kT3, kT3, 1),
      Lw(kT4, kT0, offset(spike::kDoorbellStatus)),
      Bne(kT4, kT6, 8),
      Jal(kZero, -12),
      Sw(kT3, kT5, 4),
      Sw(kT4, kT5, 0),
      Jal(kZero, 0),
  };
}

double MillisecondsSince(Clock::time_point then) {
  return std::chrono::duration<double, std::milli>(Clock::now() - then).count();
}

int Bench(Options& options) {
  spike::HexagonChoices choices;
  choices.revision = options.Text("revision", choices.revision);
  choices.threads = options.Number("threads", 1);
  choices.icount_shift = static_cast<int>(options.Number("shift", 0));
  choices.host_threads = options.Number("host-threads", 0) != 0;
  choices.qemu_args = options.Text("qemu-args", "");
  const std::string program = options.Text("program", "engine.bin");
  const std::string host = options.Text("host", "script");
  const std::uint32_t rounds = options.Number("rounds", 1);
  // How long the script waits for a job, in simulated milliseconds.
  const std::uint32_t patience = options.Number("patience-ms", 600'000);
  const std::uint32_t result_bytes =
      options.Number("result-bytes", WHO_WORDS * 4);

  std::vector<double> wall;
  std::vector<double> simulated;
  std::uint32_t status = 0;

  socpuppet::Registry registry = socpuppet::BuiltinComponents();
  registry.Add("hexagon_engine", [&](const char* name, socpuppet::Parameters&) {
    auto module =
        std::make_unique<spike::HexagonEngine>(name, choices, program);
    std::vector<socpuppet::Port> ports{
        socpuppet::InitiatorPort("local", module->local),
        socpuppet::TargetPort("cpu", module->cpu),
        socpuppet::WireSourcePort("irq", module->irq),
    };
    return socpuppet::Instance{.module = std::move(module),
                               .ports = std::move(ports)};
  });
  AddLineWatcher(registry, "line_watcher");
  LineWatcher* watcher = nullptr;
  AddBusDriver(registry, "script", [&](BusDriver& bus) {
    // The core is out of reset and asleep by then.
    bus.WaitFor(sc_core::sc_time(1, sc_core::SC_MS));
    for (std::uint32_t round = 0; round < rounds; ++round) {
      const Clock::time_point rung = Clock::now();
      const sc_core::sc_time at = sc_core::sc_time_stamp();
      bus.Write32(kDoorbell + spike::kDoorbellDescriptorLow, kListHead);
      bus.Write32(kDoorbell + spike::kDoorbellInterruptEnable,
                  spike::kDoorbellStatusDone | spike::kDoorbellStatusError);
      bus.Write32(kDoorbell + spike::kDoorbellCommand,
                  spike::kDoorbellCommandMatmul);
      watcher->WaitForRises(static_cast<int>(round) + 1,
                            sc_core::sc_time(patience, sc_core::SC_MS));
      wall.push_back(MillisecondsSince(rung));
      simulated.push_back((sc_core::sc_time_stamp() - at).to_seconds() * 1e3);
      status = bus.Read32(kDoorbell + spike::kDoorbellStatus);
      bus.Write32(kDoorbell + spike::kDoorbellStatus, status);
      bus.WaitFor(sc_core::sc_time(1, sc_core::SC_MS));
    }
    sc_core::sc_stop();
  });

  socpuppet::Platform platform{registry};
  platform.SetQuantum(
      sc_core::sc_time(options.Number("quantum-us", 100), sc_core::SC_US));
  platform.Add("bus", "router",
               {{"inputs", 2},
                {"outputs", 2},
                {"out0.base", 0},
                {"out0.size", kRam},
                {"out1.base", kDoorbell},
                {"out1.size", 0x1000}});
  platform.Add("ram", "memory", {{"size", kRam}});
  platform.Add("engine", "hexagon_engine");
  platform.Add("watcher", "line_watcher");
  if (host == "script") {
    platform.Add("host", host);
  } else {
    platform.Add("host", host, {{"xlen", 64}, {"reset_vector", kHostProgram}});
  }
  platform.Bind("host.socket", "bus.target");
  platform.Bind("engine.local", "bus.in1");
  platform.Bind("bus.out0", "ram.socket");
  platform.Bind("bus.out1", "engine.cpu");
  platform.Bind("engine.irq", "watcher.line");
  watcher = &platform.ModuleAt<LineWatcher>("watcher");
  platform.Elaborate();

  const auto put = [&](std::uint64_t address, std::span<const std::byte> data) {
    if (!platform.DebugWrite("bus.out0", address, data)) {
      throw std::runtime_error("The operands do not fit the card's memory");
    }
  };
  std::array<std::uint32_t, TENSOR_DESCRIPTOR_SIZE / 4> step{};
  const auto word = [&](std::uint32_t offset) -> std::uint32_t& {
    return step.at(offset / 4);
  };
  word(TENSOR_DESCRIPTOR_OPERATION) =
      options.Number("operation", OPERATION_WHO);
  word(TENSOR_DESCRIPTOR_RESULT_ADDRESS) = kC;
  word(TENSOR_DESCRIPTOR_RESULT_LENGTH) = result_bytes;
  const std::array<std::string, 2> names{"a", "b"};
  const std::array<std::uint64_t, 2> places{kA, kB};
  for (std::size_t each = 0; each < names.size(); ++each) {
    const std::string path = options.Text(names.at(each), "");
    if (path.empty()) continue;
    const std::vector<std::byte> bytes = FileOf(path);
    put(places.at(each), bytes);
    const auto index = static_cast<std::uint32_t>(each) * 4;
    word(TENSOR_DESCRIPTOR_OPERAND_ADDRESS + index) =
        static_cast<std::uint32_t>(places.at(each));
    word(TENSOR_DESCRIPTOR_OPERAND_LENGTH + index) =
        static_cast<std::uint32_t>(bytes.size());
    ++word(TENSOR_DESCRIPTOR_OPERANDS);
  }
  word(TENSOR_DESCRIPTOR_PARAMETER) = options.Number("m", 0);
  word(TENSOR_DESCRIPTOR_PARAMETER + 4) = options.Number("k", 0);
  word(TENSOR_DESCRIPTOR_PARAMETER + 8) = options.Number("n", 0);
  word(TENSOR_DESCRIPTOR_PARAMETER + 12) = choices.threads;
  put(kList, BytesOf(step));
  put(kListHead, BytesOf(std::array<std::uint32_t, 2>{1, kList}));

  std::array<std::uint32_t, 2> said{};
  if (host == "script") {
    platform.Run();
  } else {
    put(kHostProgram, BytesOf(RingAndPoll()));
    const Clock::time_point started = Clock::now();
    while (said[0] == 0 && platform.Time().to_seconds() < 600) {
      platform.Run(sc_core::sc_time(1, sc_core::SC_MS));
      platform.DebugRead("bus.out0", kHostSays,
                         std::as_writable_bytes(std::span(said)));
    }
    wall.push_back(MillisecondsSince(started));
    simulated.push_back(platform.Time().to_seconds() * 1e3);
    status = said[0];
  }

  std::vector<std::byte> result(result_bytes);
  platform.DebugRead("bus.out0", kC, result);
  const std::string out = options.Text("out", "");
  if (!out.empty()) {
    std::ofstream(out, std::ios::binary)
        .write(reinterpret_cast<const char*>(result.data()),
               static_cast<std::streamsize>(result.size()));
  }
  std::array<std::uint32_t, 2> crash{};
  platform.DebugRead("bus.out0", kCrash,
                     std::as_writable_bytes(std::span(crash)));

  const auto list = [](const std::vector<double>& numbers) {
    std::string text;
    for (const double number : numbers) {
      text += (text.empty() ? "" : ", ") + std::to_string(number);
    }
    return "[" + text + "]";
  };
  std::cout << "{\"wall_ms\": " << list(wall)
            << ", \"simulated_ms\": " << list(simulated)
            << ", \"status\": " << status << ", \"polls\": " << said[1]
            << ", \"crash_ssr\": " << crash[0] << ", \"crash_pc\": " << crash[1]
            << "}" << std::endl;
  return status == spike::kDoorbellStatusDone ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
  socpuppet::InitLogging(false);
  int failed = 1;
  try {
    Options options{argc, argv};
    failed = Bench(options);
  } catch (const std::exception& error) {
    std::cerr << "hexagon_engine_bench: " << error.what() << '\n';
  }
  // QEMU's threads, if it has any, are not waited for.
  std::cout.flush();
  std::_Exit(failed);
}
