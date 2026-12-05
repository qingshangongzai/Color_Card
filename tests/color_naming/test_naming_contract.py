"""schema 2 感知色名运行时契约：三态、无彩约束、候选与证据"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODEL_PATH = ROOT / 'color_data' / 'naming' / 'color_name_model.json'
PACKAGE = '_test_naming_core'
FIELDS = {
    'schema_version', 'status', 'family_id', 'tone_id', 'hue_modifier_id',
    'candidate_family_weights', 'uncertainty_reasons', 'evidence',
    'technical_hue_id',
}
EVIDENCE_FIELDS = {
    'source', 'family_top_weight', 'family_margin', 'tone_margin',
    'modifier_margin', 'effective_samples', 'nearest_distance', 'window_distance',
}
ACHROMATIC = {'black', 'white', 'gray'}
REASONS = {'family_competition', 'modifier_competition', 'low_chroma_boundary'}


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_package() -> None:
    if PACKAGE in sys.modules:
        return
    package = ModuleType(PACKAGE)
    package.__path__ = [str(ROOT / 'core')]  # type: ignore[attr-defined]
    sys.modules[PACKAGE] = package


@pytest.fixture(scope='module')
def naming() -> ModuleType:
    _install_package()
    _load_module(f'{PACKAGE}.color_space', ROOT / 'core' / 'color_space.py')
    return _load_module(f'{PACKAGE}.color_naming', ROOT / 'core' / 'color_naming.py')


def _model(naming: ModuleType) -> ModuleType:
    return naming._load_model()


def test_contract_fields_and_evidence(naming: ModuleType) -> None:
    output = naming.classify_color_name((255, 0, 0))
    assert set(output) == FIELDS
    assert output['schema_version'] == 2
    assert output['status'] in {'named', 'broad', 'uncertain'}
    assert output['family_id'] == 'red'
    assert output['tone_id'] in {'none', 'vivid', 'deep', 'light', 'dark', 'pale', 'muted'}
    assert set(output['evidence']) == EVIDENCE_FIELDS
    assert output['evidence']['source'] == 'oklab_knn'
    assert output['evidence']['family_top_weight'] > 0
    assert output['evidence']['effective_samples'] > 0
    assert output['evidence']['nearest_distance'] <= output['evidence']['window_distance']
    assert output['technical_hue_id'] in {
        'red', 'orange_red', 'yellow', 'yellow_green', 'green', 'cyan_green',
        'cyan', 'cyan_blue', 'blue', 'purple', 'magenta', 'purple_red',
    }
    assert output['uncertainty_reasons'] == []


def test_candidate_weights_are_sorted_and_complete(naming: ModuleType) -> None:
    output = naming.classify_color_name((141, 81, 90))
    weights = list(output['candidate_family_weights'].values())
    assert weights == sorted(weights, reverse=True)
    assert len(weights) >= 3
    assert all(isinstance(family, str) for family in output['candidate_family_weights'])
    assert abs(sum(weights) - 1.0) < 1e-9


def test_achromatic_axis_never_returns_chromatic_candidates(naming: ModuleType) -> None:
    for value in range(256):
        output = naming.classify_color_name((value, value, value))
        candidates = set(output['candidate_family_weights'])
        assert candidates <= ACHROMATIC, (value, candidates)
        assert output['technical_hue_id'] is None
        assert output['family_id'] is None or output['family_id'] in ACHROMATIC
        if output['status'] == 'uncertain':
            assert output['family_id'] is None
            assert output['uncertainty_reasons']


def test_strict_achromatic_samples_are_gray_black_white(naming: ModuleType) -> None:
    assert naming.classify_color_name((100, 100, 100))['family_id'] == 'gray'
    assert naming.classify_color_name((0, 0, 0))['status'] == 'named'
    assert naming.classify_color_name((0, 0, 0))['family_id'] == 'black'


def test_uncertain_does_not_expose_name_fields(naming: ModuleType) -> None:
    output = naming.classify_color_name((141, 81, 90))
    assert output['status'] == 'uncertain'
    assert output['family_id'] is None
    assert output['tone_id'] is None
    assert output['hue_modifier_id'] is None
    assert output['technical_hue_id'] is None
    assert output['uncertainty_reasons']
    assert set(output['uncertainty_reasons']) <= REASONS


def test_broad_fallback_hides_modifier_fields(naming: ModuleType) -> None:
    output = _find_status(naming, 'broad')
    assert output['family_id'] is not None
    assert output['tone_id'] is None
    assert output['hue_modifier_id'] is None
    assert output['uncertainty_reasons'] == ['modifier_competition']


def test_named_tone_may_be_none_but_modifier_is_allowed(naming: ModuleType) -> None:
    output = naming.classify_color_name((255, 0, 0))
    assert output['status'] == 'named'
    if output['tone_id'] == 'none':
        assert output['hue_modifier_id'] is None
    else:
        assert output['tone_id'] in {'vivid', 'deep', 'light', 'dark', 'pale', 'muted'}
    assert output['hue_modifier_id'] != output['family_id']


def test_repeated_calls_are_identical(naming: ModuleType) -> None:
    results = {json.dumps(naming.classify_color_name((245, 229, 218)),
                          sort_keys=True) for _ in range(5)}
    assert len(results) == 1


def test_model_version_and_thresholds_are_present(naming: ModuleType) -> None:
    version = naming.get_naming_model_version()
    assert version.startswith('2.0-')
    payload = json.loads(MODEL_PATH.read_text(encoding='utf-8'))
    assert payload['status_thresholds']['modifier_margin'] > 0
    assert payload['low_chroma']['chroma_max'] >= 0


def _synthetic_model(naming: ModuleType, samples: list[tuple]) -> Any:
    color_space = sys.modules[f'{PACKAGE}.color_space']
    payload_samples = []
    for rgb, family, has_labels in samples:
        lab = color_space.srgb255_to_oklab(rgb)
        payload_samples.append({
            'oklab': [float(value) for value in lab],
            'family_id': family,
            'tone_id': 'none' if has_labels else None,
            'hue_modifier_id': None,
            'has_modifier_labels': has_labels,
        })
    return naming.KnnColorModel({
        'structure': 'M1',
        'k': 8,
        'knn_eps': 0.001,
        'status_thresholds': {'family_margin': 0.05, 'tone_margin': 0.05,
                              'modifier_margin': 0.05},
        'low_chroma': {'chroma_max': 0.03},
        'allowed_tones': {'black': ['none'], 'white': ['none'],
                          'gray': ['none', 'dark', 'light']},
        'allowed_hue_modifiers': {'black': [], 'white': [], 'gray': []},
        'samples': payload_samples,
    }, 'synthetic')


def test_single_name_families_are_named_without_labelled_neighbors(
        naming: ModuleType) -> None:
    model = _synthetic_model(naming, [((0, 0, 0), 'black', False),
                                      ((255, 255, 255), 'white', False)])
    for rgb, family in (((0, 0, 0), 'black'), ((255, 255, 255), 'white')):
        output = model.classify(rgb)
        assert output['status'] == 'named'
        assert output['family_id'] == family
        assert output['tone_id'] == 'none'
        assert output['hue_modifier_id'] is None
        assert output['uncertainty_reasons'] == []


def test_gray_without_labelled_neighbors_stays_broad(naming: ModuleType) -> None:
    model = _synthetic_model(naming, [((128, 128, 128), 'gray', False)])
    output = model.classify((128, 128, 128))
    assert output['status'] == 'broad'
    assert output['family_id'] == 'gray'
    assert output['tone_id'] is None
    assert output['uncertainty_reasons'] == ['modifier_competition']


def _find_status(naming: ModuleType, status: str) -> dict:
    for red in range(0, 256, 13):
        for green in range(0, 256, 17):
            for blue in range(0, 256, 19):
                output = naming.classify_color_name((red, green, blue))
                if output['status'] == status:
                    return output
    raise AssertionError(f'未找到 {status} 状态的样本')