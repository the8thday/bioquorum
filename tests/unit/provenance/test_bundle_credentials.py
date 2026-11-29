"""Credential checks for portable archives already written on disk."""

from zipfile import ZipFile

import pytest

from bioquorum.policy.secrets import SensitiveRecordError
from bioquorum.provenance.bundle_credentials import check_bundle_credentials


def test_cached_archive_checks_json_credential_assignments(tmp_path):
    path = tmp_path / "session.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", '{"spec_version":"1","run_records":[]}')
        archive.writestr("review/sources.json", '{"password":"inert-historical-fixture"}')
    with pytest.raises(SensitiveRecordError):
        check_bundle_credentials(path)


def test_clean_older_manifest_without_run_records_remains_readable(tmp_path):
    path = tmp_path / "legacy.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", '{"spec_version":"0","files":{}}')
        archive.writestr("review/sources.json", '{"source":"An ordinary observation."}')
    check_bundle_credentials(path)
