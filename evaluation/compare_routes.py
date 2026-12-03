"""Live A/B harness for comparing configured quality/economy routes on identical email briefs.

Set both route API keys first. Results are drafts plus provider telemetry, not automatic
quality judgments; reviewers should complete the rating fields before choosing defaults.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pipeline  # noqa: E402

SCENARIOS = [
    {"id": "reply_clear", "channel": "one_to_one", "highValue": False, "objective": "Confirm the revised proposal will arrive Friday.", "referenceContent": "The customer asked for a revised proposal by Friday and confirmed the project scope."},
    {"id": "reply_sensitive", "channel": "one_to_one", "highValue": True, "objective": "Acknowledge the outage and give only confirmed next steps.", "referenceContent": "The service was unavailable for 22 minutes. Engineering confirmed recovery; root cause is still under investigation."},
    {"id": "cold_no_signal", "channel": "batch", "highValue": False, "communicationType": "cold_outreach", "company": "Acme Systems", "role": "VP, AI Operations", "offer": "We help enterprise teams add access controls and audit trails to AI workflows.", "objective": "Ask whether governance is a priority."},
    {"id": "customer_update", "channel": "batch", "highValue": True, "communicationType": "customer_update", "objective": "Explain the migration window and ask the customer to confirm a maintenance slot.", "referenceContent": "The migration window is 21:00–22:00 UTC on Thursday. Do not promise zero downtime."},
]


def main() -> None:
    routes = {route: pipeline.model_config(route) for route in ("economy", "quality")}
    missing = [route for route, config in routes.items() if not config["key"]]
    if missing:
        raise SystemExit("Configure route-specific API keys before live A/B: " + ", ".join(missing))
    results = []
    for scenario in SCENARIOS:
        routed = "quality" if scenario["channel"] == "one_to_one" or scenario["highValue"] else "economy"
        variants = [("deterministic_template", "quality", True), ("economy", "economy", False), ("quality", "quality", False), ("routed", routed, False)]
        for label, route, deterministic in variants:
            payload = {"communicationType": scenario.get("communicationType", "inbound_reply"), "person": "Jordan Lee", "recipientEmail": "jordan@example.test", "company": scenario.get("company", "Acme Systems"), "role": scenario.get("role", "Operations lead"), "offer": scenario.get("offer", ""), "objective": scenario["objective"], "referenceContent": scenario.get("referenceContent", ""), "modelRoute": route, "brandVoice": "Clear, considerate, direct", "audienceName": "Operations contacts", "audienceNeeds": "Accurate next steps", "formality": 4, "playfulness": 1, "warmth": 4, "brevity": 4}
            data = pipeline.validate_input(payload)
            if deterministic:
                with patch.object(pipeline, "model_config", return_value={"key": "", "base": "", "provider": "local template", "model": "deterministic", "route": route}):
                    draft, evidence, mode, fallback = pipeline.create_email_draft(data)
            else:
                draft, evidence, mode, fallback = pipeline.create_email_draft(data)
            results.append({"scenarioId": scenario["id"], "channel": scenario["channel"], "variant": label, "route": route, "provider": routes[route]["provider"], "model": routes[route]["model"], "mode": mode, "telemetry": draft.get("modelTelemetry"), "subject": draft.get("subject"), "body": draft.get("body"), "grounding": draft.get("grounding"), "claims": draft.get("claims"), "fallbackReason": fallback, "reviewerRating": None, "evidenceGrounding": None, "personalizationRelevance": None, "offerRelevance": None, "acceptable": None, "editedCharacters": None, "reviewSeconds": None})
    output = {"createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "note": "Each pair uses the same scenario input. Fill reviewerRating, acceptable, and editedCharacters before comparing routes.", "results": results}
    target = Path(__file__).with_name("route_comparison.json")
    target.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote four-way {len(SCENARIOS)}-scenario workflow comparison to {target}")


if __name__ == "__main__":
    main()
