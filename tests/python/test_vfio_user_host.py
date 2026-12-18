"""🐧 sp.VfioUserHost, in a build of socpuppet that may not have it.

What the host does with a guest is held to tests/python/
test_vfio_user_contract.py, which needs libvfio-user; here is what any build
says of it.
"""

import pytest

import socpuppet as sp
from socpuppet import _core

pytestmark = pytest.mark.platform


@pytest.mark.skipif(_core.has_vfio_user, reason="this build has libvfio-user")
class TestInABuildWithoutLibvfioUser:
    def test_building_a_vfio_user_host_says_how_to_build_one(self):
        platform = sp.Platform()
        platform.add(
            "host",
            sp.VfioUserHost(
                vendor_id=0x5350,
                device_id=0xACC0,
                class_code=0x120000,
                function_size=0x1000,
                vectors=1,
            ),
        )

        with pytest.raises(ValueError, match=r"tools/build_vfio_user\.py"):
            platform.build()
