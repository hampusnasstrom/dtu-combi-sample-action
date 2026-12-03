from nomad.actions import TaskQueue
from pydantic import Field
from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from nomad.config.models.plugins import ActionEntryPoint


class CreateCombinatorialSamplesEntryPoint(ActionEntryPoint):
    task_queue: str = Field(
        default=TaskQueue.CPU,
        description='Determines the task queue for this action',
    )

    def load(self):
        from nomad.actions import Action

        from dtu_combi_sample_action.actions.create_combinatorial_samples.activities import (
            create_combinatorial_samples,
        )
        from dtu_combi_sample_action.actions.create_combinatorial_samples.workflows import (
            CreateCombinatorialSamplesWorkflow,
        )

        return Action(
            task_queue=self.task_queue,
            workflow=CreateCombinatorialSamplesWorkflow,
            activities=[create_combinatorial_samples],
        )


create_combinatorial_samples_entry_point = CreateCombinatorialSamplesEntryPoint(
    name='CreateCombinatorialSamples',
    description='Create combinatorial sample archives from DTU NANOLAB measurements.',
)
