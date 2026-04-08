# backend/gcs.py
import os
import json
import datetime
import tempfile
from google.cloud import storage
from dotenv import load_dotenv

load_dotenv()

BUCKET_NAME = os.environ["GCS_BUCKET_NAME"]
_client: storage.Client | None = None


def get_client() -> storage.Client:
    global _client
    if _client is None:
        _client = storage.Client()
    return _client


def get_bucket() -> storage.Bucket:
    return get_client().bucket(BUCKET_NAME)


# ── Core primitives ───────────────────────────────────────────────────────────

def upload_bytes(blob_path: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    blob = get_bucket().blob(blob_path)
    blob.upload_from_string(data, content_type=content_type)
    return f"gs://{BUCKET_NAME}/{blob_path}"


def upload_file(local_path: str, blob_path: str, content_type: str = "application/octet-stream") -> str:
    blob = get_bucket().blob(blob_path)
    blob.upload_from_filename(local_path, content_type=content_type)
    return f"gs://{BUCKET_NAME}/{blob_path}"


def download_bytes(blob_path: str) -> bytes:
    blob = get_bucket().blob(blob_path)
    return blob.download_as_bytes()


def download_to_file(blob_path: str, local_path: str) -> None:
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    blob = get_bucket().blob(blob_path)
    blob.download_to_filename(local_path)


def blob_exists(blob_path: str) -> bool:
    return get_bucket().blob(blob_path).exists()


def list_blobs(prefix: str) -> list[str]:
    return [b.name for b in get_client().list_blobs(BUCKET_NAME, prefix=prefix)]


# ── JSON helpers ──────────────────────────────────────────────────────────────

def read_json(blob_path: str) -> dict:
    return json.loads(download_bytes(blob_path).decode("utf-8"))


def write_json(blob_path: str, data: dict) -> str:
    return upload_bytes(
        blob_path,
        json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"),
        "application/json",
    )


def read_json_or_default(blob_path: str, default: dict | list) -> dict | list:
    """Read JSON blob, return default if blob does not exist yet."""
    if not blob_exists(blob_path):
        return default
    return read_json(blob_path)


# ── Download helper ───────────────────────────────────────────────────────────

def signed_download_url(blob_path: str, expiration_minutes: int = 15) -> str:
    """Generate a short-lived V4 signed URL for a blob."""
    blob = get_bucket().blob(blob_path)
    return blob.generate_signed_url(
        expiration=datetime.timedelta(minutes=expiration_minutes),
        method="GET",
        version="v4",
    )
