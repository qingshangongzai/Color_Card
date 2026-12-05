"""xkcd 感知色名数据、映射、schema 2 模型与 dev 报告的契约测试"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
NAMING_DIR = ROOT / 'color_data' / 'naming'
DATA_PATH = NAMING_DIR / 'xkcd_rgb.txt'
MAPPING_PATH = NAMING_DIR / 'name_mapping.json'
BASELINE_MAPPING_PATH = NAMING_DIR / 'baseline_mapping.json'
AUDIT_PATH = NAMING_DIR / 'boundary_audit.json'
MODEL_PATH = NAMING_DIR / 'color_name_model.json'
REPORT_PATH = NAMING_DIR / 'model_report.json'
BASELINE_SCRIPT_PATH = ROOT / 'scripts' / 'baseline_color_naming.py'

FAMILIES = {
    'black', 'white', 'gray', 'red', 'orange', 'yellow', 'green',
    'cyan', 'blue', 'purple', 'magenta', 'pink', 'brown',
}
TONES = {'none', 'vivid', 'deep', 'light', 'dark', 'pale', 'muted'}
HUE_MODIFIERS = {'red', 'orange', 'yellow', 'green', 'cyan', 'blue', 'purple'}
EXPECTED_BASELINE = {
    'blue': 'blue',
    'blue_gray': 'gray',
    'brown': 'brown',
    'cyan': 'cyan',
    'cyan_blue': 'blue',
    'cyan_green': 'cyan',
    'deep_red': 'red',
    'gray': 'gray',
    'green': 'green',
    'magenta': 'magenta',
    'maroon': 'red',
    'orange_red': 'orange',
    'pink': 'pink',
    'purple': 'purple',
    'purple_red': 'magenta',
    'red': 'red',
    'warm_gray': 'gray',
    'yellow': 'yellow',
    'yellow_green': 'green',
}


def _load_module(module_name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _file_sha256(path: Path) -> str:
    """按 LF 归一化后计算 SHA256，与构建脚本的跨平台口径一致"""
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def _read_rows() -> list[tuple[str, str]]:
    lines = DATA_PATH.read_text(encoding='utf-8').splitlines()
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        match = re.search(r'#([0-9a-fA-F]{6})\s*$', line)
        assert match is not None
        rows.append((line[:match.start()].strip(), '#' + match.group(1).lower()))
    return rows


@pytest.fixture(scope='module')
def color_space() -> ModuleType:
    return _load_module('_test_color_space', ROOT / 'core' / 'color_space.py')


@pytest.fixture(scope='module')
def baseline_rules() -> ModuleType:
    return _load_module('_test_baseline_rules', BASELINE_SCRIPT_PATH)


def test_xkcd_rows_are_official_shape() -> None:
    lines = DATA_PATH.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 950
    assert lines[0].startswith('# License:')
    rows = _read_rows()
    assert len(rows) == 949
    assert len({name for name, _ in rows}) == 949
    assert all(re.fullmatch(r'#[0-9a-f]{6}', hex_value) for _, hex_value in rows)


def test_mapping_is_explicit_and_covers_every_row() -> None:
    rows = _read_rows()
    data_names = {name for name, _ in rows}
    data_hex = dict(rows)
    mapping = _load_json(MAPPING_PATH)
    names = mapping['names']
    excluded = mapping['excluded']
    assert set(names).isdisjoint(excluded)
    assert data_names == set(names) | set(excluded)
    assert all(reason.strip() for reason in excluded.values())
    for name, entry in names.items():
        assert entry['hex'] == data_hex[name]


def test_mapping_uses_legal_combinations() -> None:
    mapping = _load_json(MAPPING_PATH)
    allowed_tones = mapping['allowed_tones']
    allowed_modifiers = mapping['allowed_hue_modifiers']
    assert set(allowed_tones) == FAMILIES
    assert set(allowed_modifiers) == FAMILIES
    for family in FAMILIES:
        assert 'none' in allowed_tones[family]
        assert set(allowed_tones[family]) <= TONES
        assert set(allowed_modifiers[family]) <= HUE_MODIFIERS
    for name, entry in mapping['names'].items():
        family = entry['family_id']
        tone = entry['tone_id']
        modifier = entry['hue_modifier_id']
        assert family in FAMILIES, name
        assert tone in TONES, name
        assert modifier is None or modifier in HUE_MODIFIERS, name
        assert tone in allowed_tones[family], name
        assert modifier is None or modifier in allowed_modifiers[family], name
        assert modifier != family, name


def test_model_metadata_and_samples(color_space: ModuleType) -> None:
    model = _load_json(MODEL_PATH)
    assert model['version'].startswith('2.0-')
    assert model['schema_version'] == 2
    assert model['rule_set_version'] == 1
    assert model['model_type'] == 'oklab_knn'
    assert model['structure'] in {'M0', 'M1'}
    assert model['k'] in {8, 16, 32}
    assert model['knn_eps'] == 0.001
    assert set(model['status_thresholds']) == {
        'family_margin', 'tone_margin', 'modifier_margin',
    }
    assert set(model['low_chroma']) == {'chroma_max'}
    assert set(model['families']) == FAMILIES
    assert model['split']['train_samples'] == len(model['samples'])
    assert model['split']['xkcd_train_samples'] + model['split']['proxy_train_samples'] == (
        len(model['samples']))
    assert len(model['samples']) == 896

    source = model['source']
    assert source['url'] == 'https://xkcd.com/color/rgb.txt'
    assert source['license'] == 'CC0 1.0'
    assert source['data_rows'] == 949
    assert source['included_rows'] == 938
    assert source['data_sha256'] == _file_sha256(DATA_PATH)
    assert source['mapping_sha256'] == _file_sha256(MAPPING_PATH)
    assert source['audit_sha256'] == _file_sha256(AUDIT_PATH)
    assert source['proxy']['dedup']['removed_samples'] == 19
    audit = _load_json(AUDIT_PATH)
    assert source['vocabulary_fingerprint'] == audit['vocabulary']['fingerprint']
    assert source['acceptance_fingerprint'] == audit['acceptance']['fingerprint']
    expected = hashlib.sha256(json.dumps({
        'schema_version': model['schema_version'],
        'rule_set_version': model['rule_set_version'],
        'structure': model['structure'],
        'k': model['k'],
        'knn_eps': model['knn_eps'],
        'status_thresholds': model['status_thresholds'],
        'low_chroma': model['low_chroma'],
        'data_sha256': source['data_sha256'],
        'mapping_sha256': source['mapping_sha256'],
        'audit_sha256': source['audit_sha256'],
        'vocabulary_fingerprint': source['vocabulary_fingerprint'],
        'acceptance_fingerprint': source['acceptance_fingerprint'],
    }, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:12]
    assert model['version'] == f'2.0-{expected}'

    names = [sample['name'] for sample in model['samples']]
    assert names == sorted(names)
    assert len(set(names)) == len(names)
    rgb_keys = {tuple(sample['rgb']) for sample in model['samples']}
    assert len(rgb_keys) == len(model['samples'])
    xkcd_count = 0
    proxy_count = 0
    for sample in model['samples']:
        assert sample['family_id'] in FAMILIES
        assert sample['source'] in {'xkcd', 'proxy'}
        assert sample['group_id']
        assert all(isinstance(value, int) and 0 <= value <= 255 for value in sample['rgb'])
        assert sample['hex'] == '#{:02x}{:02x}{:02x}'.format(*sample['rgb'])
        expected_lab = color_space.srgb255_to_oklab(tuple(sample['rgb']))
        np.testing.assert_allclose(sample['oklab'], expected_lab, atol=1e-6)
        if sample['source'] == 'xkcd':
            xkcd_count += 1
            assert sample['has_modifier_labels'] is True
            assert sample['tone_id'] in TONES
            assert (sample['hue_modifier_id'] is None
                    or sample['hue_modifier_id'] in HUE_MODIFIERS)
        else:
            proxy_count += 1
            assert sample['has_modifier_labels'] is False
            assert sample['tone_id'] is None
            assert sample['hue_modifier_id'] is None
    assert xkcd_count == model['split']['xkcd_train_samples']
    assert proxy_count == model['split']['proxy_train_samples']


def test_model_samples_have_unique_groups() -> None:
    model = _load_json(MODEL_PATH)
    group_ids = [sample['group_id'] for sample in model['samples']]
    assert len(set(group_ids)) == len(group_ids)


def test_model_uses_only_proxy_train_labels() -> None:
    model = _load_json(MODEL_PATH)
    audit = _load_json(AUDIT_PATH)
    split = audit['split']
    assert split['train_labels']['status_counts']['high_consensus'] == 165
    assert len(split['train_labels']['excluded_from_training']) == 118
    proxy_ids = {sample['name'] for sample in model['samples']
                 if sample['source'] == 'proxy'}
    assert proxy_ids <= set(split['splits']['train']['sample_ids'])
    assert proxy_ids.isdisjoint(split['splits']['dev']['sample_ids'])
    assert proxy_ids.isdisjoint(split['splits']['test']['sample_ids'])
    xkcd_test_rgb = {
        tuple(sample['rgb'])
        for batch in audit['batches'].values()
        for sample in batch['samples']
        if sample['sample_id'] in set(split['splits']['test']['sample_ids'])
    }
    proxy_rgb = {tuple(sample['rgb']) for sample in model['samples']
                 if sample['source'] == 'proxy'}
    assert proxy_rgb.isdisjoint(xkcd_test_rgb)


def test_report_records_dev_selection_and_reserves_tests() -> None:
    report = _load_json(REPORT_PATH)
    model = _load_json(MODEL_PATH)
    assert report['version'] == '2.0'
    assert report['schema_version'] == 2
    assert report['model']['version'] == model['version']
    assert report['model']['structure'] == model['structure']
    assert report['model']['k'] == model['k']
    assert report['model']['status_thresholds'] == model['status_thresholds']
    assert report['model']['low_chroma'] == model['low_chroma']
    assert report['source'] == model['source']

    candidates = report['selection']['candidates']
    assert len(candidates) == 1
    assert {(item['structure'], item['k']) for item in candidates} == {('M1', 8)}
    for item in candidates:
        assert set(item['config']) == {
            'family_margin', 'low_chroma_c_max', 'tone_margin',
        }
        metrics = item['dev']
        assert metrics['samples'] == 117
        assert metrics['labelled'] == 37
        assert sum(metrics['status_counts'].values()) == 117
        assert metrics['determinate_coverage'] + metrics['uncertain_coverage'] == 1.0
        assert metrics['determinate_labelled'] <= metrics['labelled']
        assert item['cv']['folds'] == 5
        assert 0.0 <= item['cv']['family_macro_f1'] <= 1.0
        assert 0.0 <= item['cv']['family_micro_f1'] <= 1.0
        assert 0.0 <= item['cv']['family_top_macro_f1'] <= 1.0
        assert 0.0 <= item['cv']['family_top_micro_f1'] <= 1.0
    assert set(report['selection']['k_comparison']) == {'8'}
    best_k = min(report['selection']['k_comparison'],
                 key=lambda key: (-report['selection']['k_comparison'][key], int(key)))
    assert str(model['k']) == best_k
    selected = report['selection']['selected']
    assert selected['structure'] == model['structure']
    assert selected['k'] == model['k']
    assert selected['config'] == {
        key: model['status_thresholds'][key] if key != 'low_chroma_c_max'
        else model['low_chroma']['chroma_max']
        for key in selected['config']
    }

    dev = report['dev']
    assert dev['samples'] == 117
    assert dev['labelled'] == 37
    assert dev['status_counts'] == selected['metrics']['status_counts']
    assert sum(dev['by_stratum'][name]['samples']
               for name in dev['by_stratum']) == 117
    assert sum(dev['by_stratum'][name]['labelled']
               for name in dev['by_stratum']) == 37
    assert dev['bootstrap']['iterations'] == 1000
    assert dev['bootstrap']['seed'] == 0
    assert dev['bootstrap']['unit'] == 'anchor_group'
    assert dev['bootstrap']['groups'] > 0
    assert report['acceptance']['scope'] == 'dev_proxy'
    assert report['acceptance']['pass'] is True
    assert report['xkcd_test']['evaluated'] is False
    assert report['proxy_test']['evaluated'] is False
    assert 'test' not in report
    sanity = report['ux_sanity']
    assert len(sanity['samples']) == 6
    assert {sample['name'] for sample in sanity['samples']} == {
        'red', 'green', 'blue', 'black', 'white', 'gray',
    }
    for sample in sanity['samples']:
        assert sample['status'] in {'named', 'broad', 'uncertain'}
        if sample['status'] != 'uncertain':
            assert sample['uncertainty_reasons'] == []
    assert not any('阶段' in note for note in report['notes'])


def test_baseline_mapping_and_rules_are_frozen(baseline_rules: ModuleType) -> None:
    baseline = _load_json(BASELINE_MAPPING_PATH)
    assert baseline['version'] == '1.0'
    assert baseline['baseline_commit'] == '666a081'
    assert baseline['mapping'] == EXPECTED_BASELINE
    assert baseline_rules._HUE_NAMES == (
        'red', 'orange_red', 'yellow', 'yellow_green', 'green', 'cyan_green',
        'cyan', 'cyan_blue', 'blue', 'purple', 'magenta', 'purple_red',
    )
    assert baseline_rules.PERCEPT_GRAY_CHROMA == 0.03
    assert baseline_rules.PERCEPT_BROWN_L_MAX == 0.55
    assert baseline_rules.PERCEPT_DEEP_RED_CHROMA_MIN == 0.08
    assert baseline_rules.PERCEPT_PINK_L_MIN == 0.70
    assert baseline_rules.PERCEPT_PINK_CHROMA_MAX == 0.10


def test_naming_files_are_not_palette_sources() -> None:
    color_data = _load_module('_test_color_data', ROOT / 'core' / 'color_data.py')
    registry = color_data.ColorSourceRegistry()
    source_ids = {source.id for source in registry.get_all_sources()}
    assert 'color_name_model' not in source_ids
    assert 'name_mapping' not in source_ids
    assert 'model_report' not in source_ids
    assert 'baseline_mapping' not in source_ids
    root_jsons = {path.name for path in (ROOT / 'color_data').glob('*.json')}
    assert 'color_name_model.json' not in root_jsons
    for filename in ('xkcd_rgb.txt', 'name_mapping.json', 'baseline_mapping.json',
                     'color_name_model.json', 'model_report.json',
                     'boundary_audit.json', 'boundary_audit_report.json'):
        assert (NAMING_DIR / filename).is_file()