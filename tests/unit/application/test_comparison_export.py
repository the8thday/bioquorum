from html.parser import HTMLParser

from bioquorum.application.comparison_export import offline_html


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_portable_page_is_inert_and_preserves_the_decision_context():
    entry = {
        "comparison_id": "plan-a",
        "claim_text": "<img src=x onerror=alert(1)>",
        "created_at": "2026-11-29",
        "source_value": 21,
        "prior_comparison_results": ["prior-plan"],
        "spec": {
            "metric": "response",
            "unit": None,
            "unit_annotation": "cells",
            "unit_basis": "One count per input barcode",
            "analysis_unit": "donor",
            "threshold": 20,
            "direction": "above",
            "baseline_method": "filter before pairing",
            "author": "tester",
            "origin": "backfilled",
            "untested": ["another threshold"],
            "variants": [
                {
                    "parameter": "minimum",
                    "baseline": 2,
                    "alternative": 4,
                    "rationale": "exclude sparse donors",
                }
            ],
        },
        "rows": [
            {
                "arm": 0,
                "label": "Baseline",
                "status": "baseline",
                "value": 21,
                "run_id": "run-a",
                "reason": "",
                "code": "x < 4",
                "elapsed_s": 1.0,
            },
            {
                "arm": 1,
                "label": "Alternate",
                "status": "failed",
                "value": None,
                "run_id": None,
                "reason": "no donors",
                "elapsed_s": 1.1,
            },
        ],
        "summary": {"planned_variants": 1, "failed": 1, "extra_runs": 2},
    }
    page = offline_html(entry)
    parser = Tags()
    parser.feed(page)
    assert all(t not in {"script", "img", "link", "iframe", "form"} for t, _ in parser.tags)
    assert not any(a.get("src") or "onerror" in a for _, a in parser.tags)
    assert all(
        token in page
        for token in (
            "x &lt; 4",
            "no donors",
            "prior-plan",
            "another threshold",
            "exclude sparse donors",
            "21",
            "run-a",
            "donor",
            "Researcher-supplied unit",
            "One count per input barcode",
            "cells",
        )
    )
