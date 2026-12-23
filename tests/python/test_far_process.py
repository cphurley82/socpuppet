"""What a process of the simulation is started with."""

import os
import sys

from socpuppet.far_process import environment_of_a_started_process


class TestTheEnvironmentOfAProcessTheSimulationStarts:
    def test_numpy_is_kept_to_one_thread(self):
        environment = environment_of_a_started_process({"HOME": "/home/spam"})

        assert environment["OPENBLAS_NUM_THREADS"] == "1"

    def test_a_number_of_threads_already_said_is_kept(self):
        environment = environment_of_a_started_process(
            {"OPENBLAS_NUM_THREADS": "4"}
        )

        assert environment["OPENBLAS_NUM_THREADS"] == "4"

    def test_it_finds_the_modules_this_process_finds(self):
        environment = environment_of_a_started_process({"PYTHONPATH": "/eggs"})

        assert environment["PYTHONPATH"] == os.pathsep.join(sys.path)

    def test_the_rest_is_as_it_was_given(self):
        environment = environment_of_a_started_process({"HOME": "/home/spam"})

        assert environment["HOME"] == "/home/spam"
