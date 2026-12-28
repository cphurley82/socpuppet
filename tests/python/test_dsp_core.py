"""The DSP core, as described, and as a platform in Python runs it."""

import pytest

import socpuppet as sp


class TestADspCoreGivenAnImageThatStartsAwayFromItsResetVector:
    def test_refuses_it_and_the_error_gives_both_addresses(self):
        core = sp.DspCore(
            reset_vector=0x1000_0000, interrupt_controller=0x3000_0000
        )

        with pytest.raises(
            ValueError, match=r"starts at 0x2000.*0x10000000.*0x2000"
        ):
            core.refuse_image(
                image="spam.elf",
                xlen=32,
                entry=0x2000,
                path="dsp",
                what_is_at=lambda _: None,
            )
