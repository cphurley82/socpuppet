"""What a lab, a page of docs/labs, says its commands print."""


def shown_in(lab: str, step: int) -> str:
    """What step number `step` of `lab`, as text, shows first as printed."""
    text = lab.partition(f"\n## {step}. ")[2].partition("\n## ")[0]
    shown = text.partition("```text\n")[2].partition("```")[0]
    assert shown, f"Step {step} of the lab shows nothing printed."
    return shown
