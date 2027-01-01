#include "socpuppet/models/builtin_components.h"

#include <cstddef>
#include <cstdint>
#include <limits>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <scc/router.h>

#include "socpuppet/core/socket_pipe.h"
#include "socpuppet/core/time.h"
#include "socpuppet/models/accelerator_frontend.h"
#include "socpuppet/models/aplic.h"
#include "socpuppet/models/behavioral_nvme.h"
#include "socpuppet/models/bus_isolator.h"
#include "socpuppet/models/d2d_link.h"
#include "socpuppet/models/dbt_rise_cpu.h"
#include "socpuppet/models/dma_engine.h"
#if SOCPUPPET_HAS_DSP_CORE
#include "socpuppet/models/dsp_core.h"
#include "socpuppet/models/dsp_engine.h"
#endif
#include "socpuppet/models/flash_controller.h"
#include "socpuppet/models/gpio.h"
#include "socpuppet/models/i2c_controller.h"
#include "socpuppet/models/ideal_nand.h"
#include "socpuppet/models/imsic.h"
#include "socpuppet/models/iommu.h"
#include "socpuppet/models/machine_timer.h"
#include "socpuppet/models/memory.h"
#include "socpuppet/models/memory_error_log.h"
#include "socpuppet/models/msi_receiver.h"
#include "socpuppet/models/ns16550.h"
#include "socpuppet/models/nvme_frontend.h"
#include "socpuppet/models/pass_through_link.h"
#include "socpuppet/models/pcie_endpoint.h"
#include "socpuppet/models/pcie_link_extensions.h"
#include "socpuppet/models/pcie_root_complex.h"
#include "socpuppet/models/pcie_switch.h"
#include "socpuppet/models/process_bridge_end.h"
#if SOCPUPPET_HAS_PCIEM
#include "socpuppet/core/pciem_device.h"
#include "socpuppet/models/pciem_host.h"
#endif
#include "socpuppet/models/plic.h"
#if SOCPUPPET_HAS_QBOX
#include "socpuppet/models/qbox_cpu.h"
#endif
#include "socpuppet/models/rom.h"
#include "socpuppet/models/rtc.h"
#include "socpuppet/models/scale_up_forwarder.h"
#include "socpuppet/models/scale_up_port.h"
#include "socpuppet/models/scale_up_switch.h"
#include "socpuppet/models/scripted_bus_master.h"
#include "socpuppet/models/spi_flash.h"
#if SOCPUPPET_HAS_VFIO_USER
#include "socpuppet/core/vfio_user_device.h"
#include "socpuppet/models/vfio_user_host.h"
#endif
#include "socpuppet/models/system_controller.h"
#include "socpuppet/models/tensor_engine.h"
#include "socpuppet/models/virtio_9p.h"
#include "socpuppet/models/virtio_blk.h"
#include "socpuppet/models/virtio_console.h"
#include "socpuppet/models/virtio_fs.h"
#include "socpuppet/models/virtio_net.h"
#include "socpuppet/models/virtio_rng.h"
#include "socpuppet/models/watchdog.h"
#include "socpuppet/platform/port.h"
#include "socpuppet/platform/registry.h"
#include "socpuppet/platform/slots.h"

namespace socpuppet {

static_assert(AplicSlot<Aplic>);
static_assert(IommuSlot<Iommu>);
static_assert(MemorySlot<Memory>);
static_assert(MemorySlot<Rom>);
static_assert(VirtioDeviceSlot<Virtio9p>);
static_assert(VirtioDeviceSlot<VirtioBlk>);
static_assert(VirtioDeviceSlot<VirtioConsole>);
static_assert(VirtioDeviceSlot<VirtioFs>);
static_assert(VirtioDeviceSlot<VirtioNet>);
static_assert(VirtioDeviceSlot<VirtioRng>);
static_assert(WatchdogSlot<Watchdog>);
static_assert(LinkEndpointSlot<PassThroughLinkEndpoint>);
static_assert(LinkEndpointSlot<D2dLinkEndpoint>);
static_assert(UartSlot<Ns16550>);
static_assert(MachineTimerSlot<MachineTimer>);
static_assert(InterruptControllerSlot<Plic>);
static_assert(NvmeFunctionSlot<BehavioralNvme>);
static_assert(NandSlot<IdealNand>);
static_assert(CpuSlot<ScriptedBusMaster>);
static_assert(CpuSlot<DbtRiseCpu>);
#if SOCPUPPET_HAS_QBOX
static_assert(CpuSlot<QboxCpu>);
#endif

namespace {

// A port for each end of the links to a PCIe component's devices. Device 0's
// link is "to_device" and "from_device", as it was when a root complex had
// room for one, and each after it has its number: "to_device1",
// "from_device1".
void AddLinksToDevices(std::vector<Port>& ports, auto& module, bool required) {
  for (std::size_t device = 0; device < module.to_device.size(); ++device) {
    const std::string number = device == 0 ? "" : std::to_string(device);
    ports.push_back(InitiatorPort("to_device" + number,
                                  module.to_device[device], required));
    ports.push_back(TargetPort("from_device" + number,
                               module.from_device[device], required));
  }
}

// The ports of a RISC-V hart here: the bus, `time` from a machine timer,
// `csr` to an IMSIC, and the interrupt and reset inputs. Both CPUs have
// them.
template <typename Hart>
std::vector<Port> HartPorts(Hart& hart) {
  return {
      InitiatorPort("socket", hart.socket),
      InitiatorPort("time", hart.time, /*required=*/false),
      InitiatorPort("csr", hart.csr, /*required=*/false),
      WireSinkPort("irq", hart.irq),
      WireSinkPort("timer_irq", hart.timer_irq),
      WireSinkPort("supervisor_irq", hart.supervisor_irq),
      WireSinkPort("reset", hart.reset),
  };
}

// The highest interrupt identity an IMSIC's files may have. The AIA
// specification starts at 63 and stops at 2047.
constexpr Within kInterruptIdentities{.least = 63, .most = 2047};

// A number that cannot be zero, for a rate that is divided by: a link
// carrying no bytes in a nanosecond would never carry anything. A time of
// zero means something, so no latency or training time has a range.
constexpr Within kAtLeastOne{.least = 1};

// How many wires a process bridge's end may have each way. Nothing in a
// wire's message sets it (its number is 64 bits): it is a sane bound, as
// the other counts have.
constexpr Within kProcessBridgeWires{.most = 64};

// The links whose extensions a process bridge's end may carry, by the
// number its `extensions` parameter gives (sp.ProcessBridgeEnd has their
// names): none, a PCIe link's, or a scale-up link's.
constexpr std::uint64_t kLinksWithExtensions = 3;
ProcessBridgeExtensions ExtensionsOfLink(std::uint64_t link) {
  switch (link) {
    case 1:
      return PcieLinkExtensions();
    case 2:
      return ScaleUpLinkExtensions();
    default:
      return {};
  }
}

// A MAC address, as a 48-bit number with its first byte highest.
constexpr Within kMacAddresses{.most = (std::uint64_t{1} << 48U) - 1};

// The address a virtio network device has unless it is given one,
// 02:00:5e:00:53:01: locally administered (the second-lowest bit of the
// first byte is set), so it is no manufacturer's. Python's VirtioNet has
// the same default.
constexpr std::uint64_t kVirtioNetMac = 0x0200'5E00'5301;

// How many 512-byte sectors a virtio disk may have: at least one, and no
// more than the bytes of them can be counted in 64 bits.
constexpr Within kDiskSectors{
    .least = 1,
    .most = std::numeric_limits<std::uint64_t>::max() / 512,
};

// What a NAND chip's geometry is made of: counts that a controller reads
// from 32-bit registers, and none of which can be nothing.
constexpr Within kNandCount{.least = 1, .most = 0xFFFF'FFFF};
// A flash holds a byte at the least, and at the most what three address
// bytes reach: 16 MiB. That its size is a power of two, as the chip needs,
// is the Python component's to check: a range cannot say it.
constexpr Within kFlashSize{.least = 1, .most = 0x100'0000};

}  // namespace

Registry BuiltinComponents() {
  Registry registry;
  registry.Add("aplic", [](const char* name, Parameters& parameters) {
    auto module =
        std::make_unique<Aplic>(name, parameters.Optional("messages_to", 0));
    std::vector<Port> ports{
        TargetPort("socket", module->socket),
        InitiatorPort("msi", module->msi),
    };
    AddNumberedPorts(ports, "source", 1, module->sources, WireSinkPort);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("behavioral_nvme", [](const char* name, Parameters& parameters) {
    const std::uint64_t vectors =
        parameters.Required("vectors", kInterruptVectors);
    auto module = std::make_unique<BehavioralNvme>(
        name, parameters.Required("blocks"), vectors,
        parameters.Optional("serial_number", 0));
    std::vector<Port> ports{
        TargetPort("bar0", module->bar0),
        InitiatorPort("dma", module->dma),
    };
    // A host need not use every vector, so a line may be left unconnected.
    AddNumberedPorts(ports, "irq", 0, module->irq,
                     [](std::string port, sc_core::sc_out<bool>& line) {
                       return WireSourcePort(std::move(port), line,
                                             /*required=*/false);
                     });
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  // How DBT-RISE runs the core is the build's to say, in
  // SOCPUPPET_DBT_RISE_DEFAULT_BACKEND (cmake/Dependencies.cmake). It is not
  // a parameter because a parameter here is a number, and a backend a name.
  registry.Add("dbt_rise_cpu", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<DbtRiseCpu>(
        name, parameters.Required("xlen"), parameters.Required("reset_vector"),
        static_cast<std::uint16_t>(
            parameters.Optional("gdb_port", 0, kFitsIn16Bits)),
        DbtRiseCpuExtras{
            .floating_point = parameters.Optional("floating_point", 0) != 0,
            .supervisor_mode = parameters.Optional("supervisor_mode", 0) != 0,
        },
        /*backend=*/std::nullopt);
    std::vector<Port> ports = HartPorts(*module);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  // QBox's CPU is QEMU's, which is GPL, so it is built only by whoever
  // asks for it (tools/build_qbox.py). The name is here either way, so that
  // a build without it says how to get one.
#if SOCPUPPET_HAS_QBOX
  registry.Add("qbox_cpu", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<QboxCpu>(
        name, parameters.Required("xlen"), parameters.Required("reset_vector"),
        static_cast<std::uint16_t>(
            parameters.Optional("gdb_port", 0, kFitsIn16Bits)));
    std::vector<Port> ports = HartPorts(*module);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
#else
  registry.Add("qbox_cpu", [](const char*, Parameters&) -> Instance {
    throw std::invalid_argument(
        "This build of socpuppet has no qbox_cpu. Build QBox with "
        "tools/build_qbox.py, then socpuppet with `cmake --preset qbox`, "
        "which sets SOCPUPPET_QBOX_DIR to where the tool installs it.");
  });
#endif
  // QBox's too, in a QBox built with it, and the name is here either way.
#if SOCPUPPET_HAS_DSP_CORE
  registry.Add("dsp_core", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<DspCore>(
        name,
        DspCoreConfig{
            .reset_vector = static_cast<std::uint32_t>(
                parameters.Required("reset_vector", kFitsIn32Bits)),
            .interrupt_controller = static_cast<std::uint32_t>(
                parameters.Required("interrupt_controller", kFitsIn32Bits)),
        });
    std::vector<Port> ports{
        InitiatorPort("socket", module->socket),
        WireSinkPort("reset", module->reset),
    };
    AddNumberedPorts(ports, "irq", 0, module->irq, WireSinkPort);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("dsp_engine", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<DspEngine>(
        name, DspEngineMemory{
                  .address = static_cast<std::uint32_t>(
                      parameters.Required("memory_base", kFitsIn32Bits)),
                  .length = static_cast<std::uint32_t>(
                      parameters.Required("memory_size", kFitsIn32Bits)),
              });
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("local", module->local),
        InitiatorPort("remote", module->remote, /*required=*/false),
        WireSourcePort("irq", module->irq, /*required=*/false),
        WireSinkPort("reset", module->reset),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
#else
  for (const std::string name : {"dsp_core", "dsp_engine"}) {
    registry.Add(name, [name](const char*, Parameters&) -> Instance {
      throw std::invalid_argument(
          "This build of socpuppet has no " + name +
          ". Build QBox with `tools/build_qbox.py --dsp`, then socpuppet with "
          "`cmake --preset qbox`, which sets SOCPUPPET_QBOX_DIR to where the "
          "tool installs it (docs/models/dsp-core.md).");
    });
  }
#endif
  // pciem is GPL-2.0-only, so a real host is built only by whoever asks
  // for it (tools/build_pciem.py). The name is here either way, so that a
  // build without it says how to get one.
#if SOCPUPPET_HAS_PCIEM
  AddPciemHost(registry, "pciem_host", OpenPciemDevice);
#else
  registry.Add("pciem_host", [](const char*, Parameters&) -> Instance {
    throw std::invalid_argument(
        "This build of socpuppet has no pciem_host. Build pciem's module "
        "with tools/build_pciem.py, then socpuppet with `cmake --preset "
        "pciem`, which sets SOCPUPPET_PCIEM_DIR to where the tool puts it.");
  });
#endif
  // libvfio-user is Linux's alone, and built from source by whoever asks
  // for a QEMU guest as the host (tools/build_vfio_user.py). The name is
  // here either way, so that a build without it says how to get one.
#if SOCPUPPET_HAS_VFIO_USER
  AddVfioUserHost(registry, "vfio_user_host", OpenVfioUserDevice);
#else
  registry.Add("vfio_user_host", [](const char*, Parameters&) -> Instance {
    throw std::invalid_argument(
        "This build of socpuppet has no vfio_user_host. Build libvfio-user "
        "with tools/build_vfio_user.py, then socpuppet with `cmake --preset "
        "vfio-user`, which sets SOCPUPPET_VFIO_USER_DIR to where the tool "
        "installs it.");
  });
#endif
  registry.Add("dma_engine", [](const char* name, Parameters&) {
    auto module = std::make_unique<DmaEngine>(name);
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("host", module->host),
        InitiatorPort("local", module->local),
        // Firmware may poll the status and leave the
        // line alone.
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("memory_error_log", [](const char* name, Parameters&) {
    auto module = std::make_unique<MemoryErrorLog>(name);
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        // Firmware may poll the status and leave the line alone.
        WireSourcePort("irq", module->irq, /*required=*/false),
        WireSinkPort("reset", module->reset),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("tensor_engine", [](const char* name, Parameters&) {
    auto module = std::make_unique<TensorEngine>(name);
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("local", module->local),
        // A card with no scale-up port: a step for a peer is refused.
        InitiatorPort("remote", module->remote, /*required=*/false),
        // Firmware may poll the status and leave the line alone.
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
        WireSinkPort("reset", module->reset),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("scale_up_forwarder", [](const char* name,
                                        Parameters& parameters) {
    auto module = std::make_unique<ScaleUpForwarder>(
        name,
        static_cast<std::uint32_t>(parameters.Required(
            "neighbours",
            {.least = 1, .most = ScaleUpForwarderLogic::kMostPorts - 1})),
        Nanoseconds(parameters.Optional("training_ns", 1'000)));
    std::vector<Port> ports{
        // A forwarder no host reaches trains its links, and routes nothing.
        TargetPort("host", module->host, /*required=*/false),
        // A host may look at the ports instead.
        WireSourcePort("irq0", module->irq[0], /*required=*/false),
        WireSinkPort("reset", module->reset),
    };
    // A port with nothing at its far end may be left unconnected: a chip at
    // the edge of what is built.
    for (std::size_t port = 0; port < module->from_port.size(); ++port) {
      const std::string number = std::to_string(port);
      ports.push_back(TargetPort("from_port" + number, module->from_port[port],
                                 /*required=*/false));
      ports.push_back(InitiatorPort("to_port" + number, module->to_port[port],
                                    /*required=*/false));
    }
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("scale_up_port", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<ScaleUpPort>(
        name, Nanoseconds(parameters.Optional("training_ns", 1'000)));
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        // A card's engine may never reach a peer.
        TargetPort("engine", module->engine, /*required=*/false),
        // With no switch at the far end, training finds nobody there.
        InitiatorPort("link", module->link, /*required=*/false),
        TargetPort("from_link", module->from_link, /*required=*/false),
        InitiatorPort("local", module->local),
        // Firmware may poll the status and leave the line alone.
        WireSourcePort("irq", module->irq, /*required=*/false),
        WireSinkPort("reset", module->reset),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("scale_up_switch", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<ScaleUpSwitch>(
        name, static_cast<std::uint32_t>(parameters.Required(
                  "port_count",
                  {.least = 1, .most = ScaleUpSwitchLogic::kMostPorts})));
    // A switch nobody manages trains its links, and routes nothing.
    std::vector<Port> ports{
        TargetPort("host", module->host, /*required=*/false),
        // Its manager may look at the ports instead.
        WireSourcePort("irq0", module->irq[0], /*required=*/false),
    };
    // A port with nothing at its far end may be left unconnected.
    for (std::size_t port = 0; port < module->from_port.size(); ++port) {
      const std::string number = std::to_string(port);
      ports.push_back(TargetPort("from_port" + number, module->from_port[port],
                                 /*required=*/false));
      ports.push_back(InitiatorPort("to_port" + number, module->to_port[port],
                                    /*required=*/false));
    }
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("flash_controller", [](const char* name, Parameters&) {
    auto module = std::make_unique<FlashController>(name);
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("local", module->local),
        InitiatorPort("nand", module->nand),
        // Firmware may poll the status and leave the line alone.
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("i2c_controller", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<I2cController>(
        name, parameters.Required("clock_hz", kAtLeastOne));
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        // Firmware may poll the status and leave the line alone.
        WireSourcePort("irq", module->irq, /*required=*/false),
        WireSinkPort("reset", module->reset),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("ideal_nand", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<IdealNand>(
        name, NandGeometry{
                  .page_size = static_cast<std::uint32_t>(
                      parameters.Required("page_size", kNandCount)),
                  .pages_per_block = static_cast<std::uint32_t>(
                      parameters.Required("pages_per_block", kNandCount)),
                  .blocks = static_cast<std::uint32_t>(
                      parameters.Required("blocks", kNandCount)),
              });
    std::vector<Port> ports{TargetPort("socket", module->socket)};
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("iommu", [](const char* name, Parameters&) {
    auto module = std::make_unique<Iommu>(name);
    std::vector<Port> ports{
        TargetPort("socket", module->socket),
        TargetPort("target", module->target),
        InitiatorPort("initiator", module->initiator),
        WireSourcePort("irq", module->irq, /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("imsic", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<Imsic>(
        name, static_cast<std::uint32_t>(
                  parameters.Required("identities", kInterruptIdentities)));
    // The supervisor's page and line are for a platform whose firmware
    // leaves machine mode, and one that never does has no use for them.
    // `csr` has to go to a hart: a file can only be switched on through
    // it, so with nothing there no message would ever interrupt.
    std::vector<Port> ports{
        TargetPort("machine", module->machine),
        TargetPort("supervisor", module->supervisor, /*required=*/false),
        TargetPort("csr", module->csr),
        WireSourcePort("irq", module->irq),
        WireSourcePort("supervisor_irq", module->supervisor_irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("machine_timer", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<MachineTimer>(
        name, parameters.Required("frequency_hz", {.least = 1}));
    std::vector<Port> ports{
        TargetPort("socket", module->socket),
        // A hart that never reads `time` has no use
        // for it.
        TargetPort("time", module->time,
                   /*required=*/false),
        WireSourcePort("irq", module->irq),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("memory", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<Memory>(name, parameters.Required("size"));
    std::vector<Port> ports{TargetPort("socket", module->socket)};
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("msi_receiver", [](const char* name, Parameters&) {
    auto module = std::make_unique<MsiReceiver>(name);
    std::vector<Port> ports{
        TargetPort("socket", module->socket),
        WireSourcePort("irq", module->irq),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("ns16550", [](const char* name, Parameters&) {
    auto module = std::make_unique<Ns16550>(name);
    std::vector<Port> ports{
        TargetPort("socket", module->socket),
        // A console that is polled leaves the line
        // alone.
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("accelerator_frontend", [](const char* name,
                                          Parameters& parameters) {
    const bool reports_errors = parameters.Optional("errors", 0) != 0;
    auto module = std::make_unique<AcceleratorFrontend>(
        name,
        AcceleratorFrontendLogic::Straps{
            .serial_number = static_cast<std::uint32_t>(
                parameters.Optional("serial_number", 0, kFitsIn32Bits)),
            .memory_size = static_cast<std::uint32_t>(
                parameters.Optional("memory_size", 0, kFitsIn32Bits)),
            .forwarder_offset = static_cast<std::uint32_t>(
                parameters.Optional("forwarder_offset", 0, kFitsIn32Bits)),
            .boots_from_host = parameters.Optional("boots_from_host", 0) != 0,
            .channels = static_cast<std::uint32_t>(parameters.Optional(
                "channels", 0,
                {.most = AcceleratorFrontendLogic::kMostChannels})),
            .reports_errors = reports_errors,
            .engines = static_cast<std::uint32_t>(parameters.Optional(
                "engines", 0,
                {.most = AcceleratorFrontendLogic::kMostEngines})),
            .has_telemetry = parameters.Optional("telemetry", 0) != 0,
        });
    std::vector<Port> ports{
        TargetPort("bar0", module->bar0),
        TargetPort("cpu", module->cpu),
        // Firmware may poll the status and leave the line alone.
        WireSourcePort("cpu_irq", module->cpu_irq, /*required=*/false),
        // A card whose host never resets it may leave this alone.
        WireSourcePort("card_reset", module->card_reset, /*required=*/false),
    };
    // A host may poll a response ring instead.
    AddNumberedPorts(ports, "irq", 0, module->irq,
                     [](std::string port, sc_core::sc_out<bool>& line) {
                       return WireSourcePort(std::move(port), line,
                                             /*required=*/false);
                     });
    if (reports_errors) {
      // The last line is no channel's: it is for the card's events.
      ports.back().name = "event_irq";
      // A card may have no watchdog.
      ports.push_back(WireSinkPort("bite", module->bite));
    }
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("nvme_frontend", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<NvmeFrontend>(
        name, parameters.Required("vectors", kInterruptVectors));
    std::vector<Port> ports{
        TargetPort("bar0", module->bar0),
        InitiatorPort("dma", module->dma),
        TargetPort("cpu", module->cpu),
        // Firmware may poll the status and leave the
        // line alone.
        WireSourcePort("cpu_irq", module->cpu_irq,
                       /*required=*/false),
    };
    // A host need not use every vector, so a line may be left unconnected.
    AddNumberedPorts(ports, "irq", 0, module->irq,
                     [](std::string port, sc_core::sc_out<bool>& line) {
                       return WireSourcePort(std::move(port), line,
                                             /*required=*/false);
                     });
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("bus_isolator", [](const char* name, Parameters&) {
    auto module = std::make_unique<BusIsolator>(name);
    std::vector<Port> ports{
        TargetPort("target", module->target),
        InitiatorPort("initiator", module->initiator),
        WireSinkPort("isolate", module->isolate),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  // One end of a link. The die's side may be left unconnected in either
  // direction; the peer side must be bound to the other endpoint.
  registry.Add("pass_through_link_endpoint", [](const char* name, Parameters&) {
    auto module = std::make_unique<PassThroughLinkEndpoint>(name);
    std::vector<Port> ports{
        TargetPort("target", module->target, /*required=*/false),
        InitiatorPort("initiator", module->initiator, /*required=*/false),
        InitiatorPort("peer_initiator", module->peer_initiator),
        TargetPort("peer_target", module->peer_target),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  // One end of the real link. Its mainband and sideband peer sides must
  // be bound to the other end; everything on its own die's side is
  // optional, because a die may only send, only receive, or leave the
  // link's registers unmapped.
  registry.Add(
      "d2d_link_endpoint", [](const char* name, Parameters& parameters) {
        auto module = std::make_unique<D2dLinkEndpoint>(
            name, Nanoseconds(parameters.Optional("latency_ns", 20)),
            parameters.Optional("bytes_per_ns", 16, kAtLeastOne),
            Nanoseconds(parameters.Optional("training_ns", 1'000'000)));
        std::vector<Port> ports{
            TargetPort("target", module->target, /*required=*/false),
            InitiatorPort("initiator", module->initiator, /*required=*/false),
            InitiatorPort("peer_initiator", module->peer_initiator),
            TargetPort("peer_target", module->peer_target),
            TargetPort("sideband", module->sideband, /*required=*/false),
            InitiatorPort("sideband_peer_initiator",
                          module->sideband_peer_initiator),
            TargetPort("sideband_peer_target", module->sideband_peer_target),
            WireSourcePort("reset", module->reset, /*required=*/false),
            WireSourcePort("irq", module->irq, /*required=*/false),
        };
        return Instance{.module = std::move(module), .ports = std::move(ports)};
      });
  registry.Add("pcie_endpoint", [](const char* name, Parameters& parameters) {
    const std::uint64_t vectors =
        parameters.Required("vectors", kInterruptVectors);
    auto module = std::make_unique<PcieEndpoint>(
        name,
        PcieEndpointRegisters::Identity{
            .vendor_id = static_cast<std::uint16_t>(
                parameters.Required("vendor_id", kFitsIn16Bits)),
            .device_id = static_cast<std::uint16_t>(
                parameters.Required("device_id", kFitsIn16Bits)),
            .class_code = static_cast<std::uint32_t>(
                parameters.Required("class_code", kFitsIn24Bits)),
        },
        parameters.Required("function_size"), vectors);
    std::vector<Port> ports{
        TargetPort("from_host", module->from_host),
        InitiatorPort("to_host", module->to_host),
        InitiatorPort("bar0", module->bar0),
        // A function that does no DMA leaves it unconnected.
        TargetPort("dma", module->dma, /*required=*/false),
    };
    AddNumberedPorts(ports, "irq", 0, module->irq, WireSinkPort);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  // 🧵 One end of a process bridge: its pipe is the connected local socket
  // numbered `socket`, which it takes and closes, or else the pipe handed
  // over as `handed_pipe` (PipesHandedOverInThisProcess()); `extensions` is
  // the link whose extensions it carries (ExtensionsOfLink); `wires` is how
  // many wires it has each way. Its ends wait in
  // ProcessBridgesOfThisProcess().
  registry.Add("process_bridge_end", [](const char* name,
                                        Parameters& parameters) {
    constexpr std::uint64_t kNone = std::numeric_limits<std::uint64_t>::max();
    constexpr Within kNumbers{.most = std::numeric_limits<int>::max()};
    const std::uint64_t handed =
        parameters.Optional("handed_pipe", kNone, kNumbers);
    std::unique_ptr<ProcessBridgePipe> pipe =
        handed == kNone
            ? std::make_unique<SocketPipe>(
                  static_cast<int>(parameters.Required("socket", kNumbers)))
            : PipesHandedOverInThisProcess().Take(static_cast<int>(handed));
    const std::uint64_t link = parameters.Optional(
        "extensions", 0, {.most = kLinksWithExtensions - 1});
    const std::uint64_t wires =
        parameters.Optional("wires", 0, kProcessBridgeWires);
    auto module = std::make_unique<ProcessBridgeEnd>(
        name, std::move(pipe), ProcessBridgesOfThisProcess(),
        ExtensionsOfLink(link), wires);
    std::vector<Port> ports{
        TargetPort("target", module->target, /*required=*/false),
        InitiatorPort("initiator", module->initiator, /*required=*/false),
    };
    AddNumberedPorts(ports, "wire_in", 0, module->wire_in, WireSinkPort);
    AddNumberedPorts(ports, "wire_out", 0, module->wire_out,
                     [](std::string port, sc_core::sc_out<bool>& line) {
                       return WireSourcePort(std::move(port), line,
                                             /*required=*/false);
                     });
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("pcie_root_complex", [](const char* name,
                                       Parameters& parameters) {
    // With "root_ports" not 0, each device is beneath a root port of its
    // own.
    auto module = std::make_unique<PcieRootComplex>(
        name, parameters.Required("mmio_base"),
        parameters.Optional(
            "devices", 1, {.least = 1, .most = PcieRootComplex::kMostDevices}),
        parameters.Optional("root_ports", 0) != 0
            ? PcieRootComplex::Topology::kRootPorts
            : PcieRootComplex::Topology::kFlat);
    std::vector<Port> ports{
        TargetPort("ecam", module->ecam),
        TargetPort("mmio", module->mmio),
        InitiatorPort("dma", module->dma),
    };
    AddLinksToDevices(ports, *module, /*required=*/true);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("pcie_switch", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<PcieSwitch>(
        name, parameters.Required(
                  "devices", {.least = 1, .most = PcieSwitch::kMostDevices}));
    std::vector<Port> ports{
        TargetPort("from_host", module->from_host),
        InitiatorPort("to_host", module->to_host),
    };
    // A downstream port may have nothing beneath it.
    AddLinksToDevices(ports, *module, /*required=*/false);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  // Its sources are ports "source1" to "source31", numbered as the PLIC
  // numbers them.
  registry.Add("plic", [](const char* name, Parameters&) {
    auto module = std::make_unique<Plic>(name);
    std::vector<Port> ports{
        TargetPort("socket", module->socket),
        WireSourcePort("irq", module->irq),
        WireSinkPort("reset", module->reset),
    };
    AddNumberedPorts(ports, "source", 1, module->sources, WireSinkPort);
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("rom", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<Rom>(name, parameters.Required("size"));
    std::vector<Port> ports{TargetPort("socket", module->socket)};
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("scripted_bus_master", [](const char* name, Parameters&) {
    auto module = std::make_unique<ScriptedBusMaster>(name);
    std::vector<Port> ports{
        InitiatorPort("socket", module->socket),
        WireSinkPort("irq", module->irq),
        WireSinkPort("timer_irq", module->timer_irq),
        WireSinkPort("reset", module->reset),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add(
      "system_controller", [](const char* name, Parameters& parameters) {
        auto module = std::make_unique<SystemController>(
            name,
            static_cast<std::uint32_t>(
                parameters.Optional("die", 0, kFitsIn32Bits)),
            static_cast<std::uint32_t>(
                parameters.Optional("boot_address", 0, kFitsIn32Bits)));
        std::vector<Port> ports{
            TargetPort("socket", module->socket),
            WireSinkPort("hold", module->hold),
            WireSinkPort("bite", module->bite),
            WireSourcePort("reset", module->reset),
        };
        return Instance{.module = std::move(module), .ports = std::move(ports)};
      });
  registry.Add("spi_flash", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<SpiFlash>(
        name, parameters.Required("size", kFlashSize),
        parameters.Required("clock_hz", kAtLeastOne));
    // A CPU whose boot ROM reads the window, and which drives nothing else,
    // needs the controller's registers nowhere on its bus.
    std::vector<Port> ports{
        TargetPort("socket", module->socket, /*required=*/false),
        TargetPort("xip", module->xip),
        WireSourcePort("irq", module->irq, /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("virtio_blk", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<VirtioBlk>(
        name, parameters.Required("blocks", kDiskSectors));
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("dma", module->dma),
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("virtio_console", [](const char* name, Parameters&) {
    auto module = std::make_unique<VirtioConsole>(name);
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("dma", module->dma),
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("virtio_9p", [](const char* name, Parameters&) {
    auto module = std::make_unique<Virtio9p>(name);
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("dma", module->dma),
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("virtio_fs", [](const char* name, Parameters&) {
    auto module = std::make_unique<VirtioFs>(name);
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("dma", module->dma),
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("virtio_net", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<VirtioNet>(
        name, parameters.Optional("mac", kVirtioNetMac, kMacAddresses));
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("dma", module->dma),
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("virtio_rng", [](const char* name, Parameters& parameters) {
    auto module =
        std::make_unique<VirtioRng>(name, parameters.Optional("seed", 1));
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        InitiatorPort("dma", module->dma),
        // A driver may poll the used ring and leave
        // the line alone.
        WireSourcePort("irq", module->irq,
                       /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("gpio", [](const char* name, Parameters&) {
    auto module = std::make_unique<Gpio>(name);
    std::vector<Port> ports{TargetPort("socket", module->socket)};
    // A board need not bring out every pin's interrupt.
    AddNumberedPorts(ports, "irq", 0, module->irq,
                     [](std::string port, sc_core::sc_out<bool>& line) {
                       return WireSourcePort(std::move(port), line,
                                             /*required=*/false);
                     });
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("rtc", [](const char* name, Parameters& parameters) {
    auto module = std::make_unique<Rtc>(name, parameters.Required("time_ns"));
    std::vector<Port> ports{
        TargetPort("cpu", module->cpu),
        // Firmware that sets no alarm needs no line.
        WireSourcePort("irq", module->irq, /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  registry.Add("watchdog", [](const char* name, Parameters&) {
    auto module = std::make_unique<Watchdog>(name);
    std::vector<Port> ports{
        TargetPort("socket", module->socket),
        WireSourcePort("irq", module->irq, /*required=*/false),
        WireSourcePort("bite", module->bite, /*required=*/false),
    };
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  // The router is SCC's (Minres SystemC-Components), not ours. This adapter
  // sizes it and loads its address map from the parameters:
  //   inputs               how many masters it takes; one if left out
  //   outputs              how many targets it routes to
  //   out<N>.base, .size   the address range routed to output N
  // An access inside a range reaches that target at its offset from the base,
  // whichever input it came in by. The first input is the port `target`, and
  // the others are `in1`, `in2` and so on.
  registry.Add("router", [](const char* name, Parameters& parameters) {
    const std::uint64_t inputs = parameters.Optional("inputs", 1);
    const std::uint64_t outputs = parameters.Required("outputs");
    auto module = std::make_unique<scc::router<32>>(name, outputs, inputs);
    module->set_warn_on_address_error(true);
    std::vector<Port> ports;
    ports.reserve(inputs + outputs);
    for (std::uint64_t index = 0; index < inputs; ++index) {
      ports.push_back(TargetPort(
          index == 0 ? std::string{"target"} : "in" + std::to_string(index),
          module->target[index]));
    }
    for (std::uint64_t index = 0; index < outputs; ++index) {
      const std::string output = "out" + std::to_string(index);
      module->set_target_range(index, parameters.Required(output + ".base"),
                               parameters.Required(output + ".size"));
      ports.push_back(InitiatorPort(output, module->initiator[index]));
    }
    return Instance{.module = std::move(module), .ports = std::move(ports)};
  });
  return registry;
}

}  // namespace socpuppet
