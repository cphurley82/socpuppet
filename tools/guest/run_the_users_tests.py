"""🐧 A program in the QEMU guest that runs the runtime's tests of its users.

They are tests/python/test_accelerator_users.py and
tests/python/test_accelerator_activations.py, the same tests that have a
scripted host's users share a card, and activate programs on it. Here the
users' channels are files opened on the card's device.
tests/python/test_qemu_guest_shares_a_card.py puts them in the guest's /tests,
with pytest. It says how pytest ended, by the name of its exit code:

    guest: the users' tests: OK
"""

import sys

import pytest

#: The tests that are not of this host, and why.
NOT_HERE = {
    "test_its_channels_interrupt_wakes_it": "it reads the simulated time",
    "test_the_next_to_open_one_has_the_lowest_that_is_free": (
        "it counts the card's channels, and the runtime's Card has one here"
    ),
    "test_it_gives_what_they_return_and_closes_the_channel": (
        "it counts the card's channels, and the runtime's Card has one here"
    ),
    "test_steps_that_fail_leave_no_channel_open_either": (
        "it counts the card's channels, and the runtime's Card has one here"
    ),
    "test_a_card_that_is_closed_has_let_go_of_them_before_it_returns": (
        "the kernel waits for the card in the runtime's place"
    ),
    "test_the_hosts_memory_it_had_is_the_drivers_again": (
        "the kernel has more memory to give than the test would leak"
    ),
    "test_their_memory_on_the_host_is_the_drivers_again": (
        "the kernel has more memory to give than the test would leak"
    ),
    "test_made_with_none_it_says_how_to_make_one_with_some": (
        "the card here has data channels"
    ),
    "test_at_any_moment_of_a_run_or_an_activate_no_other_is_named": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_a_program_the_card_had_loaded_just_before_is_stale_too": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_at_any_moment_a_channels_user_hears_that_it_is_lost": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_at_any_moment_whoever_has_the_channel_next_is_let_be": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_a_deactivate_behind_a_run_that_never_ends_does_not_wait_on": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_at_any_moment_of_what_else_it_is_asked_nobody_waits_for_ever": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_a_question_behind_a_run_that_never_ends_does_not_wait_on": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_what_it_asks_meanwhile_is_done_or_lost_and_the_card_goes_on": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_a_request_sent_to_its_end_in_the_middle_of_the_start_is_lost": (
        "it stops between the steps, and an ioctl has none"
    ),
    "test_two_resets_at_once_are_one": (
        "it stops between the steps, and an ioctl has none"
    ),
}


class OfThisHost:
    """What pytest is told of this host."""

    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        """Skip the tests that are not of this host."""
        for item in items:
            why = NOT_HERE.get(item.name.partition("[")[0])
            if why:
                item.add_marker(pytest.mark.skip(reason=why))


def main() -> None:
    """Run the tests, and say how they ended."""
    sys.path.insert(0, "/tests")
    ended = pytest.main(
        ["-p", "no:cacheprovider", "-W", "ignore", "-rs", "/tests"],
        plugins=[OfThisHost()],
    )
    print(f"guest: the users' tests: {pytest.ExitCode(ended).name}", flush=True)


if __name__ == "__main__":
    main()
