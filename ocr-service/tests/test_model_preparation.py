import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('prepare_models', ROOT / 'ocr-runtime/prepare_models.py')
prepare_models = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare_models)
sys.path.insert(0, str(ROOT / 'ocr-service'))
from app.review import capabilities


def test_optional_model_cannot_disable_normal_ocr_or_report_partial_weights_as_ready(tmp_path, monkeypatch):
    def mock_download(url, path, digest):
        path.touch()
        if path.parent.name == 'UVDoc' and path.name == 'inference.yml':
            raise ValueError('checksum mismatch')
    monkeypatch.setattr(prepare_models, 'prepare_file', mock_download)
    monkeypatch.setattr(prepare_models, 'prepare_spotting_projection', lambda source, target: target.touch())
    monkeypatch.setenv('OCR_ENHANCED_MODELS_DIR', str(tmp_path))
    monkeypatch.setenv('OCR_MODEL_PREPARATION_STATUS', str(tmp_path / 'preparation.json'))
    monkeypatch.setenv('OCR_ROUTER_MODE', 'true')
    prepare_models.prepare(tmp_path)
    status = json.loads((tmp_path/'preparation.json').read_text())
    assert status['status'] == 'ready'
    assert set(status['optional_errors']) == {'unwarp'}
    features = capabilities()
    assert features['ocr'] and features['orientation'] and features['spotting']
    assert not features['unwarp']


def test_unexpected_projection_header_preserves_last_output(tmp_path):
    source = tmp_path/'upstream.gguf'; target = tmp_path/'derived.gguf'
    source.write_bytes(b'broken header'); target.write_bytes(b'previous')
    with pytest.raises(ValueError, match='header'):
        prepare_models.prepare_spotting_projection(source, target)
    assert target.read_bytes() == b'previous'
    assert source.read_bytes() == b'broken header'
