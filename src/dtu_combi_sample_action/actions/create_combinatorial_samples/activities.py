import json
from collections import defaultdict
from datetime import UTC, datetime

from nomad.app.v1.models.models import MetadataPagination, MetadataRequired
from nomad.archive import RequiredReader
from nomad.files import StagingUploadFiles
from nomad.search import search as nomad_search
from temporalio import activity

from dtu_combi_sample_action.actions.create_combinatorial_samples.models import (
    ArchiveLocation,
    CreateCombinatorialSamplesInput,
    CreateCombinatorialSamplesOutput,
)

RAW_DIRECTORY = 'automatic-combinatorial-samples'


def _entry_sort_key(entry: dict) -> datetime:
    processing = entry.get('last_processing_time')
    if not processing:
        processing = datetime.min.replace(tzinfo=UTC)
    elif isinstance(processing, str):
        processing = datetime.fromisoformat(processing.replace('Z', '+00:00'))
    if processing.tzinfo is None:
        processing = processing.replace(tzinfo=UTC)
    return processing


def _newest_entries(entries: list[dict]) -> list[dict]:
    return sorted(
        sorted(entries, key=lambda entry: entry.get('entry_id', '')),
        key=_entry_sort_key,
        reverse=True,
    )


def _upload_archive_reference(entry: dict) -> str:
    return f'../uploads/{entry["upload_id"]}/archive/{entry["entry_id"]}#data'


def normalize_archive(data: dict) -> bytes:
    return json.dumps(
        data, sort_keys=True, separators=(',', ':'), ensure_ascii=False
    ).encode()


def reprocess_upload(upload_id: str) -> None:
    from nomad.processing import Upload

    Upload.get(upload_id).process_upload()


def search_entries(
    schema_name: str, user_id: str, source_upload_ids: list[str] | None = None
) -> list[dict]:
    query = {'section_defs.definition_qualified_name:all': [schema_name]}
    if source_upload_ids:
        query['and'] = [{'upload_id:any': source_upload_ids}]

    all_entries: list[dict] = []
    next_page: str | None = None
    while True:
        response = nomad_search(
            owner='visible',
            user_id=user_id,
            query=query,
            required=MetadataRequired(
                include=['entry_id', 'upload_id', 'last_processing_time']
            ),
            pagination=MetadataPagination(page_size=100, page_after_value=next_page),
        )
        all_entries.extend(response.data)
        next_page = response.pagination.next_page_after_value
        if not next_page:
            return all_entries


def read_archive(entry: dict, required: dict | str = '*'):
    upload_id = entry['upload_id']
    entry_id = entry['entry_id']
    files = StagingUploadFiles(upload_id)
    reader = RequiredReader(required, resolve_inplace=True)
    with files.read_archive(entry_id) as archive:
        return reader.read(archive, entry_id, upload_id)


def hydrate_entries(entries: list[dict], required: dict | str = '*') -> list[dict]:
    hydrated = []
    for entry in entries:
        item = entry.copy()
        item['data'] = read_archive(entry, required).get('data', {})
        hydrated.append(item)
    return hydrated


_DEPOSITION_FIELD_MAPPINGS = {
    'Sputtering': {
        'parameters': 'deposition_parameters',
        'time': 'deposition_time',
        'pressure': 'sputter_pressure',
        'temperature': 'deposition_true_temperature',
    },
    'Rapid Thermal Processing': {
        'parameters': 'overview',
        'time': 'annealing_time',
        'pressure': 'annealing_pressure',
        'temperature': 'annealing_temperature',
    },
}


def merge_depositions(entries: list[dict], method: str) -> tuple[dict, list[str]]:
    by_lab: dict[str, dict] = {}
    warnings: list[str] = []
    field_mapping = _DEPOSITION_FIELD_MAPPINGS.get(
        method, _DEPOSITION_FIELD_MAPPINGS['Rapid Thermal Processing']
    )
    for entry in _newest_entries(entries):
        data = entry.get('data', {})
        params = data.get(field_mapping['parameters'], {})
        lab_ids = [
            item.get('lab_id') for item in data.get('samples', []) if item.get('lab_id')
        ]
        if not lab_ids:
            warnings.append(
                f'{method} entry {entry.get("entry_id", "unknown")} has no associated laboratory identifier'
            )
        for lab_id in lab_ids:
            deposit = {
                'deposition/time': params.get(field_mapping['time']),
                'deposition/pressure': params.get(field_mapping['pressure']),
                'deposition/temperature': params.get(field_mapping['temperature']),
                'deposition/material_space': params.get('material_space'),
                'deposition/operator': entry.get('main_author', {}).get(
                    'name', 'unknown'
                ),
                'deposition/interpolation': 'None',
                'deposition/source': _upload_archive_reference(entry),
                'deposition/method': method,
                'deposition/upload_id': entry['upload_id'],
            }
            if lab_id not in by_lab:
                by_lab[lab_id] = deposit
    return by_lab, warnings


def apply_cleaving(
    entries: list[dict], library_data: dict, warnings: list[str]
) -> dict:
    for entry in entries:
        child_libraries = entry.get('data', {}).get('child_libraries', [])
        for child in child_libraries:
            child_lab_id = child.get('lab_id')
            if not child_lab_id:
                warnings.append(
                    f'Cleaving entry {entry.get("entry_id", "unknown")} has no child laboratory identifier'
                )
                continue
            parent_lab_id = '_'.join(child_lab_id.split('_')[:-1])
            if parent_lab_id not in library_data:
                warnings.append(
                    f'Cleaved library {child_lab_id} has unmatched parent {parent_lab_id}'
                )
                library_data[child_lab_id] = {}
            else:
                library_data[child_lab_id] = library_data[parent_lab_id].copy()
    return library_data


def build_edx_samples(
    edx_entries: list[dict], library_data: dict, libraries: dict, warnings: list[str]
) -> dict:
    sample_data: dict[str, dict] = defaultdict(dict)
    for entry in _newest_entries(edx_entries):
        edx_ref = _upload_archive_reference(entry)
        associated_libraries = {
            item.get('lab_id')
            for item in entry.get('data', {}).get('samples', [])
            if item.get('lab_id')
        }
        if not associated_libraries:
            warnings.append(
                f'EDX entry {entry["entry_id"]} has no associated laboratory identifier'
            )
        for library_lab_id in associated_libraries:
            if library_lab_id not in library_data:
                warnings.append(
                    f'EDX library {library_lab_id} has no deposition record'
                )
            if library_lab_id not in libraries:
                warnings.append(
                    f'EDX library {library_lab_id} has no combinatorial library reference'
                )
            for index, result in enumerate(entry.get('data', {}).get('results', [])):
                lab_id = f'{library_lab_id}_{index}'
                if lab_id in sample_data[library_lab_id]:
                    continue
                thickness = result.get('layer_thickness')
                if thickness is not None:
                    thickness *= 1e9
                values = {
                    'sample_number': index,
                    'library/lab_id': library_lab_id,
                    'library/reference': libraries.get(library_lab_id, {}).get(
                        'reference'
                    ),
                    'library/upload_id': libraries.get(library_lab_id, {}).get(
                        'upload_id'
                    ),
                    'thickness/value': thickness,
                    'thickness/source': edx_ref,
                    'thickness/interpolation': 'None',
                    'position/x': result.get('x_relative'),
                    'position/y': result.get('y_relative'),
                    'composition/source': edx_ref,
                    'composition/interpolation': 'None',
                }
                for quantification in result.get('quantifications', []):
                    element = quantification.get('element')
                    if not element:
                        warnings.append(
                            f'EDX entry {entry["entry_id"]} result {index} has no element name'
                        )
                        continue
                    values[f'composition/{element}'] = quantification.get(
                        'atomic_fraction'
                    )
                sample_data[library_lab_id][lab_id] = {
                    **library_data.get(library_lab_id, {}).copy(),
                    **values,
                }
    return dict(sample_data)


def convert_to_archive_samples(sample_data: dict) -> list[dict]:
    m_def_name = 'dtu_nanolab.schema_packages.sample.DTUCombinatorialSample'
    try:
        from nomad_dtu_nanolab_plugin.schema_packages.sample import (
            DTUCombinatorialSample,
        )

        m_def_name = DTUCombinatorialSample.m_def.qualified_name()
        quantities = DTUCombinatorialSample.m_def.all_quantities
        sub_sections = DTUCombinatorialSample.m_def.all_sub_sections
    except Exception:
        quantities = set()
        sub_sections = set()

    flat = {
        lab_id: sample
        for library_samples in sample_data.values()
        for lab_id, sample in library_samples.items()
    }
    samples = []
    for lab_id, values in flat.items():
        sample = defaultdict(dict)
        sample['m_def'] = m_def_name
        sample['lab_id'] = lab_id
        for key, value in values.items():
            if value is None:
                continue
            if key in quantities:
                sample[key] = value
            elif '/' in key:
                section, quantity = key.split('/', 1)
                if section in sub_sections or not sub_sections:
                    sample[section][quantity] = value
        samples.append(dict(sample))
    return samples


@activity.defn
async def create_combinatorial_samples(
    data: CreateCombinatorialSamplesInput,
) -> CreateCombinatorialSamplesOutput:
    output = CreateCombinatorialSamplesOutput(destination_upload_id=data.upload_id)
    warnings: list[str] = []

    try:
        sputtering_entries = hydrate_entries(
            search_entries(
                'nomad_dtu_nanolab_plugin.schema_packages.sputtering.DTUSputtering',
                data.user_id,
                data.source_upload_ids,
            )
        )
        rtp_entries = hydrate_entries(
            search_entries(
                'nomad_dtu_nanolab_plugin.schema_packages.rtp.DtuRTP',
                data.user_id,
                data.source_upload_ids,
            )
        )
        cleaving_entries = hydrate_entries(
            search_entries(
                'nomad_dtu_nanolab_plugin.schema_packages.sample.DTULibraryCleaving',
                data.user_id,
                data.source_upload_ids,
            )
        )
        edx_entries = hydrate_entries(
            search_entries(
                'nomad_dtu_nanolab_plugin.schema_packages.edx.EDXMeasurement',
                data.user_id,
                data.source_upload_ids,
            )
        )
        library_entries = hydrate_entries(
            search_entries(
                'nomad_dtu_nanolab_plugin.schema_packages.sample.DTUCombinatorialLibrary',
                data.user_id,
                data.source_upload_ids,
            )
        )

        sputtering, sputtering_warnings = merge_depositions(
            sputtering_entries, 'Sputtering'
        )
        rtp, rtp_warnings = merge_depositions(rtp_entries, 'Rapid Thermal Processing')
        sputtering.update(rtp)
        warnings.extend(sputtering_warnings + rtp_warnings)
        apply_cleaving(cleaving_entries, sputtering, warnings)

        libraries = {}
        for entry in _newest_entries(library_entries):
            lab_id = entry.get('data', {}).get('lab_id')
            if lab_id and lab_id not in libraries:
                libraries[lab_id] = {
                    'reference': _upload_archive_reference(entry),
                    'upload_id': entry['upload_id'],
                }

        sample_data = build_edx_samples(edx_entries, sputtering, libraries, warnings)
        samples = convert_to_archive_samples(sample_data)

        output.warnings = warnings
        upload_files = StagingUploadFiles(data.upload_id)
        directory_created = False

        for sample in samples:
            lab_id = sample['lab_id']
            relative_path = f'{RAW_DIRECTORY}/{lab_id}.archive.json'
            content = json.dumps(
                {'data': sample}, sort_keys=True, indent=2, ensure_ascii=False
            ).encode()
            changed = True
            if upload_files.raw_path_exists(relative_path):
                with upload_files.raw_file(relative_path, 'rb') as existing:
                    try:
                        changed = normalize_archive(json.load(existing)) != (
                            normalize_archive({'data': sample})
                        )
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        changed = True
            if changed and not data.dry_run:
                if not directory_created:
                    upload_files.raw_create_directory(RAW_DIRECTORY)
                    directory_created = True
                with upload_files.raw_file(relative_path, 'wb') as destination:
                    destination.write(content)
            output.archives.append(
                ArchiveLocation(
                    lab_id=lab_id,
                    upload_id=data.upload_id,
                    relative_path=relative_path,
                    changed=changed,
                )
            )
            if changed:
                output.generated += 1
            else:
                output.unchanged += 1

        if not data.dry_run and output.generated:
            output.uploaded = True
            reprocess_upload(data.upload_id)
            output.triggered_reprocessing = True
    except Exception as exc:
        output.errors.append(str(exc))

    return output
