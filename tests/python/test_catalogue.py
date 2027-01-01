"""The Python catalogue and the C++ registry describe the same components.

Descriptions must load without the simulator, so the catalogue repeats what
the registry knows. These tests keep the two from drifting apart, which is
why they look inside socpuppet._core.
"""

import datetime
import socket

import pytest

import socpuppet as sp
from socpuppet.components import (
    Component,
    D2dLinkEndpoint,
    PassThroughLinkEndpoint,
    PortSpec,
)


def component_classes():
    """Every class that describes an implementation, however far down."""
    found = set()
    unvisited = list(Component.__subclasses__())
    while unvisited:
        each = unvisited.pop()
        unvisited.extend(each.__subclasses__())
        if "implementation" in vars(each):
            found.add(each)
    return found


def process_bridge_end_with_two_wires():
    """An end given a real socket, as it must be, which it takes and closes.

    The far half is dropped: the catalogue's tests only make the end, never
    run it. A selection that never makes it leaves the socket open until
    the session ends, which is harmless.
    """
    near, _far = socket.socketpair()
    return sp.ProcessBridgeEnd(socket=near.detach(), wires=2)


def router_with_one_output():
    router = sp.Router()
    router.add_output(base=0, size=0x100, label="example")
    return router


def router_with_two_inputs():
    router = router_with_one_output()
    router.add_input()
    return router


# At least one instance of every catalogue class, with whatever parameters
# it needs. Where a count decides how many ports there are, it is not
# the default, so that the ports are seen to follow it.
EXAMPLES = [
    sp.AcceleratorFrontend(channels=2),
    sp.AcceleratorFrontend(channels=2, errors=True),
    sp.AcceleratorFrontend(errors=True, telemetry=True),
    sp.Aplic(),
    sp.BehavioralNvme(blocks=64, vectors=3),
    sp.BusIsolator(),
    D2dLinkEndpoint(),
    sp.DbtRiseCpu(xlen=64, reset_vector=0x8000_0000),
    sp.DmaEngine(),
    sp.DspCore(reset_vector=0x1000_0000, interrupt_controller=0x3000_0000),
    sp.DspEngine(memory_base=0x4000_0000, memory_size=0x1000),
    sp.FlashController(),
    sp.Gpio(),
    sp.I2cController(),
    sp.IdealNand(blocks=4),
    sp.Imsic(),
    sp.Iommu(),
    sp.MachineTimer(),
    sp.Memory(size=0x100),
    sp.MemoryErrorLog(memory_size=0x100),
    sp.MsiReceiver(),
    sp.Ns16550(),
    sp.NvmeFrontend(vectors=3),
    PassThroughLinkEndpoint(),
    sp.PciemHost(
        vendor_id=0x5350,
        device_id=0xC0DE,
        class_code=0x010802,
        function_size=0x2000,
        vectors=3,
    ),
    sp.PcieEndpoint(
        vendor_id=0x5350,
        device_id=0xC0DE,
        class_code=0x010802,
        function_size=0x2000,
        vectors=3,
    ),
    sp.PcieRootComplex(),
    sp.PcieSwitch(devices=3),
    sp.Plic(),
    process_bridge_end_with_two_wires(),
    sp.QboxCpu(xlen=64, reset_vector=0x8000_0000),
    sp.Rom(size=0x100),
    sp.Rtc(),
    router_with_one_output(),
    router_with_two_inputs(),
    sp.ScaleUpForwarder(neighbours=2),
    sp.ScaleUpPort(),
    sp.ScaleUpSwitch(port_count=3),
    sp.ScriptedBusMaster(),
    sp.SpiFlash(size=0x1000),
    sp.SystemController(die=1, boot_address=0x1020_0000),
    sp.TensorEngine(),
    sp.Virtio9p(tag="spam", directory="."),
    sp.VirtioBlk(blocks=8),
    sp.VirtioConsole(),
    sp.VirtioFs(tag="spam", directory="."),
    sp.VirtioNet(),
    sp.VfioUserHost(
        vendor_id=0x5350,
        device_id=0xACC0,
        class_code=0x120000,
        function_size=0x1000,
        vectors=3,
    ),
    sp.VirtioRng(),
    sp.Watchdog(),
]


class TestAComponentThatDoesNotDeclareItsPorts:
    def test_cannot_be_created(self):
        with pytest.raises(TypeError, match="port_specs"):
            Component()


class TestAComponentGivenAParameterItDoesNotTake:
    def test_is_refused_and_the_error_names_the_parameter(self):
        with pytest.raises(TypeError, match="sources"):
            sp.Plic(sources=8)


class TestAComponentsParameters:
    def test_are_what_it_was_created_with_and_its_defaults(self):
        nvme = sp.BehavioralNvme(blocks=64)

        assert nvme.parameters == {
            "blocks": 64,
            "vectors": 2,
            "serial_number": 0,
        }

    def test_leave_out_what_the_simulator_is_not_configured_with(self):
        def script():
            yield sp.wait(sp.ns(1))

        assert sp.ScriptedBusMaster(script).parameters == {}


def skip_unless_it_can_be_made_here(example):
    """Skip the test of a component this build or this machine cannot make.

    A qbox_cpu is made only by a build with QBox, a dsp_core and the
    dsp_engine around one by one whose QBox has the DSP, and a
    vfio_user_host by a build with libvfio-user. A pciem_host is never made
    here: making one puts a device on this machine's own bus, which its
    NVMe driver would bind (tests/python/test_pciem_contract.py).
    """
    from socpuppet import _core

    if example.implementation == "qbox_cpu" and not _core.has_qbox:
        pytest.skip("this build has no QBox, and refuses a qbox_cpu")
    if (
        example.implementation in ("dsp_core", "dsp_engine")
        and not _core.has_dsp_core
    ):
        pytest.skip(
            "this build has no DSP core, and refuses a "
            f"{example.implementation}"
        )
    if example.implementation == "vfio_user_host" and not _core.has_vfio_user:
        pytest.skip(
            "this build has no libvfio-user, and refuses a vfio_user_host"
        )
    if example.implementation == "pciem_host":
        pytest.skip("a pciem_host puts a device on this machine's own bus")


class TestAPcieEndpointWithANumberOfVectorsMsixCannotHave:
    @pytest.mark.parametrize("vectors", [0, 2049])
    def test_is_refused_and_the_error_gives_the_range(self, vectors):
        with pytest.raises(ValueError, match="1 to 2048"):
            sp.PcieEndpoint(
                vendor_id=0x5350,
                device_id=0xC0DE,
                class_code=0x010802,
                function_size=0x2000,
                vectors=vectors,
            )


class TestAPcieSwitchWithANumberOfDownstreamPortsItsBusHasNoRoomFor:
    @pytest.mark.parametrize("devices", [0, 33])
    def test_is_refused_and_the_error_gives_the_range(self, devices):
        with pytest.raises(ValueError, match="1 to 32"):
            sp.PcieSwitch(devices=devices)


class TestAnImsicWithANumberOfIdentitiesTheSpecificationDoesNotAllow:
    @pytest.mark.parametrize("identities", [0, 5, 64, 2048, 2111])
    def test_is_refused_and_the_error_says_which_it_allows(self, identities):
        with pytest.raises(ValueError, match="63, 127"):
            sp.Imsic(identities=identities)


class TestASystemControllerWithANumberItsRegisterCannotHold:
    @pytest.mark.parametrize("register", ["die", "boot_address"])
    @pytest.mark.parametrize("number", [-1, 1 << 32])
    def test_is_refused_and_the_error_names_the_register(
        self, register, number
    ):
        with pytest.raises(ValueError, match=rf"`{register}`.*32 bits"):
            sp.SystemController(**{register: number})


class TestAGpioWithANumberOfPinsItCannotHave:
    @pytest.mark.parametrize("pins", [0, 33])
    def test_is_refused_and_the_error_gives_the_range(self, pins):
        with pytest.raises(ValueError, match="1 to 32"):
            sp.Gpio(pins=pins)


class TestAGpioWithAWireToAPinItDoesNotBringOut:
    @pytest.mark.parametrize("wires", [{0: 4}, {4: 0}])
    def test_is_refused_and_the_error_gives_the_pins_it_has(self, wires):
        with pytest.raises(ValueError, match="0 to 3"):
            sp.Gpio(pins=4, wires=wires)


class TestAGpioWithAnLedOnAPinItDoesNotBringOut:
    def test_is_refused_and_the_error_gives_the_pins_it_has(self):
        with pytest.raises(ValueError, match="0 to 3"):
            sp.Gpio(pins=4, leds=(4,))


class TestAnI2cControllerWithADeviceAtAnAddressI2cHasNot:
    @pytest.mark.parametrize("address", [-1, 0x80])
    def test_is_refused_and_the_error_gives_the_addresses(self, address):
        with pytest.raises(ValueError, match="0 to 127"):
            sp.I2cController(devices={address: object()})


class TestAClockGivenATime:
    def test_as_a_datetime_counts_it_in_nanoseconds_since_1970(self):
        given = datetime.datetime(2026, 10, 26, tzinfo=datetime.UTC)

        assert sp.Rtc(time=given).parameters == {
            "time_ns": 1_792_972_800_000_000_000
        }

    def test_with_no_time_zone_is_refused_and_told_to_give_one(self):
        with pytest.raises(ValueError, match="time zone"):
            sp.Rtc(time=datetime.datetime(2026, 10, 26))

    def test_before_1970_is_refused(self):
        with pytest.raises(ValueError, match="1970"):
            sp.Rtc(time=-1)


class TestAScaleUpSwitchOfMorePortsThanItsRegistersHoldOrNone:
    @pytest.mark.parametrize("ports", [0, 9])
    def test_is_refused_and_the_error_says_how_many_it_can_have(self, ports):
        with pytest.raises(ValueError, match=r"room for 1 to 8"):
            sp.ScaleUpSwitch(port_count=ports)


class TestAScaleUpForwarderOfMoreNeighboursThanItsRegistersHoldOrNone:
    @pytest.mark.parametrize("neighbours", [0, 32])
    def test_is_refused_and_the_error_says_how_many_it_can_have(
        self, neighbours
    ):
        with pytest.raises(ValueError, match=r"room for 1 to 31"):
            sp.ScaleUpForwarder(neighbours=neighbours)


class TestAnAcceleratorFrontendOfMoreChannelsThanItsRegistersHold:
    @pytest.mark.parametrize("channels", [-1, 16])
    def test_is_refused_and_the_error_says_how_many_it_can_have(self, channels):
        with pytest.raises(ValueError, match=r"room for 0 to 15"):
            sp.AcceleratorFrontend(channels=channels)


class TestAnAcceleratorFrontendsRegistersForItsCpu:
    @pytest.mark.parametrize(
        ("channels", "size"), [(0, 0x100), (2, 0x300), (15, 0x1000)]
    )
    def test_are_only_as_many_as_its_channels_have(self, channels, size):
        frontend = sp.AcceleratorFrontend(channels=channels)

        assert frontend.size_at("cpu") == size


class TestAnAcceleratorFrontendWithATelemetryPage:
    def test_has_room_for_it_after_its_own_registers_on_both_sides(self):
        frontend = sp.AcceleratorFrontend(errors=True, telemetry=True)

        # A page of registers, and the telemetry page. The CPU's has room for
        # every channel a card could have, though this one has none.
        assert frontend.size_at("bar0") == 0x2000
        assert frontend.size_at("cpu") == 0x2000

    def test_is_refused_unless_it_reports_its_errors_too(self):
        with pytest.raises(ValueError, match=r"telemetry=True.*errors=True"):
            sp.AcceleratorFrontend(telemetry=True)


class TestASpiFlashOfASizeTheChipCannotBe:
    @pytest.mark.parametrize("size", [0, 3 << 20, 32 << 20])
    def test_is_refused_and_the_error_says_what_it_can_be(self, size):
        with pytest.raises(ValueError, match=r"power of two.*16 MiB"):
            sp.SpiFlash(size=size)


class TestASpiFlashWithADeviceAtAChipSelectItCannotHave:
    @pytest.mark.parametrize("chip_select", [0, 4])
    def test_is_refused_and_the_error_says_which_it_can_have(self, chip_select):
        with pytest.raises(ValueError, match=r"chip select.*1 to 3"):
            sp.SpiFlash(size=0x1000, devices={chip_select: object()})


class TestTheCatalogue:
    def test_has_an_example_here_for_every_component_class(self):
        assert {type(example) for example in EXAMPLES} == component_classes()

    @pytest.mark.platform
    def test_names_exactly_the_implementations_the_simulator_has(self):
        from socpuppet import _core

        assert {example.implementation for example in EXAMPLES} == set(
            _core.implementations()
        )

    @pytest.mark.platform
    @pytest.mark.parametrize(
        "example",
        EXAMPLES,
        ids=lambda example: f"{example.implementation}({len(example.ports)})",
    )
    def test_declares_the_ports_the_simulator_creates_and_their_kinds(
        self, example
    ):
        from socpuppet import _core

        skip_unless_it_can_be_made_here(example)
        native = _core.Platform(color_log=False)
        # As a platform does: what the component is told outright, and what
        # it works out from where it is. Here every port is at address 0.
        parameters = example.parameters | example.located_parameters(
            "example", lambda port: 0
        )
        native.add("example", example.implementation, parameters)

        assert set(example.port_specs) == {
            PortSpec(*port) for port in native.ports("example")
        }
