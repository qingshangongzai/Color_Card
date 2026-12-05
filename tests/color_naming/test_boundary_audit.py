"""感知色名边界审计脚本的采样、素材、导入与报告契约测试"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
from collections import Counter
from pathlib import Path
from types import ModuleType
from typing import Any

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


def test_stability_anchors_are_reproducible_and_outside_samples(
        audit: ModuleType, tmp_path: Path) -> None:
    quotas = {'five_anchor_neighborhood': 5, 'very_dark': 2, 'near_white': 2,
              'low_chroma': 2, 'red_purple': 2, 'dark_red_brown': 2, 'full_gamut': 2}
    first = audit.build_batch('anchor-probe', 0, FIXED_TIME,
                              output_root=tmp_path / 'first', quotas=quotas)
    second = audit.build_batch('anchor-probe', 0, FIXED_TIME,
                               output_root=tmp_path / 'second', quotas=quotas)
    assert first['stability_anchors'] == second['stability_anchors']
    anchors = first['stability_anchors']
    assert [anchor['stratum'] for anchor in anchors] == list(audit.STRATA[1:])
    assert len({anchor['anchor_id'] for anchor in anchors}) == len(anchors)
    sample_rgbs = {tuple(sample['rgb']) for sample in first['samples']}
    xkcd = audit._xkcd_rgbs()
    for anchor in anchors:
        rgb = tuple(anchor['rgb'])
        assert rgb not in sample_rgbs
        assert rgb not in xkcd
        assert anchor['hex'] == '#{:02x}{:02x}{:02x}'.format(*rgb)
        lab = audit.color_space.srgb255_to_oklab(rgb)
        L, C, h = (float(value) for value in audit.color_space.oklab_to_lch(lab))
        assert anchor['stratum'] in audit._sample_labels(L, C, h, anchor['stratum'])
        assert anchor['attempts'] >= 1
    assert first['batch']['target_count'] == sum(quotas.values())
    assert first['batch']['quotas'] == quotas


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
                              created_at=FIXED_TIME, audit_path=audit_path,
                              quotas_json=None, prompt_version=audit.PROMPT_VERSION,
                              carry_answers_from=None)
    with pytest.raises(ValueError, match='不能更换种子'):
        audit._cmd_generate(args)
    assert written == []
    assert json.loads(audit_path.read_text(encoding='utf-8')) == batch


def test_report_conservation(audit: ModuleType, batch: dict) -> None:
    model = audit._BaselineModel(MODEL_PATH)
    batch_report = copy.deepcopy(batch)
    batch_report['batch']['quotas']['low_chroma'] += 1
    assert batch_report['batch']['quotas']['low_chroma'] != audit.STRATUM_QUOTAS['low_chroma']
    report = audit.build_report(batch_report, model, FIXED_TIME)
    assert len(report['proxy_samples']) == SAMPLE_COUNT
    assert sum(item['generated'] for item in report['strata_support'].values()) == SAMPLE_COUNT
    assert set(report['strata_support']) == set(audit.STRATA)
    for stratum in audit.STRATA:
        assert report['strata_support'][stratum]['quota'] == \
            batch_report['batch']['quotas'][stratum]
    assert report['rejected']['total'] == len(batch['rejected'])
    assert sum(report['rejected']['by_reason'].values()) == len(batch['rejected'])
    assert report['achromatic_axis']['count'] == 256
    assert report['achromatic_axis']['non_achromatic_family_count'] == 0
    assert [item['v'] for item in report['achromatic_axis']['samples']] == list(range(256))
    assert len(report['flip_audit']['anchors']) == (
        len(audit.REGISTERED_SAMPLES) + len(batch_report['stability_anchors']))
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


def test_flip_audit_reads_batch_anchors(audit: ModuleType) -> None:
    model = audit._BaselineModel(MODEL_PATH)
    batch_anchors = [
        {'anchor_id': 'stability:very_dark', 'stratum': 'very_dark',
         'rgb': [3, 2, 4], 'hex': '#030204', 'oklch': {}, 'attempts': 13},
        {'anchor_id': 'stability:full_gamut', 'stratum': 'full_gamut',
         'rgb': [200, 10, 120], 'hex': '#c80a78', 'oklch': {}, 'attempts': 1},
    ]
    result = audit._flip_audit(model, batch_anchors)
    anchors = result['anchors']
    assert len(anchors) == len(audit.REGISTERED_SAMPLES) + len(batch_anchors)
    assert [anchor['source'] for anchor in anchors] == (
        ['registered'] * len(audit.REGISTERED_SAMPLES) + ['batch'] * len(batch_anchors))
    assert [anchor['anchor_id'] for anchor in anchors[-2:]] == [
        'stability:very_dark', 'stability:full_gamut']
    for source in ('registered', 'batch'):
        subset = [anchor for anchor in anchors if anchor['source'] == source]
        summary = result['summary_by_source'][source]
        assert summary['comparison_count'] == sum(
            anchor['comparison_count'] for anchor in subset)
        assert summary['family_flips'] == sum(anchor['family_flips'] for anchor in subset)
        assert summary['full_name_flips'] == sum(
            anchor['full_name_flips'] for anchor in subset)
    assert result['summary']['comparison_count'] == sum(
        anchor['comparison_count'] for anchor in anchors)


def test_registered_samples_match_current_model(audit: ModuleType) -> None:
    model = audit._BaselineModel(MODEL_PATH)
    expected = {
        (100, 100, 100): ('gray', None, 'dark', None, 1.0),
        (0, 0, 1): ('black', None, 'none', None, 1.0),
        (241, 243, 247): ('white', None, 'none', None, 0.769126),
        (141, 81, 90): (None, None, None, None, 0.359105),
        (245, 229, 218): ('white', None, 'none', None, 0.523121),
    }
    for rgb, values in expected.items():
        family, secondary, tone, modifier, confidence = values
        output = model.classify(rgb)
        assert output['family_id'] == family, rgb
        assert output['secondary_family_id'] == secondary, rgb
        assert output['tone_id'] == tone, rgb
        assert output['hue_modifier_id'] == modifier, rgb
        assert output['confidence'] == pytest.approx(confidence, abs=1e-6), rgb


PROBE_VOCABULARY = {
    'version': '1.0',
    'entries': {'红': 'red', '绿': 'green', '蓝': 'blue'},
    'excluded': {'其他': '明确表示无法归入基本色系'},
    'disputed': {'玫红': 'red 与 magenta 边界'},
}


def _probe_vocabulary(audit: ModuleType) -> dict:
    return audit.build_vocabulary(PROBE_VOCABULARY, ['red', 'green', 'blue', 'yellow'],
                                  FIXED_TIME)


def _make_samples(spec: list[tuple[str, str]]) -> list[dict]:
    samples = []
    for index, (stratum, group_id) in enumerate(spec):
        rgb = (index * 3 % 256, index * 5 % 256, index * 7 % 256)
        samples.append({
            'sample_id': f's{index:08d}',
            'rgb': list(rgb),
            'hex': '#{:02x}{:02x}{:02x}'.format(*rgb),
            'oklch': {'L': round(0.4 + 0.02 * index, 6),
                      'C': round(0.05 + 0.01 * index, 6),
                      'h': round((20.0 * index) % 360.0, 6)},
            'stratum': stratum,
            'strata': [stratum],
            'anchor_group_id': None,
            'group_id': group_id,
            'batch_id': 'probe-batch',
            'seed': 0,
        })
    return samples


def _make_batch(samples: list[dict]) -> dict:
    return {
        'version': '2.0',
        'batch': {'batch_id': 'probe-batch', 'seed': 0, 'created_at': FIXED_TIME,
                  'protocol_version': '1.0', 'prompt_version': '1.0',
                  'rounds_per_track': 3, 'target_count': len(samples),
                  'quotas': {}, 'windows': {}, 'anchor_offsets': [], 'anchors': []},
        'model': {},
        'samples': samples,
        'rejected': [],
        'sheets': {'visual': {}},
        'tasks': {'visual': {}, 'numeric': {}},
        'prompts': {},
        'registered_baseline': [],
        'answers': [],
        'runs': [],
        'history': [],
    }


def _make_audit(batch: dict, pilot_ids: list[str]) -> dict:
    return {
        'version': '2.0',
        'active_batch_id': 'probe-batch',
        'pilot_batch_id': 'probe-batch',
        'batches': {'probe-batch': batch},
        'vocabulary': None,
        'consensus': None,
        'split': None,
        'acceptance': None,
        'dataset': {'pilot_sample_ids': pilot_ids},
        'history': [],
    }


def _add_six(batch: dict, sample_id: str, names: list[str]) -> None:
    """按 visual 三轮 + numeric 三轮写入回答；空字符串表示不确定"""
    for index, name in enumerate(names):
        batch['answers'].append({
            'run_id': 'probe-run',
            'track': 'visual' if index < 3 else 'numeric',
            'round': index % 3 + 1,
            'line_no': index + 1,
            'status': 'ok',
            'sample_id': sample_id,
            'raw_name': name,
            'tone_hint': None,
            'uncertain': name == '',
        })


def _replace_six(batch: dict, sample_id: str, names: list[str]) -> None:
    batch['answers'] = [answer for answer in batch['answers']
                        if answer['sample_id'] != sample_id]
    _add_six(batch, sample_id, names)


def test_vocabulary_validates_families_and_overlap(audit: ModuleType) -> None:
    with pytest.raises(ValueError, match='模型没有的色系'):
        audit.build_vocabulary({'entries': {'红': 'crimson'}}, ['red'], FIXED_TIME)
    with pytest.raises(ValueError, match='重复分类'):
        audit.build_vocabulary({'entries': {'红': 'red'}, 'disputed': {'红': '边界'}},
                               ['red'], FIXED_TIME)
    with pytest.raises(ValueError, match='未收录的词'):
        audit.build_vocabulary({'entries': {'红': 'red'}, 'rationale': {'蓝': '无此词'}},
                               ['red'], FIXED_TIME)
    with pytest.raises(ValueError, match='非基本色名'):
        audit.build_vocabulary({'entries': {'米白': 'white'}}, ['white'], FIXED_TIME)
    vocabulary = _probe_vocabulary(audit)
    assert vocabulary['fingerprint'] == _probe_vocabulary(audit)['fingerprint']
    assert vocabulary['rules']
    changed = audit.build_vocabulary(
        {'entries': {'红': 'red', '绿': 'green'}, 'excluded': {}, 'disputed': {}},
        ['red', 'green'], FIXED_TIME)
    assert changed['fingerprint'] != vocabulary['fingerprint']


def test_vocabulary_evidence_records_cloud_and_model_votes(audit: ModuleType) -> None:
    samples = _make_samples([('very_dark', 'sample:one'), ('near_white', 'sample:two')])
    batch = _make_batch(samples)
    _add_six(batch, samples[0]['sample_id'], ['红'] * 6)
    _add_six(batch, samples[1]['sample_id'], ['红'] * 3 + ['绿'] * 3)
    audit_payload = _make_audit(batch, [])
    table = dict(PROBE_VOCABULARY, rationale={'红': '中心语为红，色云一致'})
    vocabulary = audit.freeze_vocabulary(audit_payload, table, FIXED_TIME)
    entry = vocabulary['evidence']['红']
    assert entry['samples'] == 2
    assert len(entry['sample_ids']) == 2
    assert entry['oklch']['L'] == pytest.approx([0.4, 0.4, 0.42])
    assert entry['oklch']['C'] == pytest.approx([0.05, 0.05, 0.06])
    assert entry['hue']['mean'] == pytest.approx(10.0, abs=1e-6)
    assert entry['hue']['max_deviation'] == pytest.approx(10.0, abs=1e-6)
    assert set(entry['model_families']) <= set(audit._model_families())
    assert vocabulary['rationale']['红'] == '中心语为红，色云一致'
    assert audit_payload['vocabulary']['evidence']['红']['samples'] == 2


def test_propose_family_rejects_habitual_names(audit: ModuleType) -> None:
    assert audit.propose_family('浅蓝') == ('family', 'blue', '蓝')
    assert audit.propose_family('深灰绿') == ('family', 'green', '绿')
    assert audit.propose_family('灰蓝') == ('family', 'blue', '蓝')
    assert audit.propose_family('粉红') == ('family', 'pink', '粉红')
    assert audit.propose_family('酒红')[0] == 'excluded'
    assert audit.propose_family('米白')[0] == 'excluded'
    assert audit.propose_family('咖啡色')[0] == 'excluded'
    assert audit.propose_family('玫红')[0] == 'disputed'
    assert audit.propose_family('橄榄绿') == ('disputed', None, '橄榄绿')
    assert audit.propose_family('其他') == ('excluded', None, '其他')
    assert audit.propose_family('无可奉告') == ('unmapped', None, None)


def test_basic_color_form_only_accepts_family_words(audit: ModuleType) -> None:
    for word in ('红', '品红', '粉红', '褐', '浅蓝', '深灰绿', '灰棕', '暗粉'):
        assert audit.is_basic_color_form(word) is True, word
    for word in ('米白', '米色', '酒红', '藏青', '墨绿', '土黄', '青蓝',
                 '橄榄绿', '卡其', '咖啡色', '黄绿', '玫瑰红'):
        assert audit.is_basic_color_form(word) is False, word


def test_consensus_status_rules(audit: ModuleType) -> None:
    samples = _make_samples([('very_dark', f'sample:s{index:08d}') for index in range(7)])
    batch = _make_batch(samples)
    _add_six(batch, samples[0]['sample_id'], ['红'] * 6)
    _add_six(batch, samples[1]['sample_id'], ['红', '红', '绿', '绿', '绿', '红'])
    _add_six(batch, samples[3]['sample_id'], [''] * 6)
    _add_six(batch, samples[4]['sample_id'], ['红'] * 5 + ['其他'])
    _add_six(batch, samples[5]['sample_id'], ['玫红'] * 6)
    _add_six(batch, samples[6]['sample_id'], ['紫罗兰'] * 6)
    consensus = audit.evaluate_consensus(batch, _probe_vocabulary(audit), FIXED_TIME)
    records = {record['sample_id']: record for record in consensus['records']}
    first, second, third = (samples[0]['sample_id'], samples[1]['sample_id'],
                            samples[2]['sample_id'])
    assert records[first]['status'] == 'high_consensus'
    assert records[first]['family_id'] == 'red'
    assert records[first]['cross_track_agreement'] is True
    assert records[second]['status'] == 'disputed'
    assert 'family_competition' in records[second]['reasons']
    assert records[second]['cross_track_agreement'] is False
    assert records[third]['status'] == 'insufficient'
    assert records[third]['reasons'] == ['missing_answers']
    assert records[samples[3]['sample_id']]['reasons'] == ['uncertain_answer']
    assert 'excluded_label' in records[samples[4]['sample_id']]['reasons']
    assert records[samples[5]['sample_id']]['reasons'] == ['disputed_vocabulary']
    assert records[samples[6]['sample_id']]['status'] == 'insufficient'
    assert records[samples[6]['sample_id']]['reasons'] == ['unmapped_label']
    totals = consensus['totals']
    assert totals['samples'] == 7
    assert totals['status_counts'] == {'high_consensus': 1, 'disputed': 4,
                                       'insufficient': 2}
    assert totals['cross_track_agreement']['comparable'] == 3
    assert totals['cross_track_agreement']['agreed'] == 2
    assert totals['round_stability']['visual']['rate'] == pytest.approx(2 / 7)


def test_freeze_vocabulary_rejects_uncovered_names(audit: ModuleType) -> None:
    samples = _make_samples([('very_dark', 'sample:one')])
    batch = _make_batch(samples)
    _add_six(batch, samples[0]['sample_id'], ['黄'] * 6)
    audit_payload = _make_audit(batch, [])
    with pytest.raises(ValueError, match='未覆盖'):
        audit.freeze_vocabulary(audit_payload, PROBE_VOCABULARY, FIXED_TIME)
    table: dict[str, Any] = copy.deepcopy(PROBE_VOCABULARY)
    table['entries']['黄'] = 'yellow'
    vocabulary = audit.freeze_vocabulary(audit_payload, table, FIXED_TIME)
    assert vocabulary['entries']['黄'] == 'yellow'
    assert vocabulary['evidence']['黄']['samples'] == 1
    assert audit_payload['vocabulary']['fingerprint'] == vocabulary['fingerprint']


def _split_audit(audit: ModuleType) -> tuple[dict, list[str]]:
    """构造含试点锚点组与扩量单样本组的试算数据"""
    spec: list[tuple[str, str]] = []
    anchor_ids = [f's{index:08d}' for index in range(4)]
    spec += [('five_anchor_neighborhood', 'anchor:probe') for _ in range(4)]
    spec += [('very_dark', f'sample:{sample_id}') for sample_id in anchor_ids]
    spec += [('very_dark', f'sample:x{index}') for index in range(8)]
    spec += [('near_white', f'sample:n{index}') for index in range(8)]
    samples = _make_samples(spec)
    batch = _make_batch(samples)
    batch['batch']['quotas'] = dict(audit.STRATUM_QUOTAS)
    for sample in samples:
        name = '红' if int(sample['sample_id'][1:]) % 2 == 0 else '绿'
        _add_six(batch, sample['sample_id'], [name] * 6)
    pilot_ids = [sample['sample_id'] for sample in samples[:8]]
    audit_payload = _make_audit(batch, pilot_ids)
    audit_payload['vocabulary'] = _probe_vocabulary(audit)
    return audit_payload, pilot_ids


def test_split_keeps_groups_isolated_and_pilot_out_of_test(audit: ModuleType) -> None:
    audit_payload, pilot_ids = _split_audit(audit)
    batch = audit_payload['batches']['probe-batch']
    consensus = audit.evaluate_consensus(batch, _probe_vocabulary(audit), FIXED_TIME)
    audit_payload['consensus'] = consensus
    split = audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=False)
    checks = split['checks']
    assert checks['isolated'] is True
    assert checks['cross_split_groups'] == []
    assert checks['cross_split_rgb'] == []
    assert checks['pilot_samples_in_test'] == []
    assert not set(pilot_ids) & set(split['splits']['test']['sample_ids'])
    covered = sum(entry['samples'] for entry in split['splits'].values())
    assert covered == len(batch['samples'])
    labels = split['train_labels']['labels']
    assert all(record['status'] == 'high_consensus'
               for record in consensus['records']
               if record['sample_id'] in {label['sample_id'] for label in labels})
    assert split['test']['frozen'] is False


def test_split_freeze_is_reproducible_and_guarded(audit: ModuleType) -> None:
    audit_payload, _ = _split_audit(audit)
    batch = audit_payload['batches']['probe-batch']
    audit_payload['consensus'] = audit.evaluate_consensus(
        batch, _probe_vocabulary(audit), FIXED_TIME)
    frozen = audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=True)
    assert frozen['test']['frozen'] is True
    assert frozen['test']['count'] == len(frozen['test']['rows'])
    again = audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=False)
    assert again['test']['sha256'] == frozen['test']['sha256']
    assert again['test']['frozen_at'] == frozen['test']['frozen_at']
    with pytest.raises(ValueError, match='已冻结'):
        audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=True)
    target = frozen['splits']['test']['sample_ids'][0]
    for answer in batch['answers']:
        if answer['sample_id'] == target:
            answer['raw_name'] = '蓝'
    audit_payload['consensus'] = audit.evaluate_consensus(
        batch, _probe_vocabulary(audit), FIXED_TIME)
    with pytest.raises(ValueError, match='划分结果变化'):
        audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=False)


def test_pilot_groups_never_land_in_test(audit: ModuleType) -> None:
    """五个同样大小的试点小组：放松试点约束时第 5 组会进 test；空测试集也不能冻结"""
    samples = _make_samples([('very_dark', f'sample:p{index}') for index in range(5)])
    batch = _make_batch(samples)
    for sample in samples:
        _add_six(batch, sample['sample_id'], ['红'] * 6)
    audit_payload = _make_audit(batch, [sample['sample_id'] for sample in samples])
    audit_payload['vocabulary'] = _probe_vocabulary(audit)
    audit_payload['consensus'] = audit.evaluate_consensus(
        batch, audit_payload['vocabulary'], FIXED_TIME)
    split = audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=False)
    assert split['splits']['test']['sample_ids'] == []
    assert split['checks']['pilot_samples_in_test'] == []
    with pytest.raises(ValueError, match='测试集为空'):
        audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=True)


def test_split_rejects_stale_consensus(audit: ModuleType) -> None:
    audit_payload, _ = _split_audit(audit)
    batch = audit_payload['batches']['probe-batch']
    consensus = audit.evaluate_consensus(
        batch, audit_payload['vocabulary'], FIXED_TIME)
    audit_payload['consensus'] = dict(consensus, vocabulary_fingerprint='stale')
    with pytest.raises(ValueError, match='词表'):
        audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=False)
    audit_payload['consensus'] = dict(consensus, batch_id='other-batch')
    with pytest.raises(ValueError, match='不属于当前批次'):
        audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=False)


def _carry_audit(audit: ModuleType, *,
                 disputed_test_row: bool = False) -> tuple[dict, dict, str | None]:
    """旧批次完成 60/20/20 并冻结；活动批次是追加 6 条新样本的超集"""
    spec = ([('very_dark', f'sample:o{index}') for index in range(12)]
            + [('very_dark', f'sample:n{index}') for index in range(6)])
    all_samples = _make_samples(spec)
    old_samples = all_samples[:12]
    old_batch = _make_batch(old_samples)
    for sample in old_samples:
        _add_six(old_batch, sample['sample_id'], ['红'] * 6)
    active_batch = _make_batch(copy.deepcopy(all_samples))
    active_batch['batch']['batch_id'] = 'active-batch'
    for sample in active_batch['samples']:
        sample['batch_id'] = 'active-batch'
    for sample in all_samples:
        _add_six(active_batch, sample['sample_id'], ['红'] * 6)
    vocabulary = _probe_vocabulary(audit)
    container = _make_audit(old_batch, [old_samples[0]['sample_id']])
    container['vocabulary'] = vocabulary
    container['consensus'] = audit.evaluate_consensus(
        old_batch, vocabulary, FIXED_TIME)
    preview = audit.apply_split(container, 0, FIXED_TIME, freeze=False)
    disputed_id: str | None = None
    if disputed_test_row:
        disputed_id = preview['splits']['test']['sample_ids'][0]
        names = ['红', '红', '绿', '绿', '红', '绿']
        _replace_six(old_batch, disputed_id, names)
        _replace_six(active_batch, disputed_id, names)
        container['consensus'] = audit.evaluate_consensus(
            old_batch, vocabulary, FIXED_TIME)
    old_split = audit.apply_split(container, 0, FIXED_TIME, freeze=True)
    container['batches']['active-batch'] = active_batch
    container['active_batch_id'] = 'active-batch'
    container['consensus'] = audit.evaluate_consensus(
        active_batch, vocabulary, FIXED_TIME)
    return container, old_split, disputed_id


def test_split_carry_from_downgrades_old_test_and_freezes_new_rows(
        audit: ModuleType) -> None:
    container, old_split, _ = _carry_audit(audit)
    old_batch = container['batches']['probe-batch']
    rebuilt = audit.rebuild_split_from_previous(
        container, 'probe-batch', 0, FIXED_TIME, freeze=True)
    assert rebuilt['mode'] == 'rebuild'
    assert rebuilt['ratios'] == {}
    assert rebuilt['rebuilt_from'] == {
        'batch_id': 'probe-batch',
        'test_sha256': old_split['test']['sha256'],
        'test_count': old_split['test']['count'],
        'test_frozen_at': FIXED_TIME,
    }
    old_test = set(old_split['splits']['test']['sample_ids'])
    assert set(rebuilt['downgraded']['sample_ids']) == old_test
    assert set(rebuilt['downgraded']['high_consensus']) == old_test
    assert rebuilt['downgraded']['promoted_to_train'] is None
    active_ids = {sample['sample_id']
                  for sample in container['batches']['active-batch']['samples']}
    old_ids = {sample['sample_id'] for sample in old_batch['samples']}
    new_ids = active_ids - old_ids
    assert set(rebuilt['splits']['test']['sample_ids']) == new_ids
    assert set(rebuilt['splits']['dev']['sample_ids']) == (
        set(old_split['splits']['dev']['sample_ids']) | old_test)
    assert set(rebuilt['splits']['train']['sample_ids']) == set(
        old_split['splits']['train']['sample_ids'])
    assert rebuilt['test']['frozen'] is True
    assert rebuilt['test']['frozen_at'] == FIXED_TIME
    assert rebuilt['test']['count'] == len(new_ids)
    assert all(row.split(',')[0] in new_ids for row in rebuilt['test']['rows'])
    assert rebuilt['checks']['isolated'] is True
    assert container['split'] is rebuilt
    assert container['history'][-1]['action'] == 'split_rebuild'
    with pytest.raises(ValueError, match='已按重建模式'):
        audit.rebuild_split_from_previous(
            container, 'probe-batch', 0, FIXED_TIME, freeze=False)


def test_split_promote_moves_only_high_consensus_rows(audit: ModuleType) -> None:
    unfrozen, _, _ = _carry_audit(audit)
    audit.rebuild_split_from_previous(
        unfrozen, 'probe-batch', 0, FIXED_TIME, freeze=False)
    with pytest.raises(ValueError, match='尚未冻结'):
        audit.promote_downgraded(unfrozen, FIXED_TIME)
    container, _, disputed_id = _carry_audit(audit, disputed_test_row=True)
    assert disputed_id is not None
    audit.rebuild_split_from_previous(
        container, 'probe-batch', 0, FIXED_TIME, freeze=True)
    high = set(container['split']['downgraded']['high_consensus'])
    assert disputed_id in container['split']['downgraded']['sample_ids']
    assert disputed_id not in high
    train_before = set(container['split']['splits']['train']['sample_ids'])
    dev_before = set(container['split']['splits']['dev']['sample_ids'])
    test_sha = container['split']['test']['sha256']
    promoted = audit.promote_downgraded(container, FIXED_TIME)
    assert set(promoted['splits']['train']['sample_ids']) == train_before | high
    assert set(promoted['splits']['dev']['sample_ids']) == dev_before - high
    assert disputed_id in promoted['splits']['dev']['sample_ids']
    assert promoted['test']['sha256'] == test_sha
    assert promoted['downgraded']['promoted_to_train'] == sorted(high)
    assert container['history'][-1]['action'] == 'split_promote'
    with pytest.raises(ValueError, match='晋升过'):
        audit.promote_downgraded(container, FIXED_TIME)


def test_import_replace_is_idempotent(audit: ModuleType, tmp_path: Path) -> None:
    samples = _make_samples([('very_dark', 'sample:one'), ('very_dark', 'sample:two')])
    batch = _make_batch(samples)
    source = tmp_path / 'answers.jsonl'
    lines = [
        json.dumps({'sample_id': samples[0]['sample_id'], 'raw_name': '红',
                    'tone_hint': None, 'uncertain': False}),
        json.dumps({'sample_id': samples[1]['sample_id'], 'raw_name': '蓝',
                    'tone_hint': None, 'uncertain': False}),
        '{bad json',
    ]
    source.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    for replace in (False, True):
        audit.import_responses(batch, track='visual', round_index=1,
                               source_path=source, model_id='probe',
                               prompt_version='1.0', run_params={},
                               imported_at=FIXED_TIME, replace=replace)
    assert len(batch['runs']) == 1
    stats = audit._answer_stats(batch, samples)
    assert stats['invalid_lines'] == 1
    assert stats['answered'] == 2


def test_import_review_archives_answers_without_touching_consensus(
        audit: ModuleType, tmp_path: Path) -> None:
    audit_payload, _ = _split_audit(audit)
    batch = audit_payload['batches']['probe-batch']
    vocabulary = audit_payload['vocabulary']
    before = audit.evaluate_consensus(batch, vocabulary, FIXED_TIME)
    answers_before = copy.deepcopy(batch['answers'])
    review_ids = [sample['sample_id'] for sample in batch['samples'][:2]]
    set_path = tmp_path / 'review_set.json'
    set_path.write_text(json.dumps({
        'purpose': 'probe review',
        'model_version': 'probe-model',
        'samples': [{'sample_id': sample_id} for sample_id in review_ids],
    }), encoding='utf-8')
    answers_dir = tmp_path / 'answers'
    answers_dir.mkdir()
    for track in ('visual', 'numeric'):
        for round_index in (1, 2, 3):
            rows = [{'sample_id': sample_id, 'raw_name': '红', 'tone_hint': None,
                     'uncertain': False} for sample_id in review_ids]
            rows.append({'sample_id': 's99999999', 'raw_name': '蓝',
                         'tone_hint': None, 'uncertain': False})
            _answer_file(answers_dir / f'answers_{track}_round{round_index}.jsonl', rows)
    summary_path = tmp_path / 'review_summary.json'
    outcome = {'outcome': {'review_majority_supports_model': 1}, 'samples': []}
    summary_path.write_text(json.dumps(outcome), encoding='utf-8')
    entry = audit.import_review(
        audit_payload, review_id='review-probe', set_path=set_path,
        answers_dir=answers_dir, summary_path=summary_path,
        model_id='probe-model', run_params={'annotator': 'probe'},
        imported_at=FIXED_TIME)
    assert batch['answers'] == answers_before
    assert audit.evaluate_consensus(batch, vocabulary, FIXED_TIME) == before
    assert entry['review_id'] == 'review-probe'
    assert entry['purpose'] == 'probe review'
    assert entry['model_version'] == 'probe-model'
    assert entry['sample_ids'] == sorted(review_ids)
    assert entry['usage'] == '仅作评估存档；不参与共识；不提供训练标签'
    assert entry['outcome'] == outcome
    assert len(entry['runs']) == 6
    assert len(entry['answers']) == 6 * 3
    assert all(record['review_id'] == 'review-probe' for record in entry['answers'])
    for run in entry['runs']:
        assert run['valid'] == 2
        assert run['invalid'] == 1
        assert run['model_id'] == 'probe-model'
        assert run['run_params'] == {'annotator': 'probe'}
        assert run['source_sha256'] == audit._file_sha256(
            answers_dir / f'answers_{run["track"]}_round{run["round"]}.jsonl')
    assert audit_payload['reviews'] == [entry]
    assert audit_payload['history'][-1]['action'] == 'import_review'
    with pytest.raises(ValueError, match='已导入'):
        audit.import_review(
            audit_payload, review_id='review-probe', set_path=set_path,
            answers_dir=answers_dir, summary_path=summary_path,
            model_id='probe-model', run_params={}, imported_at=FIXED_TIME)
    unknown_set = tmp_path / 'unknown_set.json'
    unknown_set.write_text(json.dumps({'samples': [{'sample_id': 's99999999'}]}),
                           encoding='utf-8')
    with pytest.raises(ValueError, match='不在任何批次'):
        audit.import_review(
            audit_payload, review_id='review-unknown', set_path=unknown_set,
            answers_dir=answers_dir, summary_path=summary_path,
            model_id='probe-model', run_params={}, imported_at=FIXED_TIME)
    legacy_path = tmp_path / 'audit_without_reviews.json'
    legacy = {key: value for key, value in audit_payload.items() if key != 'reviews'}
    legacy_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding='utf-8')
    assert audit._load_audit(legacy_path)['reviews'] == []
    legacy_batch_path = tmp_path / 'legacy_batch.json'
    legacy_batch_path.write_text(
        json.dumps(audit_payload['batches']['probe-batch'], ensure_ascii=False),
        encoding='utf-8')
    migrated = audit._load_audit(legacy_batch_path)
    assert migrated['reviews'] == []
    assert 'reviews' not in migrated['batches']['probe-batch']


def test_carry_over_rejects_self_source(audit: ModuleType) -> None:
    audit_payload, _ = _split_audit(audit)
    batch = audit_payload['batches']['probe-batch']
    with pytest.raises(ValueError, match='本批次自己'):
        audit.carry_over_answers(audit_payload, batch, 'probe-batch', FIXED_TIME)


def test_quotas_must_be_positive_integers(audit: ModuleType) -> None:
    with pytest.raises(ValueError, match='正整数'):
        audit._parse_quotas('{"very_dark": 3.9}')
    with pytest.raises(ValueError, match='正整数'):
        audit._parse_quotas('{"very_dark": true}')
    assert audit._parse_quotas('{"very_dark": 30}')['very_dark'] == 30


def test_expansion_is_superset_and_keeps_answers(audit: ModuleType,
                                                 tmp_path: Path) -> None:
    base = audit.build_batch('pilot-seed0', 0, FIXED_TIME, output_root=tmp_path / 'pilot')
    _add_six(base, base['samples'][0]['sample_id'], ['红'] * 6)
    quotas = dict(audit.STRATUM_QUOTAS)
    quotas['very_dark'] += 5
    expanded = audit.build_batch('expand1-seed0', 0, FIXED_TIME,
                                 output_root=tmp_path / 'expand', quotas=quotas)
    base_ids = {sample['sample_id'] for sample in base['samples']}
    expanded_ids = {sample['sample_id'] for sample in expanded['samples']}
    assert base_ids <= expanded_ids
    assert len(expanded_ids) == sum(quotas.values())
    assert expanded['batch']['prompt_version'] == audit.PROMPT_VERSION
    assert (tmp_path / 'pilot' / 'pilot-seed0' / 'prompt_visual.txt').is_file()
    assert (tmp_path / 'expand' / 'expand1-seed0' / 'prompt_visual.txt').is_file()

    container = audit._empty_audit()
    container['active_batch_id'] = 'expand1-seed0'
    container['pilot_batch_id'] = 'pilot-seed0'
    container['batches'] = {'pilot-seed0': base, 'expand1-seed0': expanded}
    carried = audit.carry_over_answers(container, expanded, 'pilot-seed0', FIXED_TIME)
    assert carried == 6
    assert len(expanded['answers']) == 6
    assert expanded['runs'] == []
    dataset = audit._refresh_dataset(container)
    assert dataset['pilot_sample_count'] == 160
    assert dataset['sample_count'] == sum(quotas.values())
    assert dataset['expansion_sample_count'] == sum(quotas.values()) - 160


def test_closed_prompt_lists_frozen_families(audit: ModuleType) -> None:
    prompts = audit._prompt_texts(audit.PROMPT_VERSION_CLOSED)
    joined = '、'.join(audit.CLOSED_FAMILY_WORDS.values())
    assert joined in prompts['visual']
    assert joined in prompts['numeric']
    assert '其他' in prompts['visual']
    with pytest.raises(ValueError, match='未知提示词版本'):
        audit._prompt_texts('9.9')


def test_freeze_acceptance_records_fingerprint(audit: ModuleType) -> None:
    audit_payload = audit._empty_audit()
    table = {
        'confirmed_by': 'developer',
        'min_support': {'train_high_consensus_per_stratum': 12},
        'threshold_grid': {'k': [8, 16, 32], 'family_margin': [0.05, 0.10]},
        'acceptance': {'proxy_test_determined_coverage_min': 0.65},
    }
    record = audit.freeze_acceptance(audit_payload, table, FIXED_TIME)
    assert audit_payload['acceptance']['fingerprint'] == record['fingerprint']
    assert record['confirmed_at'] == FIXED_TIME
    with pytest.raises(ValueError, match='已冻结'):
        audit.freeze_acceptance(audit_payload, table, FIXED_TIME)
    with pytest.raises(ValueError, match='验收文件缺少字段'):
        audit.freeze_acceptance(audit_payload, {'min_support': {}}, FIXED_TIME, replace=True)
    with pytest.raises(ValueError, match='必须是非空对象'):
        audit.freeze_acceptance(audit_payload, {**table, 'acceptance': {}}, FIXED_TIME,
                                replace=True)
    replaced = audit.freeze_acceptance(
        audit_payload, {**table, 'acceptance': {'proxy_test_determined_coverage_min': 0.7}},
        FIXED_TIME, replace=True)
    assert replaced['replaced_fingerprint'] == record['fingerprint']
    assert replaced['fingerprint'] != record['fingerprint']


def test_full_report_carries_protocol_vocabulary_and_split(audit: ModuleType) -> None:
    audit_payload, _ = _split_audit(audit)
    batch = audit_payload['batches']['probe-batch']
    audit_payload['vocabulary'] = _probe_vocabulary(audit)
    audit_payload['consensus'] = audit.evaluate_consensus(
        batch, audit_payload['vocabulary'], FIXED_TIME)
    audit.apply_split(audit_payload, 0, FIXED_TIME, freeze=True)
    audit._refresh_dataset(audit_payload)
    model = audit._BaselineModel(MODEL_PATH)
    report = audit.build_full_report(audit_payload, model, FIXED_TIME)
    assert report['schema_version'] == audit.AUDIT_VERSION
    assert report['protocol']['tracks'] == ['visual', 'numeric']
    assert report['vocabulary']['fingerprint'] == audit_payload['vocabulary']['fingerprint']
    assert 'records' not in report['consensus']
    assert report['consensus']['totals']['samples'] == len(batch['samples'])
    assert report['split']['test']['frozen'] is True
    assert report['dataset']['sample_count'] == len(batch['samples'])
    assert any('high_consensus' in note for note in report['notes'])