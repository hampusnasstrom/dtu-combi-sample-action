import asyncio
import io
import json
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from dtu_combi_sample_action.actions.create_combinatorial_samples import activities
from dtu_combi_sample_action.actions.create_combinatorial_samples.activities import (
    apply_cleaving,
    build_edx_samples,
    merge_depositions,
    normalize_archive,
)
from dtu_combi_sample_action.actions.create_combinatorial_samples.models import (
    CreateCombinatorialSamplesInput,
    CreateCombinatorialSamplesOutput,
)
from dtu_combi_sample_action.actions.create_combinatorial_samples.workflows import (
    CreateCombinatorialSamplesWorkflow,
)


@pytest.fixture
def activity_backend(monkeypatch):
    entries = {}
    archives = {}
    files = {}
    operations = []
    fail_write_paths = set()
    reprocess_failure = []

    def search(**kwargs):
        schema = kwargs['query']['section_defs.definition_qualified_name:all'][0]
        operations.append(('search', kwargs))
        return SimpleNamespace(
            data=entries.get(schema.rsplit('.', 1)[-1], []),
            pagination=SimpleNamespace(next_page_after_value=None),
        )

    class UploadFiles:
        def __init__(self, upload_id):
            self.upload_id = upload_id

        def read_archive(self, entry_id):
            operations.append(('read_archive', entry_id))
            return io.BytesIO(json.dumps(archives[entry_id]).encode())

        def raw_create_directory(self, path):
            operations.append(('mkdir', path))

        def raw_path_exists(self, path):
            operations.append(('exists', path))
            return path in files

        def raw_file(self, path, mode):
            operations.append((mode, path))
            if mode == 'rb':
                return io.BytesIO(files[path])
            if path in fail_write_paths:
                raise OSError(f'Could not write {path}')

            class Writer(io.BytesIO):
                def close(self):
                    files[path] = self.getvalue()
                    super().close()

            return Writer()

    class Reader:
        def __init__(self, *args, **kwargs):
            pass

        def read(self, archive, entry_id, upload_id):
            return json.load(archive)

    def reprocess(upload_id):
        operations.append(('reprocess', upload_id))
        if reprocess_failure:
            raise RuntimeError('Reprocessing could not be started')

    monkeypatch.setattr(activities, 'nomad_search', search)
    monkeypatch.setattr(activities, 'StagingUploadFiles', UploadFiles)
    monkeypatch.setattr(activities, 'RequiredReader', Reader)
    monkeypatch.setitem(
        sys.modules,
        'nomad.processing',
        SimpleNamespace(
            Upload=SimpleNamespace(
                get=lambda upload_id: SimpleNamespace(
                    process_upload=lambda: reprocess(upload_id)
                )
            )
        ),
    )

    def add(schema, entry_id, timestamp, data):
        entries.setdefault(schema, []).append(
            {
                'entry_id': entry_id,
                'upload_id': 'source',
                'last_processing_time': timestamp,
            }
        )
        archives[entry_id] = {'data': data}

    def run(dry_run=False):
        return asyncio.run(
            activities.create_combinatorial_samples(
                CreateCombinatorialSamplesInput(
                    upload_id='destination', user_id='user', dry_run=dry_run
                )
            )
        )

    return SimpleNamespace(
        add=add,
        run=run,
        entries=entries,
        files=files,
        operations=operations,
        fail_write_paths=fail_write_paths,
        reprocess_failure=reprocess_failure,
    )


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize(
    ('schema', 'parameters', 'time_field'),
    [
        ('DTUSputtering', 'deposition_parameters', 'deposition_time'),
        ('DtuRTP', 'overview', 'annealing_time'),
    ],
)
def test_activity_selects_newest_deposition_with_smallest_id_on_tie(
    activity_backend, reverse, schema, parameters, time_field
):
    backend = activity_backend
    for entry_id, timestamp, time in [
        ('0-old', '2023-01-01', 1),
        ('z', '2024-01-01', 2),
        ('a', '2024-01-01', 3),
    ]:
        backend.add(
            schema,
            entry_id,
            timestamp,
            {
                'samples': [{'lab_id': 'L1'}],
                parameters: {time_field: time},
            },
        )
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{}]},
    )
    if reverse:
        backend.entries[schema].reverse()

    output = backend.run()

    assert not output.errors
    archive = json.loads(backend.files[output.archives[0].relative_path])
    expected_time = 3
    assert archive['data']['deposition']['time'] == expected_time
    assert archive['data']['deposition']['source'] == '../uploads/source/archive/a#data'
    assert all(
        'last_processing_time' in operation[1]['required'].include
        for operation in backend.operations
        if operation[0] == 'search'
    )


@pytest.mark.parametrize('reverse', [False, True])
def test_activity_selects_newest_library_reference_with_smallest_id_on_tie(
    activity_backend, reverse
):
    backend = activity_backend
    for entry_id, timestamp in [
        ('0-old', '2023-01-01'),
        ('a', '2024-01-01'),
        ('z', '2024-01-01'),
    ]:
        backend.add('DTUCombinatorialLibrary', entry_id, timestamp, {'lab_id': 'L1'})
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{}]},
    )
    if reverse:
        backend.entries['DTUCombinatorialLibrary'].reverse()

    output = backend.run()

    assert not output.errors
    archive = json.loads(backend.files[output.archives[0].relative_path])
    assert archive['data']['library']['reference'] == '../uploads/source/archive/a#data'


@pytest.mark.parametrize('reverse', [False, True])
def test_activity_selects_newest_edx_per_sample_with_smallest_id_on_tie(
    activity_backend, reverse
):
    backend = activity_backend
    for entry_id, timestamp, thickness in [
        ('0-old', '2023-01-01', 1e-9),
        ('z', '2024-01-01', 2e-9),
        ('a', '2024-01-01', 3e-9),
    ]:
        results = [{'layer_thickness': thickness}]
        if entry_id == '0-old':
            results.append({'layer_thickness': 4e-9})
        backend.add(
            'EDXMeasurement',
            entry_id,
            timestamp,
            {'samples': [{'lab_id': 'L1'}], 'results': results},
        )
    if reverse:
        backend.entries['EDXMeasurement'].reverse()

    output = backend.run()

    assert not output.errors
    expected_sample_count = 2
    assert output.generated == expected_sample_count
    archives = {
        archive.lab_id: json.loads(backend.files[archive.relative_path])['data']
        for archive in output.archives
    }
    assert archives['L1_0']['thickness']['value'] == pytest.approx(3)
    assert archives['L1_0']['thickness']['source'] == '../uploads/source/archive/a#data'
    assert archives['L1_1']['thickness']['value'] == pytest.approx(4)


def test_activity_dry_run_is_read_only_and_reports_existing_and_changed_archives(
    activity_backend,
):
    backend = activity_backend
    backend.files['unrelated.txt'] = b'untouched'
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {
            'samples': [{'lab_id': 'L1'}],
            'results': [{'layer_thickness': 1e-9}, {'layer_thickness': 2e-9}],
        },
    )
    absent = backend.run(dry_run=True)
    assert not absent.errors
    assert (absent.generated, absent.unchanged) == (2, 0)
    assert absent.destination_upload_id == 'destination'
    assert {archive.relative_path for archive in absent.archives} == {
        'automatic-combinatorial-samples/L1_0.archive.json',
        'automatic-combinatorial-samples/L1_1.archive.json',
    }
    assert all(archive.changed for archive in absent.archives)
    assert {archive.upload_id for archive in absent.archives} == {'destination'}
    assert not absent.uploaded and not absent.triggered_reprocessing
    assert backend.files == {'unrelated.txt': b'untouched'}
    assert not any(op[0] in ('mkdir', 'wb') for op in backend.operations)
    assert not any(op[0] == 'reprocess' for op in backend.operations)

    written = backend.run()
    assert not written.errors
    assert (written.generated, written.unchanged) == (2, 0)
    writes = [op for op in backend.operations if op[0] == 'wb']
    reprocesses = [op for op in backend.operations if op[0] == 'reprocess']
    assert len(writes) == written.generated
    assert reprocesses == [('reprocess', 'destination')]
    assert backend.operations.index(reprocesses[0]) > max(
        backend.operations.index(write) for write in writes
    )
    assert written.uploaded and written.triggered_reprocessing
    original = backend.files.copy()

    backend.operations.clear()
    unchanged = backend.run()
    assert not unchanged.errors
    assert (unchanged.generated, unchanged.unchanged) == (0, 2)
    assert not unchanged.uploaded and not unchanged.triggered_reprocessing
    assert not any(op[0] in ('mkdir', 'wb', 'reprocess') for op in backend.operations)

    # Change just one existing archive; keep the other byte-for-byte identical.
    backend.files['automatic-combinatorial-samples/L1_0.archive.json'] = b'old'
    backend.operations.clear()

    preview = backend.run(dry_run=True)
    assert not preview.errors
    assert (preview.generated, preview.unchanged) == (1, 1)
    assert {archive.lab_id: archive.changed for archive in preview.archives} == {
        'L1_0': True,
        'L1_1': False,
    }
    assert not preview.uploaded and not preview.triggered_reprocessing
    assert backend.files['automatic-combinatorial-samples/L1_0.archive.json'] == b'old'
    assert (
        backend.files['automatic-combinatorial-samples/L1_1.archive.json']
        == (original['automatic-combinatorial-samples/L1_1.archive.json'])
    )
    assert not any(op[0] in ('mkdir', 'wb') for op in backend.operations)
    assert not any(op[0] == 'reprocess' for op in backend.operations)

    backend.operations.clear()
    updated = backend.run()
    assert not updated.errors
    assert (updated.generated, updated.unchanged) == (1, 1)
    assert updated.uploaded and updated.triggered_reprocessing
    assert backend.files == original
    assert [op for op in backend.operations if op[0] == 'wb'] == [
        ('wb', 'automatic-combinatorial-samples/L1_0.archive.json')
    ]
    assert [op for op in backend.operations if op[0] == 'reprocess'] == [
        ('reprocess', 'destination')
    ]


def test_activity_does_not_reprocess_when_a_changed_archive_write_fails(
    activity_backend,
):
    backend = activity_backend
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{}]},
    )
    path = 'automatic-combinatorial-samples/L1_0.archive.json'
    backend.fail_write_paths.add(path)

    output = backend.run()

    assert output.errors
    assert output.destination_upload_id == 'destination'
    assert not output.uploaded and not output.triggered_reprocessing
    assert not any(op[0] == 'reprocess' for op in backend.operations)
    assert path not in backend.files


def test_activity_does_not_reprocess_after_a_partial_write_failure(activity_backend):
    backend = activity_backend
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{}, {}]},
    )
    first = 'automatic-combinatorial-samples/L1_0.archive.json'
    second = 'automatic-combinatorial-samples/L1_1.archive.json'
    backend.fail_write_paths.add(second)

    output = backend.run()

    assert output.errors == [f'Could not write {second}']
    assert first in backend.files and second not in backend.files
    assert not output.uploaded and not output.triggered_reprocessing
    assert not any(op[0] == 'reprocess' for op in backend.operations)


def test_activity_reports_successful_upload_when_reprocessing_fails(activity_backend):
    backend = activity_backend
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{}]},
    )
    backend.reprocess_failure.append(True)

    output = backend.run()

    assert output.errors == ['Reprocessing could not be started']
    assert output.uploaded and not output.triggered_reprocessing
    assert len([op for op in backend.operations if op[0] == 'reprocess']) == 1


def test_activity_preserves_rtp_precedence_and_missing_source_warnings(
    activity_backend,
):
    backend = activity_backend
    backend.add(
        'DTUSputtering',
        'sputter',
        '2025-01-01',
        {
            'samples': [{'lab_id': 'L1'}],
            'deposition_parameters': {'deposition_time': 10},
        },
    )
    backend.add(
        'DtuRTP',
        'rtp',
        '2020-01-01',
        {'samples': [{'lab_id': 'L1'}], 'overview': {'annealing_time': 20}},
    )
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}, {'lab_id': 'L2'}], 'results': [{}]},
    )
    output = backend.run()

    assert not output.errors
    archives = {
        archive.lab_id: json.loads(backend.files[archive.relative_path])['data']
        for archive in output.archives
    }
    expected_rtp_time = 20
    assert archives['L1_0']['deposition']['time'] == expected_rtp_time
    assert archives['L1_0']['deposition']['method'] == 'Rapid Thermal Processing'
    assert 'deposition' not in archives['L2_0']
    assert any('L2 has no deposition record' in warning for warning in output.warnings)
    assert any(
        'L1 has no combinatorial library reference' in warning
        for warning in output.warnings
    )
    assert any(
        'L2 has no combinatorial library reference' in warning
        for warning in output.warnings
    )


def test_activity_uses_processing_time_over_flags_and_orders_missing_times_last(
    activity_backend,
):
    backend = activity_backend
    for entry_id, timestamp, thickness in [
        ('a-missing', None, 1e-9),
        ('z-earlier', '2024-01-01T10:00:00+00:00', 2e-9),
        ('y-later', '2024-01-01T12:00:00+01:00', 3e-9),
    ]:
        backend.add(
            'EDXMeasurement',
            entry_id,
            timestamp,
            {
                'samples': [{'lab_id': 'L1'}],
                'results': [{'layer_thickness': thickness}],
            },
        )
        backend.entries['EDXMeasurement'][-1]['processed'] = True
        backend.entries['EDXMeasurement'][-1]['published'] = True

    output = backend.run()

    assert not output.errors
    archive = json.loads(backend.files[output.archives[0].relative_path])
    assert archive['data']['thickness']['source'] == (
        '../uploads/source/archive/y-later#data'
    )


def test_activity_breaks_ties_when_processing_times_are_missing(activity_backend):
    backend = activity_backend
    for entry_id, timestamp in [('z', None), ('a', '')]:
        backend.add(
            'EDXMeasurement',
            entry_id,
            timestamp,
            {'samples': [{'lab_id': 'L1'}], 'results': [{}]},
        )

    output = backend.run()

    assert not output.errors
    archive = json.loads(backend.files[output.archives[0].relative_path])
    assert archive['data']['thickness']['source'] == '../uploads/source/archive/a#data'


def test_rtp_overwrites_sputtering_deposition_fields():
    sputtering = [
        {
            'entry_id': 's1',
            'upload_id': 'u1',
            'data': {
                'deposition_parameters': {'deposition_time': 10, 'material_space': 'A'},
                'samples': [{'lab_id': 'L1'}],
            },
        }
    ]
    rtp = [
        {
            'entry_id': 'r1',
            'upload_id': 'u2',
            'data': {
                'overview': {'annealing_time': 20, 'material_space': 'B'},
                'samples': [{'lab_id': 'L1'}],
            },
        }
    ]
    sputtering_data, _ = merge_depositions(sputtering, 'Sputtering')
    rtp_data, _ = merge_depositions(rtp, 'Rapid Thermal Processing')
    sputtering_data.update(rtp_data)
    expected_rtp_time = 20
    assert sputtering_data['L1']['deposition/time'] == expected_rtp_time
    assert sputtering_data['L1']['deposition/material_space'] == 'B'


@pytest.mark.parametrize(
    ('method', 'parameters', 'expected_fields'),
    [
        (
            'Sputtering',
            {
                'deposition_parameters': {
                    'deposition_time': 10,
                    'sputter_pressure': 0.1,
                    'deposition_true_temperature': 200,
                    'material_space': 'Sputtering material',
                },
                'overview': {
                    'annealing_time': 20,
                    'annealing_pressure': 0.2,
                    'annealing_temperature': 300,
                },
            },
            {
                'deposition/time': 10,
                'deposition/pressure': 0.1,
                'deposition/temperature': 200,
                'deposition/material_space': 'Sputtering material',
            },
        ),
        (
            'Rapid Thermal Processing',
            {
                'deposition_parameters': {
                    'deposition_time': 10,
                    'sputter_pressure': 0.1,
                    'deposition_true_temperature': 200,
                },
                'overview': {
                    'annealing_time': 20,
                    'annealing_pressure': 0.2,
                    'annealing_temperature': 300,
                    'material_space': 'RTP material',
                },
            },
            {
                'deposition/time': 20,
                'deposition/pressure': 0.2,
                'deposition/temperature': 300,
                'deposition/material_space': 'RTP material',
            },
        ),
    ],
)
def test_merge_depositions_maps_method_specific_parameters(
    method, parameters, expected_fields
):
    merged, warnings = merge_depositions(
        [
            {
                'entry_id': 'deposition',
                'upload_id': 'upload',
                'data': {'samples': [{'lab_id': 'L1'}], **parameters},
            }
        ],
        method,
    )

    assert all(merged['L1'][key] == value for key, value in expected_fields.items())
    assert warnings == []


def test_cleaving_preserves_parent_deposition_and_warns_when_missing():
    library_data = {'L1': {'deposition/time': 10}}
    warnings = []
    result = apply_cleaving(
        [
            {
                'entry_id': 'c1',
                'data': {
                    'child_libraries': [{'lab_id': 'L1_A'}, {'lab_id': 'missing_child'}]
                },
            }
        ],
        library_data,
        warnings,
    )
    expected_deposition_time = 10
    assert result['L1_A']['deposition/time'] == expected_deposition_time
    assert result['missing_child'] == {}
    assert any(
        'missing_child' in warning or 'unmatched parent' in warning
        for warning in warnings
    )


def test_edx_generates_all_associated_library_samples_and_reports_missing_element():
    edx = [
        {
            'entry_id': 'e1',
            'upload_id': 'u1',
            'data': {
                'samples': [{'lab_id': 'L1'}, {'lab_id': 'L2'}],
                'results': [
                    {
                        'layer_thickness': 1e-9,
                        'x_relative': 0.1,
                        'y_relative': 0.2,
                        'quantifications': [
                            {'element': None, 'atomic_fraction': 0.5},
                            {'element': 'Al', 'atomic_fraction': 0.5},
                        ],
                    }
                ],
            },
        }
    ]
    libraries = {'L1': {'reference': 'ref1', 'upload_id': 'u1'}}
    warnings = []
    samples = build_edx_samples(
        edx, {'L1': {'deposition/time': 10}}, libraries, warnings
    )
    assert 'L1_0' in samples['L1']
    assert 'L2_0' in samples['L2']
    assert samples['L1']['L1_0']['thickness/value'] == 1
    assert 'composition/Al' in samples['L1']['L1_0']
    assert any('no element name' in warning for warning in warnings)
    assert any('no combinatorial library reference' in warning for warning in warnings)


def test_normalized_archive_hash_is_order_and_format_insensitive():
    left = {'lab_id': 'L1', 'deposition': {'time': 10}}
    right = {'deposition': {'time': 10}, 'lab_id': 'L1'}
    assert normalize_archive(left) == normalize_archive(right)


def test_activity_treats_semantically_equivalent_json_as_unchanged(activity_backend):
    backend = activity_backend
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{'layer_thickness': 1e-9}]},
    )
    initial = backend.run()
    path = initial.archives[0].relative_path
    archive = json.loads(backend.files[path])
    archive['data'] = dict(reversed(list(archive['data'].items())))
    backend.files[path] = json.dumps(archive, separators=(',', ':')).encode()
    original = backend.files[path]
    backend.operations.clear()

    output = backend.run()

    assert not output.errors
    assert (output.generated, output.unchanged) == (0, 1)
    assert not output.archives[0].changed
    assert not output.uploaded and not output.triggered_reprocessing
    assert backend.files[path] == original
    assert not any(op[0] in ('mkdir', 'wb', 'reprocess') for op in backend.operations)


def test_activity_generates_samples_for_cleaved_and_unmatched_libraries(
    activity_backend,
):
    backend = activity_backend
    backend.add(
        'DTUSputtering',
        'sputter',
        '2024-01-01',
        {
            'samples': [{'lab_id': 'wafer_1'}],
            'deposition_parameters': {'deposition_time': 42},
        },
    )
    backend.add(
        'DTULibraryCleaving',
        'cleave',
        '2024-01-01',
        {
            'child_libraries': [
                {'lab_id': 'wafer_1_A'},
                {'lab_id': 'unknown_B'},
                {},
            ]
        },
    )
    backend.add(
        'DTUCombinatorialLibrary',
        'library',
        '2024-01-01',
        {'lab_id': 'wafer_1_A'},
    )
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {
            'samples': [{'lab_id': 'wafer_1_A'}, {'lab_id': 'unknown_B'}],
            'results': [
                {
                    'layer_thickness': 2e-9,
                    'quantifications': [
                        {'element': None, 'atomic_fraction': 0.1},
                        {'element': 'Al', 'atomic_fraction': 0.9},
                    ],
                },
                {'layer_thickness': 3e-9},
            ],
        },
    )

    output = backend.run()

    assert not output.errors
    expected_sample_count = 4
    assert output.generated == expected_sample_count
    archives = {
        archive.lab_id: json.loads(backend.files[archive.relative_path])['data']
        for archive in output.archives
    }
    assert set(archives) == {
        'wafer_1_A_0',
        'wafer_1_A_1',
        'unknown_B_0',
        'unknown_B_1',
    }
    expected_deposition_time = 42
    assert archives['wafer_1_A_0']['deposition']['time'] == expected_deposition_time
    assert archives['wafer_1_A_0']['deposition']['source'] == (
        '../uploads/source/archive/sputter#data'
    )
    assert archives['wafer_1_A_0']['library']['reference'] == (
        '../uploads/source/archive/library#data'
    )
    assert 'deposition' not in archives['unknown_B_0']
    assert archives['unknown_B_0']['thickness']['value'] == pytest.approx(2)
    assert archives['wafer_1_A_1']['thickness']['value'] == pytest.approx(3)
    assert any('unknown_B has unmatched parent unknown' in w for w in output.warnings)
    assert any(
        'cleave has no child laboratory identifier' in w for w in output.warnings
    )
    assert any('has no element name' in w for w in output.warnings)
    assert any(
        'unknown_B has no combinatorial library reference' in w for w in output.warnings
    )


def test_activity_warns_when_source_records_have_no_laboratory_ids(activity_backend):
    backend = activity_backend
    backend.add('DTUSputtering', 'sputter', '2024-01-01', {'samples': [{}]})
    backend.add('DtuRTP', 'rtp', '2024-01-01', {'samples': []})
    backend.add('EDXMeasurement', 'edx', '2024-01-01', {'results': [{}]})

    output = backend.run(dry_run=True)

    assert not output.errors
    assert output.archives == []
    assert any(
        'Sputtering entry sputter has no associated' in w for w in output.warnings
    )
    assert any(
        'Rapid Thermal Processing entry rtp has no associated' in w
        for w in output.warnings
    )
    assert any('EDX entry edx has no associated' in w for w in output.warnings)


@pytest.mark.parametrize('dry_run', [False, True])
def test_activity_detects_changed_json_values(activity_backend, dry_run):
    backend = activity_backend
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{'layer_thickness': 1e-9}]},
    )
    initial = backend.run()
    path = initial.archives[0].relative_path
    archive = json.loads(backend.files[path])
    archive['data']['thickness']['value'] = 999
    backend.files[path] = json.dumps(archive).encode()
    original = backend.files[path]
    backend.operations.clear()

    output = backend.run(dry_run=dry_run)

    assert not output.errors
    assert (output.generated, output.unchanged) == (1, 0)
    assert output.archives[0].changed
    assert output.uploaded is not dry_run
    assert output.triggered_reprocessing is not dry_run
    if dry_run:
        assert backend.files[path] == original
        assert not any(
            op[0] in ('mkdir', 'wb', 'reprocess') for op in backend.operations
        )
    else:
        assert json.loads(backend.files[path])['data']['thickness']['value'] == 1
        assert [op for op in backend.operations if op[0] == 'reprocess'] == [
            ('reprocess', 'destination')
        ]


def test_workflow_configures_activity_retries_and_forwards_output(monkeypatch):
    from dtu_combi_sample_action.actions.create_combinatorial_samples import workflows

    expected = CreateCombinatorialSamplesOutput(generated=2)
    execute_activity = AsyncMock(return_value=expected)
    monkeypatch.setattr(workflows.workflow, 'execute_activity', execute_activity)
    data = CreateCombinatorialSamplesInput(upload_id='upload', user_id='user')

    result = asyncio.run(CreateCombinatorialSamplesWorkflow().run(data))

    assert result is expected
    args, kwargs = execute_activity.call_args
    assert args == (activities.create_combinatorial_samples, data)
    assert kwargs['start_to_close_timeout'] == timedelta(minutes=10)
    expected_maximum_attempts = 3
    assert kwargs['retry_policy'].maximum_attempts == expected_maximum_attempts


def test_workflow_returns_reported_activity_errors_without_requesting_retry(
    activity_backend, monkeypatch
):
    from dtu_combi_sample_action.actions.create_combinatorial_samples import workflows

    backend = activity_backend
    backend.add(
        'EDXMeasurement',
        'edx',
        '2024-01-01',
        {'samples': [{'lab_id': 'L1'}], 'results': [{}]},
    )
    backend.reprocess_failure.append(True)
    activity_result = backend.run()
    execute_activity = AsyncMock(return_value=activity_result)
    monkeypatch.setattr(workflows.workflow, 'execute_activity', execute_activity)
    data = CreateCombinatorialSamplesInput(upload_id='destination', user_id='user')

    result = asyncio.run(CreateCombinatorialSamplesWorkflow().run(data))

    assert result.errors == ['Reprocessing could not be started']
    assert result.uploaded and not result.triggered_reprocessing
    execute_activity.assert_awaited_once()


def test_workflow_propagates_activity_failure(monkeypatch):
    from dtu_combi_sample_action.actions.create_combinatorial_samples import workflows

    execute_activity = AsyncMock(side_effect=RuntimeError('activity failed'))
    monkeypatch.setattr(workflows.workflow, 'execute_activity', execute_activity)
    data = CreateCombinatorialSamplesInput(upload_id='upload', user_id='user')

    with pytest.raises(RuntimeError, match='activity failed'):
        asyncio.run(CreateCombinatorialSamplesWorkflow().run(data))

    assert execute_activity.await_count == 1
