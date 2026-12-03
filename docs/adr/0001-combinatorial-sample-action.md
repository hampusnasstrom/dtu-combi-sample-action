# Use the local NOMAD backend for combinatorial sample creation

The action will use `nomad.search` and `RequiredReader` instead of HTTP API calls, combine sputtering, RTP, cleaving, and EDX records into `DTUCombinatorialSample` archives, and write them to `automatic-combinatorial-samples/` in the EDX upload. This keeps execution inside the NOMAD process, avoids credentials, and preserves the notebook's archive format.

## Considered Options

A direct HTTP implementation was rejected because it duplicates NOMAD authentication and bypasses backend access semantics. XRD matching was deferred because the agreed initial scope is the notebook's sputtering/RTP/cleaving/EDX pipeline.

## Consequences

Missing deposits and library references remain warnings and do not prevent sample generation. RTP overwrites sputtering values for the same laboratory identifier. Duplicate matches use the newest entry and lexicographically smallest entry ID for exact ties. Dry runs generate summaries and change detection without uploading or reprocessing.

Existing archive JSON is compared by content rather than whitespace or object-key order. Invalid existing JSON is treated as changed.

The workflow requests up to three Temporal activity attempts for raised failures. The activity reports caught NOMAD failures in its output instead of raising them, so those reported failures do not trigger Temporal retries.
