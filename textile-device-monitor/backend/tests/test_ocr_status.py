from unittest.mock import Mock

import pytest
import requests

from app.api import ocr
from app.services.ocr_jobs import _extract_upstream_error


def test_disabled_ocr_never_contacts_adapter(monkeypatch):
    monkeypatch.setattr(ocr.settings, "OCR_ENABLED", False)
    probe = Mock(side_effect=AssertionError("unexpected adapter request"))
    monkeypatch.setattr(ocr.requests, "get", probe)
    assert ocr.get_ocr_status() == {"status": "disabled"}
    probe.assert_not_called()


@pytest.mark.parametrize(("ok", "state", "expected"), [
    (True, "ready", "ready"), (False, "loading", "loading"),
    (False, "error", "error"), (True, "ok", "unavailable"),
    (False, "ready", "unavailable"),
])
def test_health_requires_ready_model(monkeypatch, ok, state, expected):
    monkeypatch.setattr(ocr.settings, "OCR_ENABLED", True)
    response = Mock(ok=ok)
    response.json.return_value = {"status": state}
    monkeypatch.setattr(ocr.requests, "get", Mock(return_value=response))
    assert ocr.get_ocr_status() == {"status": expected}


def test_unreachable_adapter(monkeypatch):
    monkeypatch.setattr(ocr.settings, "OCR_ENABLED", True)
    monkeypatch.setattr(ocr.requests, "get", Mock(side_effect=requests.ConnectionError))
    assert ocr.get_ocr_status() == {"status": "unavailable"}


def test_worker_preserves_error_code_and_source_page():
    response = Mock(status_code=504)
    response.json.return_value = {
        "error_code": "ocr_timeout", "error": "ocr_timeout", "message": "page_3: timed out"
    }
    assert _extract_upstream_error(response) == ("ocr_timeout", "page_3: timed out")
