"""Cross-process compute acceptance with an isolated scheduler and predictor fixture."""

import pytest
from evals.v1_4_compute import rehearse


@pytest.mark.integration
def test_submit_recovery_and_export(tmp_path):
    report = rehearse(tmp_path)
    assert report["scheduler_dispatches"] == 1
    assert report["after_lost_start"] == "unknown"
    assert report["after_lost_ack"] == "unknown"
    assert report["after_reconcile"] == "completed"
    assert report["bundle_verified"] and report["viewer_catalog"] == "structure"
    assert report["real_gpu_predictions"] == 0
