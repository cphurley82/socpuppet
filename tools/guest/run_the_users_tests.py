"""🐧 A program in the QEMU guest that runs the runtime's tests of its users.

They are tests/python/test_accelerator_users.py, the same tests that have a
scripted host's users share a card. Here the users' channels are files opened
on the card's device. tests/python/test_qemu_guest_shares_a_card.py puts them in
the guest's /tests, with pytest. It says how pytest ended, by the
name of its exit code:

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
    "test_opening_and_closing_say_so_and_work_once_the_run_has_ended": (
        "the kernel waits for the card in the runtime's place"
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
