"""What a lab, a page of docs/labs, says its commands print."""


def shown_in(lab: str, step: int, *, nth: int = 1) -> str:
    """What step number `step` of `lab`, as text, shows as printed.

    A step may show more than one thing: it is the `nth`, counted from 1.
    """
    text = lab.partition(f"\n## {step}. ")[2].partition("\n## ")[0]
    shown = [block.partition("```")[0] for block in text.split("```text\n")[1:]]
    assert len(shown) >= nth, (
        f"Step {step} of the lab shows {len(shown)} things printed, not {nth}."
    )
    return shown[nth - 1]
