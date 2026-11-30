"""Only synthetic credentials are used to verify the Google JSON parser."""

import base64
import json

import pytest

from app.core.google_service_account import (
    SERVICE_ACCOUNT_DECRYPT_ERROR,
    ServiceAccountConfigError,
    _parse_service_account_json,
    read_service_account_file,
)

_INFO = {
    "type": "service_account",
    "client_email": "fixture@example.test",
    "private_key": "-----BEGIN PRIVATE KEY-----\nfixture-only\n-----END PRIVATE KEY-----\n",
}


@pytest.mark.parametrize("raw", [
    json.dumps(_INFO),
    "\ufeff" + json.dumps(_INFO).replace(r"\n", "\n"),
    base64.b64encode(json.dumps(_INFO).encode("utf-8")).decode("ascii"),
    "'" + json.dumps({**_INFO, "private_key": _INFO["private_key"].replace("\n", r"\n")}) + "'",
    json.dumps(json.dumps(_INFO)),
    json.dumps({**_INFO, "private_key": _INFO["private_key"].replace("\n", "\\\n")}),
    base64.urlsafe_b64encode(("\ufeff" + json.dumps(_INFO)).encode("utf-8")).decode("ascii").rstrip("="),
], ids=["json", "bom-literal-newline", "base64", "wrapped-double-escaped-pem", "json-string",
        "backslash-real-newline", "base64-bom-unpadded"])
def test_service_account_formats(raw):
    assert _parse_service_account_json(raw) == _INFO


@pytest.mark.parametrize("raw", ["gAAAAABsynthetic-ciphertext", "\ufeff  'gAAAAABsynthetic-ciphertext' "])
def test_encrypted_service_account_error_does_not_echo_value(raw):
    with pytest.raises(ServiceAccountConfigError) as error:
        _parse_service_account_json(raw)
    assert str(error.value) == SERVICE_ACCOUNT_DECRYPT_ERROR


@pytest.mark.parametrize("raw", ["not-a-json-file", "[]", "eyJpbnZhbGlk", '"null"'])
def test_invalid_inputs_fail_with_safe_error(raw):
    with pytest.raises(ServiceAccountConfigError) as error:
        _parse_service_account_json(raw)
    assert raw not in str(error.value)


def test_file_parser_loads_utf8_bom_and_does_not_expose_invalid_path(tmp_path):
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(_INFO).replace(r"\n", "\n"), encoding="utf-8-sig")
    assert read_service_account_file(str(path)) == _INFO
    with pytest.raises(ServiceAccountConfigError) as error:
        read_service_account_file(str(path.with_name("unavailable-secret-path.json")))
    assert "unavailable-secret-path" not in str(error.value)
