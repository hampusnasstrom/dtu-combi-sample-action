from dtu_combi_sample_action.actions.create_combinatorial_samples.activities import (
    apply_cleaving,
    build_edx_samples,
    merge_depositions,
    normalize_archive,
)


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
