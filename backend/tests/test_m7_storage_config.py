from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.core.config import StorageSettings
from app.services.storage import S3Storage


def test_aws_delegates_credentials_and_endpoint_to_sdk(monkeypatch):
    client = Mock()
    monkeypatch.setattr("app.services.storage.boto3.client", client)
    settings = StorageSettings(
        _env_file=None, storage_mode="aws", storage_bucket="finresearch-demo"
    )
    S3Storage(settings)
    assert client.call_args.args == ("s3",)
    assert set(client.call_args.kwargs) == {"region_name", "config"}
    assert client.call_args.kwargs["config"].s3 is None


def test_minio_keeps_explicit_credentials(monkeypatch):
    client = Mock()
    monkeypatch.setattr("app.services.storage.boto3.client", client)
    settings = StorageSettings(
        _env_file=None,
        storage_mode="minio",
        storage_bucket="finresearch-demo",
        storage_endpoint_url="http://minio:9000",
        storage_access_key_id="fixture-local",
        storage_secret_access_key="fixture-local-secret",
    )
    S3Storage(settings)
    assert client.call_args.kwargs["endpoint_url"] == "http://minio:9000"
    assert client.call_args.kwargs["aws_access_key_id"] == "fixture-local"
    assert client.call_args.kwargs["config"].s3["addressing_style"] == "path"


@pytest.mark.parametrize(
    ("mode", "fields"),
    [
        ("minio", {}),
        (
            "minio",
            {
                "storage_endpoint_url": "http://minio:9000",
                "storage_access_key_id": "only-one",
            },
        ),
        ("aws", {"storage_endpoint_url": "http://minio:9000"}),
        ("aws", {"storage_secret_access_key": "unexpected"}),
    ],
)
def test_invalid_storage_modes(mode, fields):
    with pytest.raises(ValidationError):
        StorageSettings(
            _env_file=None,
            storage_mode=mode,
            storage_bucket="finresearch-demo",
            **fields,
        )
