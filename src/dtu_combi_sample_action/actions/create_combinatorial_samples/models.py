from pydantic import BaseModel, Field


class CreateCombinatorialSamplesInput(BaseModel):
    upload_id: str = Field(
        ..., description='Upload/context containing the EDX measurements.'
    )
    user_id: str = Field(..., description='User who initiated the workflow.')
    source_upload_ids: list[str] | None = Field(
        default=None,
        description='Optional restriction for source uploads. None searches all visible uploads.',
    )
    dry_run: bool = Field(
        default=False,
        description='Generate and report archives without uploading or reprocessing.',
    )


class ArchiveLocation(BaseModel):
    lab_id: str
    upload_id: str
    relative_path: str
    changed: bool


class CreateCombinatorialSamplesOutput(BaseModel):
    generated: int = 0
    unchanged: int = 0
    uploaded: bool = False
    destination_upload_id: str | None = None
    triggered_reprocessing: bool = False
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    archives: list[ArchiveLocation] = Field(default_factory=list)
