#include <algorithm>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <exception>
#include <functional>
#include <list>
#include <map>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <systemc>
#include <tlm>

#include "socpuppet/bindings/python_bytes.h"
#include "socpuppet/bindings/python_executor.h"
#include "socpuppet/bindings/python_i2c_device.h"
#include "socpuppet/bindings/python_lent_bytes.h"
#include "socpuppet/bindings/python_script.h"
#include "socpuppet/bindings/python_spi_device.h"
#include "socpuppet/bindings/python_tensor_operations.h"
#include "socpuppet/core/elf_image.h"
#include "socpuppet/core/pin_listener.h"
#if SOCPUPPET_HAS_SILKIT
#include "socpuppet/core/silkit_pipe.h"
#endif
#include "socpuppet/models/builtin_components.h"
#if SOCPUPPET_HAS_DSP_CORE
#include "socpuppet/models/dsp_engine.h"
#endif
#include "socpuppet/models/far_end.h"
#include "socpuppet/models/gpio.h"
#include "socpuppet/models/i2c_controller.h"
#include "socpuppet/models/ideal_nand.h"
#include "socpuppet/models/memory_error_log.h"
#include "socpuppet/models/pciem_host.h"
#include "socpuppet/models/process_bridge_end.h"
#include "socpuppet/models/run_free.h"
#include "socpuppet/models/run_in_step.h"
#include "socpuppet/models/scripted_bus_master.h"
#include "socpuppet/models/spi_flash.h"
#include "socpuppet/models/tensor_engine.h"
#include "socpuppet/models/vfio_user_host.h"
#include "socpuppet/models/virtio_9p.h"
#include "socpuppet/models/virtio_blk.h"
#include "socpuppet/models/virtio_fs.h"
#include "socpuppet/models/virtio_net.h"
#include "socpuppet/platform/errors.h"
#include "socpuppet/platform/logging.h"
#include "socpuppet/platform/platform.h"
#include "socpuppet/platform/time_conversion.h"

namespace py = pybind11;

namespace {

// The SystemC kernel is a process-wide singleton that cannot be restarted,
// so the first Platform built in a process is the only one it can have.
//
// That holds for a build that fails part-way too. The modules it had
// created are destroyed, but the kernel keeps their processes, and would
// run them on modules that are gone.
class KernelClaim {
 public:
  KernelClaim() {
    switch (State()) {
      case Kernel::kFree:
        break;
      case Kernel::kBuilding:
        throw std::runtime_error(
            "An earlier build() failed part-way, and what it had created "
            "cannot be taken out of the SystemC kernel again. So this "
            "process cannot build a Platform any more: fix the description "
            "and run it in a new process.");
      case Kernel::kBuilt:
        throw std::runtime_error(
            "A process can build only one Platform, because the SystemC "
            "kernel underneath it cannot be restarted. Build each Platform "
            "in its own process. In pytest, mark the test with "
            "@pytest.mark.platform, which does that for you (enable it with "
            "pytest_plugins = [\"socpuppet.pytest_plugin\"] in "
            "conftest.py).");
    }
    State() = Kernel::kBuilding;
  }

  // The platform this claim was taken for is complete.
  void Built() { State() = Kernel::kBuilt; }

 private:
  enum class Kernel { kFree, kBuilding, kBuilt };
  static Kernel& State() {
    static Kernel state = Kernel::kFree;
    return state;
  }
};

// `far_ends`, a `socpuppet.pump.FarEnds`, as a free run keeps up with them, or
// nothing if it is None. It has to outlive what is returned, which is called
// without Python's lock and takes it.
std::optional<socpuppet::FarEndsOutside> FarEndsOutsideFrom(
    const py::object& far_ends) {
  if (far_ends.is_none()) return std::nullopt;
  using Seconds = std::chrono::duration<double>;
  using Duration = std::chrono::steady_clock::duration;
  return socpuppet::FarEndsOutside{
      .look =
          [&far_ends] {
            py::gil_scoped_acquire acquire;
            return far_ends.attr("look")().cast<bool>();
          },
      .what_to_wait_on =
          [&far_ends] {
            py::gil_scoped_acquire acquire;
            return socpuppet::FarEndsOutside::Wait{
                .descriptors =
                    far_ends.attr("descriptors")().cast<std::vector<int>>(),
                .at_most = std::chrono::ceil<Duration>(
                    Seconds(far_ends.attr("longest_wait")().cast<double>())),
            };
          },
      .look_every = std::chrono::ceil<Duration>(
          Seconds(far_ends.attr("look_every").cast<double>())),
      .look_every_while_talking = std::chrono::ceil<Duration>(
          Seconds(far_ends.attr("look_every_while_talking").cast<double>())),
  };
}

// What Python's Platform.build() drives: the C++ platform, plus the claim
// on this process's one kernel.
struct NativePlatform {
  explicit NativePlatform(bool color_log) { socpuppet::InitLogging(color_log); }

  // Runs part of the simulation with the GIL released, so that Python
  // scripts (and other Python threads) can run while the kernel does.
  template <typename Simulate>
  void WithoutGil(Simulate simulate) {
    py::gil_scoped_release release;
    simulate();
  }

  // `answer`, a Python callable from bytes to bytes, as what a device that
  // hands its requests to an answerer calls. The device calls it from its
  // own thread process, so it runs through the executor, on Python's
  // stack.
  std::function<std::vector<std::uint8_t>(std::span<const std::uint8_t>)>
  Answerer(py::object answer) {
    py::object& kept = python_callables.emplace_back(std::move(answer));
    return [this, &kept](std::span<const std::uint8_t> request) {
      std::vector<std::uint8_t> answered;
      python_executor.Run([&] {
        const py::bytes got = kept(py::bytes(
            reinterpret_cast<const char*>(request.data()), request.size()));
        answered = socpuppet::BytesOf(std::string_view{got});
      });
      return answered;
    };
  }

  // `listener`, a Python callable taking a pin and its level, as what a
  // GPIO tells of each change. The GPIO calls it from its own thread
  // process, so it runs through the executor, on Python's stack.
  socpuppet::PinListener Listener(py::object listener) {
    py::object& kept = python_callables.emplace_back(std::move(listener));
    return [this, &kept](unsigned pin, std::optional<bool> level) {
      python_executor.Run([&] { kept(pin, level); });
    };
  }

  KernelClaim kernel_claim;  // first member: checked before any module is built
  socpuppet::Platform platform{socpuppet::BuiltinComponents()};
  socpuppet::PythonExecutor python_executor{"socpuppet_python_executor"};
  // Declared last, so the Python SPI and I2C devices, scripts, and callables
  // (answerers and listeners) are dropped first, while the GIL is held by
  // whoever is destroying this platform from Python. A flash still points
  // at its devices then, and a GPIO at its listener, but nothing calls
  // them once the run is over.
  std::list<socpuppet::PythonSpiDevice> python_spi_devices;
  std::list<socpuppet::PythonI2cDevice> python_i2c_devices;
  std::list<socpuppet::PythonScript> python_scripts;
  std::list<socpuppet::PythonTensorOperations> python_tensor_operations;
  std::list<py::object> python_callables;
};

}  // namespace

PYBIND11_MODULE(_core, m) {
  // C++ failures that have a Python exception of their own. pybind11 fixes
  // the signature of a translator: it takes the exception_ptr by value.
  // NOLINTNEXTLINE(performance-unnecessary-value-param)
  py::register_exception_translator([](std::exception_ptr failure) {
    try {
      if (failure) std::rethrow_exception(failure);
    } catch (const socpuppet::ExpectationFailed& expectation) {
      py::object type =
          py::module_::import("socpuppet.errors").attr("ExpectationFailed");
      PyErr_SetString(type.ptr(), expectation.what());
    } catch (const socpuppet::BusError& refusal) {
      py::object type =
          py::module_::import("socpuppet.errors").attr("BusError");
      PyErr_SetString(type.ptr(), refusal.what());
    } catch (const std::system_error& refused) {
      // This machine refusing a call, such as /dev/pciem's: an OSError,
      // as Python says it, not the RuntimeError pybind11 would make of it.
      PyErr_SetString(PyExc_OSError, refused.what());
    }
  });

  // An ELF image as (word size in bits, entry point, segments), where each
  // segment is (physical address, bytes).
  m.def("read_elf", [](const std::string& path) {
    const socpuppet::ElfImage image = socpuppet::ReadElfImage(path);
    py::list segments;
    for (const socpuppet::ElfImage::Segment& each : image.segments) {
      segments.append(py::make_tuple(
          each.address,
          py::bytes(reinterpret_cast<const char*>(each.bytes.data()),
                    each.bytes.size())));
    }
    return py::make_tuple(image.xlen, image.entry, segments);
  });

  // The quantum SystemC is running with, which is one for the whole
  // process. For checking that a described quantum arrived.
  m.def("global_quantum_in_picoseconds", [] {
    return socpuppet::ToPicoseconds(tlm::tlm_global_quantum::instance().get())
        .count();
  });

  // implementations() and Platform.ports() exist so the Python catalogue can
  // be checked against the registry (tests/python/test_catalogue.py).
  m.def("implementations",
        [] { return socpuppet::BuiltinComponents().Implementations(); });
  // Whether this build has QBox's CPU. Every build has the name
  // "qbox_cpu", and one without QBox refuses it.
  m.attr("has_qbox") = SOCPUPPET_HAS_QBOX != 0;
  // Whether its QBox has the DSP core. Every build has the name "dsp_core",
  // and one without it refuses it.
  m.attr("has_dsp_core") = SOCPUPPET_HAS_DSP_CORE != 0;
  // Where the DSP engine's firmware is, in a build with a compiler for it.
#ifdef SOCPUPPET_DSP_ENGINE_FIRMWARE
  m.attr("dsp_engine_firmware") = SOCPUPPET_DSP_ENGINE_FIRMWARE;
#else
  m.attr("dsp_engine_firmware") = py::none();
#endif
  // Whether this build has pciem, for a real host. Every build has the
  // name "pciem_host", and one without pciem refuses it.
  m.attr("has_pciem") = SOCPUPPET_HAS_PCIEM != 0;
  // Whether this build has SIL Kit, for the process bridge's second pipe
  // (core/silkit_pipe.h). Only a build with it has what follows.
  m.attr("has_silkit") = SOCPUPPET_HAS_SILKIT != 0;
#if SOCPUPPET_HAS_SILKIT
  // Where the program of the SIL Kit this was built with is that runs a
  // registry.
  m.attr("silkit_registry_program") = SOCPUPPET_SILKIT_REGISTRY_PROGRAM;
  py::class_<socpuppet::SilKitParticipant>(m, "SilKitParticipant")
      .def(py::init<const std::string&, const std::string&>(), py::arg("name"),
           py::arg("registry"))
      // This participant's end of the pipe `link` to the participant `far`,
      // handed over (models/process_bridge_end.h): the number a
      // process_bridge_end's "handed_pipe" takes it by.
      .def(
          "hand_over_pipe_to",
          [](socpuppet::SilKitParticipant& self, const std::string& far,
             const std::string& link) {
            return socpuppet::PipesHandedOverInThisProcess().HandOver(
                self.PipeTo(far, link));
          },
          py::arg("far"), py::arg("link"));
#endif
  // Whether this build has libvfio-user, for a QEMU guest as the host.
  // Every build has the name "vfio_user_host", and one without it refuses
  // it.
  m.attr("has_vfio_user") = SOCPUPPET_HAS_VFIO_USER != 0;

  // What a tensor operation's operand is a view of (python_lent_bytes.h).
  socpuppet::LentBytes::Bind(m);

  py::class_<NativePlatform>(m, "Platform")
      .def(py::init<bool>(), py::arg("color_log"))
      .def("add",
           [](NativePlatform& self, const std::string& path,
              const std::string& implementation,
              const socpuppet::Config& config) {
             self.platform.Add(path, implementation, config);
           })
      .def("bind",
           [](NativePlatform& self, const std::string& source,
              const std::string& sink,
              bool traced) { self.platform.Bind(source, sink, traced); })
      // Each record is (time in ps, source, sink, is_write, address, data, ok).
      .def("trace_records",
           [](NativePlatform& self) {
             py::list records;
             for (const socpuppet::TraceRecord& each :
                  self.platform.RecordedTrace().Records()) {
               records.append(py::make_tuple(
                   each.time.count(), each.source, each.sink, each.is_write,
                   each.address,
                   py::bytes(reinterpret_cast<const char*>(each.data.data()),
                             each.data.size()),
                   each.ok));
             }
             return records;
           })
      .def("set_script",
           [](NativePlatform& self, const std::string& path,
              py::object generator_function) {
             socpuppet::PythonScript& script = self.python_scripts.emplace_back(
                 std::move(generator_function), self.python_executor);
             self.platform.ModuleAt<socpuppet::ScriptedBusMaster>(path)
                 .SetScript([&script] { return script.Play(); });
           })
      // Puts `device`, a Python object with `select()`, `transfer(byte)` and
      // `deselect()`, on the SPI bus of the flash at `path`, at
      // `chip_select`.
      .def("spi_flash_attach",
           [](NativePlatform& self, const std::string& path,
              unsigned chip_select, py::object device) {
             auto& wrapped = self.python_spi_devices.emplace_back(
                 std::move(device), self.python_executor);
             self.platform.ModuleAt<socpuppet::SpiFlash>(path).Attach(
                 chip_select, wrapped);
           })
      // Puts `device`, a Python object with `start(read)`, `write(byte)`,
      // `read(last)` and `stop()`, on the bus of the I2C controller at
      // `path`, at `address`.
      .def("i2c_controller_attach",
           [](NativePlatform& self, const std::string& path,
              std::uint8_t address, py::object device) {
             auto& wrapped = self.python_i2c_devices.emplace_back(
                 std::move(device), self.python_executor);
             self.platform.ModuleAt<socpuppet::I2cController>(path).Attach(
                 address, wrapped);
           })
      // Has `table`, Python callables by number, be the operations of the
      // tensor engine at `path` (python_tensor_operations.h says how each
      // is called, and what `failures` is).
      .def(
          "tensor_engine_operations",
          [](NativePlatform& self, const std::string& path,
             std::map<std::uint32_t, py::object> table, py::object failures) {
            auto& wrapped = self.python_tensor_operations.emplace_back(
                std::move(table), std::move(failures), self.python_executor);
            self.platform.ModuleAt<socpuppet::TensorEngine>(path).SetOperations(
                wrapped);
          })
      // Whether the tensor engine at `path` is broken, and breaking it.
      .def("tensor_engine_is_broken",
           [](NativePlatform& self, const std::string& path) {
             return self.platform.ModuleAt<socpuppet::TensorEngine>(path)
                 .Broken();
           })
      .def("tensor_engine_break",
           [](NativePlatform& self, const std::string& path, bool broken) {
             self.platform.ModuleAt<socpuppet::TensorEngine>(path).SetBroken(
                 broken);
           })
#if SOCPUPPET_HAS_DSP_CORE
      // Puts the firmware in the ELF file `firmware` in the dsp_engine at
      // `path`.
      .def("dsp_engine_load",
           [](NativePlatform& self, const std::string& path,
              const std::string& firmware) {
             self.platform.ModuleAt<socpuppet::DspEngine>(path).LoadFirmware(
                 socpuppet::ReadElfImage(firmware));
           })
#endif
      // What the GPIO at `path` drives on `pin`: True, False, or None.
      .def("gpio_level",
           [](NativePlatform& self, const std::string& path, unsigned pin) {
             return self.platform.ModuleAt<socpuppet::Gpio>(path).Level(pin);
           })
      // Drives `pin` of the GPIO at `path` from the far end: True, False,
      // or None to let it go.
      .def("gpio_drive",
           [](NativePlatform& self, const std::string& path, unsigned pin,
              std::optional<bool> level) {
             self.platform.ModuleAt<socpuppet::Gpio>(path).Drive(pin, level);
           })
      // Has `listener`, a Python callable taking a pin and its level, told
      // of each change of what a pin of the GPIO at `path` drives.
      .def("gpio_on_change",
           [](NativePlatform& self, const std::string& path,
              py::object listener) {
             self.platform.ModuleAt<socpuppet::Gpio>(path).OnChange(
                 self.Listener(std::move(listener)));
           })
      // The memory whose error log is at `path` has an error now, `address`
      // bytes from its start, which it has corrected or not.
      .def("memory_error_log_found",
           [](NativePlatform& self, const std::string& path,
              std::uint32_t address, bool corrected) {
             self.platform.ModuleAt<socpuppet::MemoryErrorLog>(path).Found(
                 address, corrected);
           })
      // What the serial transport at `path` (a UART, a virtio console) has
      // transmitted after its first `since` bytes, and nothing if it has
      // not sent that many. As bytes, because firmware may send anything.
      // Only that tail is copied, so a reader that keeps up pays for what
      // is new, not for everything sent so far.
      .def(
          "far_end_output",
          [](NativePlatform& self, const std::string& path, std::size_t since) {
            const std::string_view output{
                self.platform.ModuleAt<socpuppet::FarEnd>(path).Output(),
            };
            return py::bytes(output.substr(std::min(since, output.size())));
          })
      // Hands the serial transport at `path` bytes to receive, as if they
      // had come in on its line.
      .def("far_end_write",
           [](NativePlatform& self, const std::string& path,
              const py::bytes& received) {
             self.platform.ModuleAt<socpuppet::FarEnd>(path).Write(
                 std::string_view{received});
           })
      // Puts a disk image on the virtio disk at `path`, from its first
      // sector on. Too large an image is refused (ValueError).
      .def("disk_load",
           [](NativePlatform& self, const std::string& path,
              const py::bytes& image) {
             const std::string_view bytes{image};
             self.platform.ModuleAt<socpuppet::VirtioBlk>(path).Load(
                 std::span(reinterpret_cast<const std::uint8_t*>(bytes.data()),
                           bytes.size()));
           })
      // Everything on the virtio disk at `path`.
      .def("disk_contents",
           [](NativePlatform& self, const std::string& path) {
             const std::vector<std::uint8_t> bytes =
                 self.platform.ModuleAt<socpuppet::VirtioBlk>(path).Contents();
             return py::bytes(reinterpret_cast<const char*>(bytes.data()),
                              bytes.size());
           })
      // The pciem host at `path`: put its function on this machine's bus,
      // the descriptor it says the host has made writes on, take those
      // writes, and refresh what the host reads.
      .def("pciem_host_start",
           [](NativePlatform& self, const std::string& path) {
             self.platform.ModuleAt<socpuppet::PciemHost>(path).Start();
           })
      .def(
          "pciem_host_event_fd",
          [](NativePlatform& self, const std::string& path) {
            return self.platform.ModuleAt<socpuppet::PciemHost>(path).EventFd();
          })
      .def("pciem_host_service",
           [](NativePlatform& self, const std::string& path) {
             self.platform.ModuleAt<socpuppet::PciemHost>(path).Service();
           })
      .def("pciem_host_refresh",
           [](NativePlatform& self, const std::string& path) {
             self.platform.ModuleAt<socpuppet::PciemHost>(path).Refresh();
           })
      // The vfio-user host at `path`: serve its function at a socket, the
      // descriptor it says the guest has sent something on, and take what
      // was sent.
      .def("vfio_user_host_listen",
           [](NativePlatform& self, const std::string& path,
              const std::string& socket) {
             self.platform.ModuleAt<socpuppet::VfioUserHost>(path).Listen(
                 socket);
           })
      .def("vfio_user_host_poll_fd",
           [](NativePlatform& self, const std::string& path) {
             return self.platform.ModuleAt<socpuppet::VfioUserHost>(path)
                 .PollFd();
           })
      .def("vfio_user_host_service",
           [](NativePlatform& self, const std::string& path) {
             self.platform.ModuleAt<socpuppet::VfioUserHost>(path).Service();
           })
      .def("vfio_user_host_refused_accesses",
           [](NativePlatform& self, const std::string& path) {
             return self.platform.ModuleAt<socpuppet::VfioUserHost>(path)
                 .Counts()
                 .refused_accesses;
           })
      // Programs an image into the NAND chip at `path`, from its first page
      // on. Too long an image is refused (ValueError).
      .def("nand_load",
           [](NativePlatform& self, const std::string& path,
              const py::bytes& image) {
             const std::string_view bytes{image};
             self.platform.ModuleAt<socpuppet::IdealNand>(path).Load(
                 std::span(reinterpret_cast<const std::uint8_t*>(bytes.data()),
                           bytes.size()));
           })
      // Every page of the NAND chip at `path`, in order.
      .def("nand_contents",
           [](NativePlatform& self, const std::string& path) {
             const std::vector<std::uint8_t> bytes =
                 self.platform.ModuleAt<socpuppet::IdealNand>(path).Contents();
             return py::bytes(reinterpret_cast<const char*>(bytes.data()),
                              bytes.size());
           })
      // Hands the virtio network device at `path` a frame, as if it had
      // come in on its wire.
      .def("net_send",
           [](NativePlatform& self, const std::string& path,
              const py::bytes& frame) {
             self.platform.ModuleAt<socpuppet::VirtioNet>(path).Send(
                 socpuppet::BytesOf(std::string_view{frame}));
           })
      // The frames the driver of the network device at `path` has sent
      // after its first `since` frames, in order. Only those are copied, so
      // a reader that keeps up pays for what is new, not for everything
      // sent so far.
      .def(
          "net_received",
          [](NativePlatform& self, const std::string& path, std::size_t since) {
            const auto& sent =
                self.platform.ModuleAt<socpuppet::VirtioNet>(path).Received();
            py::list frames;
            for (std::size_t at = since; at < sent.size(); ++at) {
              frames.append(
                  py::bytes(reinterpret_cast<const char*>(sent[at].data()),
                            sent[at].size()));
            }
            return frames;
          })
      // How many frames the network device at `path` dropped for want of
      // room.
      .def(
          "net_dropped",
          [](NativePlatform& self, const std::string& path) {
            return self.platform.ModuleAt<socpuppet::VirtioNet>(path).Dropped();
          })
      // Names the share of the virtio file system device at `path` `tag`,
      // and has `answer`, a Python callable from a FUSE request's bytes to
      // its answer's, serve it.
      .def("virtio_fs_serve",
           [](NativePlatform& self, const std::string& path,
              const std::string& tag, py::object answer) {
             auto& fs = self.platform.ModuleAt<socpuppet::VirtioFs>(path);
             fs.SetTag(tag);
             fs.SetAnswerer(self.Answerer(std::move(answer)));
           })
      // Names the share of the virtio 9P transport at `path` `tag`, and has
      // `answer`, a Python callable from a T-message's bytes to its
      // R-message's, serve it.
      .def("virtio_9p_serve",
           [](NativePlatform& self, const std::string& path,
              const std::string& tag, py::object answer) {
             auto& ninep = self.platform.ModuleAt<socpuppet::Virtio9p>(path);
             ninep.SetTag(tag);
             ninep.SetAnswerer(self.Answerer(std::move(answer)));
           })
      // Each port is (name, "bus" or "wire", "source" or "sink", required).
      .def("ports",
           [](NativePlatform& self, const std::string& path) {
             py::list ports;
             for (const socpuppet::Port& each : self.platform.Ports(path)) {
               const bool is_source =
                   RoleOf(each) == socpuppet::Port::Role::kSource;
               ports.append(py::make_tuple(each.name, ToString(KindOf(each)),
                                           is_source ? "source" : "sink",
                                           each.required));
             }
             return ports;
           })
      .def("elaborate",
           [](NativePlatform& self) {
             self.platform.Elaborate();
             self.kernel_claim.Built();
           })
      .def("run",
           [](NativePlatform& self) {
             self.WithoutGil([&] { self.platform.Run(); });
           })
      // Runs free until `until()`, then until every far end of this
      // process's bridges has said goodbye (models/run_free.h). Unless it is
      // None, `outside` is a `socpuppet.pump.FarEnds`, which it keeps up with.
      .def("run_free",
           [](NativePlatform& self, py::object until,
              const py::object& outside) {
             const std::optional<socpuppet::FarEndsOutside> far_ends =
                 FarEndsOutsideFrom(outside);
             self.WithoutGil([&] {
               socpuppet::RunFree(
                   self.platform, socpuppet::ProcessBridgesOfThisProcess(),
                   [&] {
                     py::gil_scoped_acquire acquire;
                     return until().cast<bool>();
                   },
                   far_ends);
             });
           })
      // Runs in step, `step` picoseconds at a time, until `until()`, then
      // until every far end of this process's bridges has said goodbye
      // (models/run_in_step.h).
      .def("run_in_step",
           [](NativePlatform& self, py::object until, std::uint64_t step,
              double far_end_timeout) {
             self.WithoutGil([&] {
               socpuppet::RunInStep(
                   self.platform, socpuppet::ProcessBridgesOfThisProcess(),
                   [&] {
                     py::gil_scoped_acquire acquire;
                     return until().cast<bool>();
                   },
                   socpuppet::ToScTime(socpuppet::Picoseconds{step}),
                   std::chrono::duration_cast<
                       std::chrono::steady_clock::duration>(
                       std::chrono::duration<double>(far_end_timeout)));
             });
           })
      // Whether every far end of this process's bridges has said goodbye,
      // as far as has been taken from their pipes: what a far side's run
      // waits for, as its own work is answering theirs.
      .def("every_far_end_has_said_goodbye",
           [](NativePlatform&) {
             return socpuppet::ProcessBridgesOfThisProcess()
                 .EveryFarEndHasSaidGoodbye();
           })
      // Whether the far end of the process bridge end at `path` has said
      // goodbye, as far as has been taken from its pipe.
      .def("process_bridge_far_end_has_said_goodbye",
           [](NativePlatform& self, const std::string& path) {
             return self.platform.ModuleAt<socpuppet::ProcessBridgeEnd>(path)
                 .FarEndHasSaidGoodbye();
           })
      .def("set_quantum",
           [](NativePlatform& self, std::uint64_t picoseconds) {
             self.platform.SetQuantum(
                 socpuppet::ToScTime(socpuppet::Picoseconds{picoseconds}));
           })
      .def("run_for",
           [](NativePlatform& self, std::uint64_t picoseconds) {
             self.WithoutGil([&] {
               self.platform.Run(
                   socpuppet::ToScTime(socpuppet::Picoseconds{picoseconds}));
             });
           })
      .def("step",
           [](NativePlatform& self) {
             bool stepped = false;
             self.WithoutGil([&] { stepped = self.platform.Step(); });
             return stepped;
           })
      // None when nothing is scheduled.
      .def("picoseconds_to_next_activity",
           [](NativePlatform& self) -> std::optional<std::uint64_t> {
             std::optional<sc_core::sc_time> ahead;
             self.WithoutGil(
                 [&] { ahead = self.platform.TimeToNextActivity(); });
             if (!ahead) return std::nullopt;
             return socpuppet::ToPicoseconds(*ahead).count();
           })
      // None when a wait may be as long as it likes.
      .def("longest_wait_on_the_wall_in_seconds",
           [](NativePlatform& self) -> std::optional<double> {
             const auto longest = self.platform.LongestWaitOnTheWall();
             if (!longest) return std::nullopt;
             return std::chrono::duration<double>(*longest).count();
           })
      .def("time_in_picoseconds",
           [](NativePlatform& self) {
             return socpuppet::ToPicoseconds(self.platform.Time()).count();
           })
      // debug_read returns None, and debug_write False, when nothing took the
      // access.
      .def("debug_read",
           [](NativePlatform& self, const std::string& via,
              std::uint64_t address, std::size_t length) -> py::object {
             std::string data(length, '\0');
             if (!self.platform.DebugRead(
                     via, address, std::as_writable_bytes(std::span{data}))) {
               return py::none();
             }
             return py::bytes(data);
           })
      .def("debug_write", [](NativePlatform& self, const std::string& via,
                             std::uint64_t address, const std::string& data) {
        return self.platform.DebugWrite(via, address,
                                        std::as_bytes(std::span{data}));
      });
}
