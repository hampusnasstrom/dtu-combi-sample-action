from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from dtu_combi_sample_action.actions.create_combinatorial_samples.activities import (
        create_combinatorial_samples,
    )
    from dtu_combi_sample_action.actions.create_combinatorial_samples.models import (
        CreateCombinatorialSamplesInput,
        CreateCombinatorialSamplesOutput,
    )


@workflow.defn
class CreateCombinatorialSamplesWorkflow:
    @workflow.run
    async def run(
        self, data: CreateCombinatorialSamplesInput
    ) -> CreateCombinatorialSamplesOutput:
        return await workflow.execute_activity(
            create_combinatorial_samples,
            data,
            start_to_close_timeout=timedelta(minutes=10),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
