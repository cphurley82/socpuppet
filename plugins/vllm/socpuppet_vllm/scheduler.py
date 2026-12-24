"""🧵 vLLM's scheduler, with one thing more: a request can fail alone.

🎓 vLLM's scheduler decides which requests each step works on, and takes
what the workers answer. A worker that raises ends vLLM's engine, and
every request with it: vLLM has no way for a worker to say that one step
failed and the next may well not (docs/upstream.md). Its scheduler itself
can fail one request, and does when a key-value cache it was to fetch
did not come: the request ends with the reason `error`, and the engine goes
on. It may say too that asking again is worth it (`RequestError.retryable`),
as a card's fault does: the operator may have mended it by then.

So the cards' worker hands back a step's output that names the step's
requests and what went wrong (`failed_step`), and this scheduler, which
is vLLM's in all else, ends those requests as vLLM ends its own. vLLM takes a
scheduler by name (`SchedulerConfig.scheduler_cls`), which is how a
plugin brings one. ⚠️ vLLM warns that what a scheduler is may change from
one version to the next.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import override

from vllm.outputs import RequestError
from vllm.v1.core.sched.output import SchedulerOutput
from vllm.v1.core.sched.scheduler import Scheduler
from vllm.v1.engine import EngineCoreOutput, EngineCoreOutputs
from vllm.v1.outputs import ModelRunnerOutput
from vllm.v1.request import RequestStatus


@dataclasses.dataclass
class FailedStep(ModelRunnerOutput):
    """What a worker answers of a step the cards could not do."""

    #: What went wrong.
    why: str = ""


def failed_step(requests: Sequence[str], why: str) -> FailedStep:
    """🧵 The answer to a step of `requests` that failed: no token for any."""
    return FailedStep(
        req_ids=list(requests),
        sampled_token_ids=[[] for _ in requests],
        why=why,
    )


class CardScheduler(Scheduler):
    """🧵 vLLM's scheduler, which fails a request whose step failed."""

    @override
    def update_from_output(
        self,
        scheduler_output: SchedulerOutput,
        model_runner_output: ModelRunnerOutput,
    ) -> dict[int, EngineCoreOutputs]:
        """Take a step's output; end its requests if it is a FailedStep."""
        outputs = super().update_from_output(
            scheduler_output, model_runner_output
        )
        if not isinstance(model_runner_output, FailedStep):
            return outputs
        for request in self.finish_requests(
            model_runner_output.req_ids, RequestStatus.FINISHED_ERROR
        ):
            of_its_client = outputs.setdefault(
                request.client_index, EngineCoreOutputs()
            )
            of_its_client.outputs.append(
                EngineCoreOutput(
                    request_id=request.request_id,
                    new_token_ids=[],
                    finish_reason=request.get_finished_reason(),
                    error=RequestError(
                        code="card_fault",
                        message=model_runner_output.why,
                        retryable=True,
                    ),
                )
            )
        return outputs
