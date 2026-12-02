"""感知色名边界审计脚本的采样、素材、导入与报告契约测试"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
from collections import Counter
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / 'scripts' / 'audit_color_name_boundaries.py'
MODEL_PATH = ROOT / 'color_data' / 'naming' / 'color_name_model.json'
FIXED_TIME = '2026-12-03T00:00:00+08:00'
SAMPLE_COUNT = 160


def _load_module(module_name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_jsonl(path: Path | str) -> list[dict]:
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _answer_file(path: Path, rows: list[dict]) -> Path:
    path.write_text(
        '\n'.join(json.dumps(row, ensure_ascii=False) for row in rows) + '\n',
        encoding='utf-8', newline='\n')
    return path


def _hue_delta(left: float, right: float) -> float:
    difference = abs(left - right) % 360.0
    return min(difference, 360.0 - difference)


@pytest.fixture(scope='module')
def audit() -> ModuleType:
    return _load_module('_test_boundary_audit', SCRIPT_PATH)


@pytest.fixture(scope='module')
def batch(audit: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict:
    root = tmp_path_factory.mktemp('boundary_audit')
    return audit.build_batch('pilot-seed0', 0, FIXED_TIME, output_root=root)


@pytest.fixture
def payload(batch: dict) -> dict:
    return copy.deepcopy(batch)


def test_generate_is_reproducible(audit: ModuleType, batch: dict,
                                  tmp_path: Path) -> None:
    second = audit.build_batch('pilot-seed0', 0, FIXED_TIME,
                               output_root=tmp_path / 'second')
    assert second['samples'] == batch['samples']
    assert second['rejected'] == batch['rejected']
    assert second['batch'] == batch['batch']
    for round_key in ('1', '2', '3'):
        left = batch['sheets']['visual'][round_key]
        right = second['sheets']['visual'][round_key]
        for field in ('sha256', 'order', 'patches', 'ok', 'mismatches'):
            assert left[field] == right[field]
    json.dumps(batch, ensure_ascii=False, sort_keys=True)


def test_samples_are_deduped_and_recomputed(audit: ModuleType, batch: dict) -> None:
    rgb_keys = {tuple(sample['rgb']) for sample in batch['samples']}
    ids = {sample['sample_id'] for sample in batch['samples']}
    assert len(rgb_keys) == SAMPLE_COUNT
    assert len(ids) == SAMPLE_COUNT
    for sample in batch['samples']:
        rgb = tuple(sample['rgb'])
        assert sample['hex'] == '#{:02x}{:02x}{:02x}'.format(*rgb)
        lab = audit.color_space.srgb255_to_oklab(rgb)
        L, C, h = (float(value) for value in audit.color_space.oklab_to_lch(lab))
        assert abs(sample['oklch']['L'] - L) <= 1e-6
        assert abs(sample['oklch']['C'] - C) <= 1e-6
        assert _hue_delta(sample['oklch']['h'], h) <= 1e-4
        assert sample['stratum'] in sample['strata']
        assert len(sample['strata']) == len(set(sample['strata']))
        for name in sample['strata']:
            if name not in audit.WINDOWS:
                assert name in {sample['stratum'], 'five_anchor_neighborhood'}
                continue
            assert audit._in_window(L, C, h, audit.WINDOWS[name])
        expected_group = sample['anchor_group_id'] or f'sample:{sample["sample_id"]}'
        assert sample['group_id'] == expected_group
        assert sample['batch_id'] == 'pilot-seed0'
        assert sample['seed'] == 0


def test_strata_quotas_and_anchor_groups(audit: ModuleType, batch: dict) -> None:
    primary = Counter(sample['stratum'] for sample in batch['samples'])
    assert dict(primary) == audit.STRATUM_QUOTAS
    anchor_samples = [sample for sample in batch['samples']
                      if sample['anchor_group_id'] is not None]
    assert len(anchor_samples) == 40
    groups = Counter(sample['anchor_group_id'] for sample in anchor_samples)
    expected = {f'anchor:{anchor_id}': 8 for anchor_id, _ in audit.REGISTERED_SAMPLES}
    assert dict(groups) == expected
    rejects = Counter(item['reason'] for item in batch['rejected'])
    assert rejects['out_of_gamut'] > 0
    for item in batch['rejected']:
        assert item['stratum'] in audit.STRATA
        if item['reason'] == 'out_of_gamut':
            assert item['source_oklch'] is not None
            assert item['rgb'] is None


def test_contact_sheet_pixels_match_samples(audit: ModuleType, batch: dict) -> None:
    samples = {sample['sample_id']: sample for sample in batch['samples']}
    for round_key, sheet in batch['sheets']['visual'].items():
        assert sheet['ok'] is True
        assert sheet['mismatches'] == []
        assert sheet['patches'] == SAMPLE_COUNT
        assert len(sheet['order']) == SAMPLE_COUNT
        tasks = _read_jsonl(batch['tasks']['visual'][round_key]['path'])
        assert [task['sample_id'] for task in tasks] == sheet['order']
        with Image.open(sheet['path']) as image:
            matrix = np.asarray(image.convert('RGB'))
        for task in tasks:
            x, y = audit._cell_origin(int(task['cell_index']))
            center_x = x + audit.PATCH_SIZE // 2
            center_y = y + audit.PATCH_SIZE // 2
            expected = tuple(samples[task['sample_id']]['rgb'])
            actual = tuple(int(value) for value in matrix[center_y, center_x])
            assert actual == expected


def test_rounds_shuffle_independently(audit: ModuleType, batch: dict) -> None:
    sample_ids = {sample['sample_id'] for sample in batch['samples']}
    visual_orders = [tuple(batch['sheets']['visual'][key]['order'])
                     for key in ('1', '2', '3')]
    numeric_orders = [tuple(task['sample_id']
                            for task in _read_jsonl(batch['tasks']['numeric'][key]['path']))
                      for key in ('1', '2', '3')]
    assert len(set(visual_orders)) == 3
    assert len(set(numeric_orders)) == 3
    for order in visual_orders + numeric_orders:
        assert set(order) == sample_ids
    assert visual_orders != numeric_orders


def test_out_of_gamut_candidates_are_rejected(audit: ModuleType) -> None:
    radians = np.radians(30.0)
    out_of_gamut = np.array([0.5, 0.3 * np.cos(radians), 0.3 * np.sin(radians)])
    assert audit._oklab_to_rgb255(out_of_gamut) is None
    in_gamut = audit.color_space.srgb255_to_oklab((100, 100, 100))
    assert audit._oklab_to_rgb255(in_gamut) == (100, 100, 100)

    window = {'L': [0.5, 0.5], 'C': [0.3, 0.3], 'h': [[0.0, 360.0]]}
    samples, rejected = audit._collect_window(
        'probe', 5, 0, 'probe-batch', {}, window=window, attempts_limit=10)
    assert samples == []
    assert len(rejected) == 10
    assert {item['reason'] for item in rejected} == {'out_of_gamut'}
    assert all(item['source_oklch'] is not None for item in rejected)


def test_import_accepts_and_preserves_raw(audit: ModuleType, payload: dict,
                                          tmp_path: Path) -> None:
    ids = [sample['sample_id'] for sample in payload['samples']]
    source = _answer_file(tmp_path / 'visual_round1.jsonl', [
        {'sample_id': ids[0], 'raw_name': '灰蓝', 'tone_hint': '浅',
         'uncertain': False},
    ])
    run = audit.import_responses(
        payload, track='visual', round_index=1, source_path=source,
        model_id='probe-model', prompt_version='1.0',
        run_params={'temperature': 0}, imported_at=FIXED_TIME)
    assert run['valid'] == 1
    assert run['invalid'] == 0
    assert run['model_id'] == 'probe-model'
    assert run['source_sha256'] == audit._file_sha256(source)
    valid = [answer for answer in payload['answers'] if answer['status'] == 'ok']
    assert valid[0]['raw_name'] == '灰蓝'
    assert valid[0]['tone_hint'] == '浅'


def test_import_records_invalid_reasons(audit: ModuleType, payload: dict,
                                        tmp_path: Path) -> None:
    ids = [sample['sample_id'] for sample in payload['samples']]
    first, second = ids[0], ids[1]
    lines = [
        json.dumps({'sample_id': first, 'raw_name': '灰蓝', 'tone_hint': '浅',
                    'uncertain': False}, ensure_ascii=False),
        '{bad json',
        json.dumps({'sample_id': 's00000000', 'raw_name': '红', 'tone_hint': None,
                    'uncertain': False}, ensure_ascii=False),
        json.dumps({'sample_id': first, 'raw_name': '蓝', 'tone_hint': None,
                    'uncertain': False}, ensure_ascii=False),
        json.dumps({'sample_id': second, 'raw_name': '', 'tone_hint': None,
                    'uncertain': False}, ensure_ascii=False),
        json.dumps({'sample_id': second, 'raw_name': '蓝', 'tone_hint': None,
                    'uncertain': 'no'}, ensure_ascii=False),
    ]
    source = tmp_path / 'visual_round1.jsonl'
    source.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    run = audit.import_responses(
        payload, track='visual', round_index=1, source_path=source,
        model_id='probe-model', prompt_version='1.0', run_params={},
        imported_at=FIXED_TIME)
    assert run['valid'] == 1
    assert run['invalid'] == 5
    reasons = sorted(answer['invalid_reason'] for answer in payload['answers']
                     if answer['status'] == 'invalid')
    assert reasons == ['duplicate_answer', 'invalid_json', 'invalid_uncertain',
                       'missing_raw_name', 'unknown_sample_id']
    assert any(answer.get('raw_line') == '{bad json' for answer in payload['answers'])

    stats = audit._answer_stats(payload, payload['samples'])
    assert stats['expected_answers'] == SAMPLE_COUNT * 6
    assert stats['answered'] == 1
    assert stats['missing_answers'] == SAMPLE_COUNT * 6 - 1
    assert stats['invalid_lines'] == 5
    assert stats['invalid_rate'] == pytest.approx((SAMPLE_COUNT * 6 - 1) / (SAMPLE_COUNT * 6))
    assert stats['by_track']['visual']['1']['answered'] == 1


def test_import_replace_round(audit: ModuleType, payload: dict,
                              tmp_path: Path) -> None:
    ids = [sample['sample_id'] for sample in payload['samples']]
    source = _answer_file(tmp_path / 'visual_round1.jsonl', [
        {'sample_id': ids[0], 'raw_name': '灰蓝', 'tone_hint': None,
         'uncertain': False},
    ])
    audit.import_responses(
        payload, track='visual', round_index=1, source_path=source,
        model_id='probe-model', prompt_version='1.0', run_params={},
        imported_at=FIXED_TIME)
    with pytest.raises(ValueError):
        audit.import_responses(
            payload, track='visual', round_index=1, source_path=source,
            model_id='probe-model', prompt_version='1.0', run_params={},
            imported_at=FIXED_TIME)
    replacement = _answer_file(tmp_path / 'replacement.jsonl', [
        {'sample_id': sample_id, 'raw_name': '灰', 'tone_hint': None,
         'uncertain': False} for sample_id in ids[:2]
    ])
    run = audit.import_responses(
        payload, track='visual', round_index=1, source_path=replacement,
        model_id='probe-model', prompt_version='1.0', run_params={},
        imported_at=FIXED_TIME, replace=True)
    assert run['valid'] == 2
    assert len(payload['answers']) == 2
    assert len(payload['runs']) == 1


def test_generate_rejects_seed_change_before_writing_materials(
        audit: ModuleType, batch: dict, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    audit_path = tmp_path / 'audit.json'
    audit_path.write_text(json.dumps(batch, ensure_ascii=False), encoding='utf-8')
    written: list[dict] = []
    monkeypatch.setattr(audit, '_write_batch_materials',
                        lambda payload, output_root=None: written.append(payload))
    args = argparse.Namespace(seed=1, batch_id='pilot-seed0',
                              created_at=FIXED_TIME, audit_path=audit_path)
    with pytest.raises(ValueError, match='不能更换种子'):
        audit._cmd_generate(args)
    assert written == []
    assert json.loads(audit_path.read_text(encoding='utf-8')) == batch


def test_report_conservation(audit: ModuleType, batch: dict) -> None:
    model = audit._BaselineModel(MODEL_PATH)
    report = audit.build_report(batch, model, FIXED_TIME)
    assert len(report['proxy_samples']) == SAMPLE_COUNT
    assert sum(item['generated'] for item in report['strata_support'].values()) == SAMPLE_COUNT
    assert set(report['strata_support']) == set(audit.STRATA)
    assert report['rejected']['total'] == len(batch['rejected'])
    assert sum(report['rejected']['by_reason'].values()) == len(batch['rejected'])
    assert report['achromatic_axis']['count'] == 256
    assert [item['v'] for item in report['achromatic_axis']['samples']] == list(range(256))
    assert len(report['flip_audit']['anchors']) == len(audit.REGISTERED_SAMPLES)
    for anchor in report['flip_audit']['anchors']:
        assert anchor['comparison_count'] == anchor['neighbor_count'] - 1
        assert anchor['family_flips'] <= anchor['comparison_count']
        assert anchor['full_name_flips'] <= anchor['comparison_count']
    responses = report['responses']
    assert responses['expected_answers'] == SAMPLE_COUNT * 6
    assert responses['answered'] == 0
    assert responses['missing_answers'] == SAMPLE_COUNT * 6
    assert responses['invalid_rate'] == 1.0
    assert report['model']['matches_generation'] is True
    assert report['model']['registered_mismatches'] == []
    assert report['notes']


def test_registered_samples_match_documented_baseline(audit: ModuleType) -> None:
    model = audit._BaselineModel(MODEL_PATH)
    expected = {
        (100, 100, 100): ('brown', None, 'none', None, 0.535906),
        (0, 0, 1): ('blue', None, 'dark', None, 0.550347),
        (241, 243, 247): ('blue', None, 'light', None, 0.566899),
        (141, 81, 90): ('purple', None, 'light', None, 0.650182),
        (245, 229, 218): ('orange', 'gray', 'light', None, 0.262916),
    }
    for rgb, values in expected.items():
        family, secondary, tone, modifier, confidence = values
        output = model.classify(rgb)
        assert output['family_id'] == family, rgb
        assert output['secondary_family_id'] == secondary, rgb
        assert output['tone_id'] == tone, rgb
        assert output['hue_modifier_id'] == modifier, rgb
        assert output['confidence'] == pytest.approx(confidence, abs=1e-6), rgb