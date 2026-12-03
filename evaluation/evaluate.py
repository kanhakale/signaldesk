"""Offline, deterministic evaluation over the versioned scenario fixture set."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pipeline  # noqa: E402

DATASET = Path(__file__).with_name("dataset.json")
RESULTS = Path(__file__).with_name("results.json")
OFFER = "We help enterprise teams move AI workflows from pilot to production with access controls and audit trails."
DATA = {"person": "Jordan Lee", "role": "VP, AI Operations", "company": "Acme Systems", "domain": "acme.example", "profileUrl": "", "location": "Seattle", "industry": "enterprise software", "offer": OFFER, "proof": "", "cta": "Would a short conversation be useful?", "cues": ["AI production", "governance", "audit trails"]}


def fixture(row: dict) -> dict:
    age = row.get("ageDays", 10)
    published = (datetime.now(timezone.utc) - timedelta(days=age)).isoformat(timespec="seconds")
    return {
        "title": row["title"], "snippet": row["excerpt"], "excerpt": row["excerpt"],
        "articleText": row["excerpt"] + " Additional article context verifies the operational change and intended enterprise audience. " * 4,
        "publisher": "Reuters", "publisherUrl": "https://reuters.com", "originalUrl": f"https://reuters.com/story/{row['id'].lower()}",
        "resolvedUrl": f"https://reuters.com/story/{row['id'].lower()}", "canonicalUrl": f"https://reuters.com/story/{row['id'].lower()}",
        "publishedAt": published, "ageDays": max(0, age), "dateState": row.get("dateState", "valid"), "dateConflict": row.get("dateConflict", False), "dateVerified": True,
        "fetchStatus": row.get("fetchStatus", "full_text"), "sourceClass": "trusted secondary", "sourceScore": 88,
        "corroborationCount": 1, "sourceConflict": row.get("sourceConflict", False), "excerptSource": "article text"
    }


def measures(labels: list[bool], predicted: list[bool]) -> dict:
    tp = sum(y and p for y, p in zip(labels, predicted))
    fp = sum((not y) and p for y, p in zip(labels, predicted))
    fn = sum(y and not p for y, p in zip(labels, predicted))
    return {"truePositive": tp, "falsePositive": fp, "falseNegative": fn,
            "precision": round(tp / max(1, tp + fp), 3), "recall": round(tp / max(1, tp + fn), 3)}


def main() -> None:
    rows = json.loads(DATASET.read_text(encoding="utf-8"))
    if not 30 <= len(rows) <= 45:
        raise SystemExit("Dataset must contain 30–45 labeled scenarios.")
    items = [fixture(row) for row in rows]
    pipeline.assess_signals(items, DATA, {"state": "unverified"})
    labels = [row["label"] for row in rows]
    # Reconstructed first-pass keyword baseline: target string + explicit business-action verb + any offer/cue token.
    baseline = []
    cues = pipeline.tokens(OFFER + " " + " ".join(DATA["cues"]))
    for item in items:
        title = item["title"]
        company_match = pipeline.entity_in_text(DATA["company"], title)
        action = any(phrase in title.lower() for phrase in pipeline.ACTION_PHRASES)
        cue_match = bool(cues & pipeline.tokens(title + " " + item["excerpt"]))
        baseline.append(company_match and action and cue_match)
    enhanced = [item["eligible"] for item in items]
    dimension_summary = {}
    for key in ("evidence", "role", "problem", "timing", "entity"):
        positives = [item.get("dimensions", {}).get(key, 0) for item, label in zip(items, labels) if label]
        negatives = [item.get("dimensions", {}).get(key, 0) for item, label in zip(items, labels) if not label]
        dimension_summary[key] = {"positiveMean": round(sum(positives) / max(1, len(positives)), 2), "negativeMean": round(sum(negatives) / max(1, len(negatives)), 2)}
    selected = [item for item in items if item.get("eligible")]
    grounding_checks = []
    for item in selected:
        draft = pipeline.build_template(DATA, item, {"state": "probable"})
        for claim in draft["claims"]:
            grounding_checks.append(claim.get("basis") != "source" or bool(claim.get("evidenceIds")) and set(claim["evidenceIds"]) <= {"E1"})
    grounding_accuracy = round(sum(grounding_checks) / max(1, len(grounding_checks)), 3)
    identity_scenarios = [
        ("unverified", []),
        ("weak_match", [{"title": "Jordan Lee speaks about AI at Acme Systems", "snippet": "Jordan Lee at Acme Systems discussed AI operations."}]),
        ("corroborated", [
            {"title": "Jordan Lee leads AI operations at Acme Systems", "snippet": "Jordan Lee, VP of AI Operations at Acme Systems in Seattle."},
            {"title": "Acme Systems names Jordan Lee to AI operations role", "snippet": "Jordan Lee of Acme Systems will lead AI operations in Seattle."}
        ]),
        ("ambiguous", [
            {"title": "Jordan Lee works at Acme Systems", "snippet": "Jordan Lee at Acme Systems."},
            {"title": "Jordan Lee joins Globex", "snippet": "Jordan Lee is an executive at Globex."}
        ])
    ]
    identity_correct = 0
    identity_results = []
    for expected, evidence in identity_scenarios:
        actual = pipeline.resolve_identity(DATA, evidence)["state"]
        identity_correct += actual == expected
        identity_results.append({"expected": expected, "predicted": actual})
    output = {
        "datasetVersion": "1.1", "scenarioCount": len(rows), "positiveLabels": sum(labels),
        "baseline": measures(labels, baseline), "enhancedDeterministicScreen": measures(labels, enhanced),
        "groundingTraceabilityCheck": {"claimCount": len(grounding_checks), "traceableSourceClaimRate": grounding_accuracy,
                                       "definition": "Structural check that each source claim emitted by the local template cites a known evidence ID; it does not verify semantic truth."},
        "identityAccuracyCheck": {"scenarioCount": len(identity_scenarios), "correct": identity_correct,
                                   "accuracy": round(identity_correct / len(identity_scenarios), 3), "predictions": identity_results,
                                   "definition": "Exact state match on four hand-built identity fixtures; not a representative identity benchmark."},
        "relevanceDimensionSummary": dimension_summary,
        "humanModelRouteComparison": {"status": "not_run", "reason": "Requires both provider routes to be configured and a reviewer to rate identical scenario drafts for evidence grounding, personalization, offer relevance, draft quality, edits, and acceptance.", "costPerAcceptableDraft": None},
        "scenarioPredictions": [{"id": row["id"], "label": row["label"], "baselineSelected": base, "enhancedEligible": new, "hardReject": item.get("hardReject", "")}
                                for row, base, new, item in zip(rows, baseline, enhanced, items)],
        "limitations": ["Synthetic, curated, single-article scenarios; not a production-news benchmark.",
                        "The enhanced metric evaluates deterministic rules and dimension thresholds; optional LLM ranking is not called by this offline run.",
                        "Human draft quality and review-effort metrics require reviewer sessions and are reported from the app's feedback log, not simulated here."]
    }
    RESULTS.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: output[k] for k in ("scenarioCount", "positiveLabels", "baseline", "enhancedDeterministicScreen", "groundingTraceabilityCheck")}, indent=2))
    print(f"Wrote {RESULTS}")


if __name__ == "__main__":
    main()
