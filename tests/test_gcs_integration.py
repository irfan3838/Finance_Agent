"""
Unit tests for backend/gcs.py — all GCS calls are mocked.
"""
from unittest.mock import MagicMock, patch
import os

# Set a dummy bucket name so gcs module can be imported without real credentials
os.environ.setdefault("GCS_BUCKET_NAME", "test-bucket")


@patch("backend.gcs.get_bucket")
def test_write_json_uploads_correct_blob(mock_get_bucket):
    mock_blob = MagicMock()
    mock_get_bucket.return_value.blob.return_value = mock_blob
    from backend.gcs import write_json
    # ExtractionResult uses _meta alias — verify it round-trips through write_json
    write_json("output_json/test-run.json", {"_meta": {"amc": "TestAMC"}, "_nav_hints": {}})
    mock_blob.upload_from_string.assert_called_once()
    payload = mock_blob.upload_from_string.call_args[0][0]
    assert b'"_meta"' in payload


@patch("backend.gcs.get_bucket")
def test_read_json_or_default_returns_default_when_blob_missing(mock_get_bucket):
    mock_blob = MagicMock()
    mock_blob.exists.return_value = False
    mock_get_bucket.return_value.blob.return_value = mock_blob
    from backend.gcs import read_json_or_default
    # registry.json starts empty on first deploy
    result = read_json_or_default("uploads/registry.json", default=[])
    assert result == []


@patch("backend.gcs.get_client")
def test_scheme_cache_gcs_fallback(mock_get_client):
    # Verifies (category_key, scheme_name) cache miss falls back to GCS blob scan
    mock_get_client.return_value.list_blobs.return_value = []
    from backend.agents.scheme_extractor import _find_cached_result
    result = _find_cached_result("equity_fof", "Nippon India Large Cap Fund")
    assert result is None
