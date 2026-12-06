"""Offline regression tests for the required edge cases and input contracts."""
from __future__ import annotations

import json
import io
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pipeline  # noqa: E402
import store  # noqa: E402


DATA = {"person": "Jordan Lee", "role": "VP, AI Operations", "company": "Acme Systems", "domain": "acme.example", "profileUrl": "", "location": "Seattle", "industry": "software", "offer": "AI workflow access controls and audit trails", "proof": "", "cta": "Would a conversation be useful?", "cues": ["AI production", "governance"]}


def article(title: str, excerpt: str, **overrides) -> dict:
    row = {"title": title, "snippet": excerpt, "excerpt": excerpt, "articleText": (excerpt + " Verified report text about enterprise operations. ") * 6,
           "publisher": "Reuters", "publisherUrl": "https://reuters.com", "originalUrl": "https://reuters.com/story",
           "resolvedUrl": "https://reuters.com/story", "canonicalUrl": "https://reuters.com/story", "publishedAt": "2026-11-20T00:00:00+00:00",
           "ageDays": 11, "dateState": "valid", "dateVerified": True, "fetchStatus": "full_text", "sourceClass": "trusted secondary",
           "sourceScore": 88, "corroborationCount": 1, "sourceConflict": False, "excerptSource": "article text"}
    row.update(overrides)
    return row


class PipelineTests(unittest.TestCase):
    def test_no_credible_signal_uses_conservative_fallback(self):
        item = article("Acme Systems publishes quarterly facilities report", "The report covers offices and energy use.")
        pipeline.assess_signals([item], DATA, {"state": "unverified"})
        self.assertFalse(item["eligible"])
        draft = pipeline.build_template(DATA, None, {"state": "unverified"})
        self.assertIn("No public signal cleared the evidence threshold", draft["grounding"])
        self.assertIn(DATA["offer"], draft["body"])
        self.assertTrue(all(c["basis"] != "source" for c in draft["claims"]))

    def test_company_initiative_headline_with_singular_launch_can_qualify(self):
        data = {**DATA, "person": "Satya Nadella", "role": "Chairman and CEO", "company": "Microsoft",
                "offer": "SignalDesk helps enterprise teams automate repetitive workflows using AI, with access controls, audit trails, and measurable operating outcomes.", "cues": []}
        item = article(
            "Microsoft and organizations across industries launch AI Transparency Initiative to strengthen enterprise trust in AI models and agents",
            "At Microsoft Ignite, Microsoft Chairman and CEO Satya Nadella announced the AI Transparency Initiative, a collaborative effort to advance transparency, security, and governance across AI models and providers.",
            publisher="news.microsoft.com", publisherUrl="https://news.microsoft.com",
            originalUrl="https://news.microsoft.com/source/2026/11/17/microsoft-and-organizations-across-industries-launch-ai-transparency-initiative-to-strengthen-enterprise-trust-in-ai-models-and-agents",
            resolvedUrl="https://news.microsoft.com/source/2026/11/17/microsoft-and-organizations-across-industries-launch-ai-transparency-initiative-to-strengthen-enterprise-trust-in-ai-models-and-agents",
            canonicalUrl="https://news.microsoft.com/source/2026/11/17/microsoft-and-organizations-across-industries-launch-ai-transparency-initiative-to-strengthen-enterprise-trust-in-ai-models-and-agents",
            publishedAt="2026-11-17T00:00:00+00:00", ageDays=20,
            sourceClass="secondary / unclassified", sourceScore=48,
        )
        pipeline.assess_signals([item], data, {"state": "corroborated", "confidence": 82})
        self.assertTrue(item["businessAction"])
        self.assertTrue(item["eligible"])

    def test_ambiguous_name_requires_clarification(self):
        items = [
            article("Jordan Lee discusses AI operations at Acme Systems", "Jordan Lee, VP of AI Operations at Acme Systems in Seattle, discussed governance."),
            article("Jordan Lee joins Globex", "Jordan Lee joined Globex as an operations executive.")
        ]
        identity = pipeline.resolve_identity(DATA, items)
        self.assertEqual(identity["state"], "ambiguous")
        self.assertTrue(identity["needsClarification"])

    def test_conflicting_reports_are_suppressed(self):
        item = article("Acme Systems announces production AI launch", "Acme Systems announced production AI workflow controls.", sourceConflict=True)
        pipeline.assess_signals([item], DATA, {"state": "unverified"})
        self.assertFalse(item["eligible"])
        self.assertIn("disagree", item["hardReject"])

    def test_sensitive_news_is_suppressed(self):
        item = article("Acme Systems launches AI service after data breach", "The launch follows a data breach and investigation.")
        pipeline.assess_signals([item], DATA, {"state": "unverified"})
        self.assertFalse(item["eligible"])
        self.assertTrue(item["sensitiveCoverage"])

    def test_validation_and_query_budget(self):
        with self.assertRaises(pipeline.InputError):
            pipeline.validate_input(["not", "an", "object"])
        valid = dict(DATA)
        valid["cues"] = [f"cue {i}" for i in range(8)]
        self.assertLessEqual(len(pipeline.query_plan(valid)), pipeline.MAX_QUERIES)

    def test_non_outreach_email_uses_user_context_and_fixed_contract(self):
        payload = {"communicationType": "inbound_reply", "person": "Jordan", "recipientEmail": "jordan@example.com", "objective": "Confirm we can send the revised proposal Friday.", "referenceContent": "Customer asked for a revised proposal by Friday."}
        data = pipeline.validate_input(payload)
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "SIGNALDESK_API_KEY": "", "OPENAI_API_KEY": ""}, clear=True), patch.object(pipeline, "_model_call", side_effect=RuntimeError("Ollama unavailable")):
            draft, evidence, mode, fallback = pipeline.create_email_draft(data)
        self.assertEqual(mode, "template_fallback")
        self.assertEqual(draft["mode"], "template")
        self.assertEqual(evidence[0]["kind"], "user_provided_content")
        self.assertIn("subject", draft)
        self.assertIn("claims", draft)

    def test_provider_selection_stays_configurable(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "dsk", "SIGNALDESK_MODEL": "deepseek-flash"}, clear=True):
            deepseek = pipeline.model_config()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "oai"}, clear=True):
            openai = pipeline.model_config()
        self.assertEqual(deepseek["provider"], "DeepSeek")
        self.assertEqual(deepseek["base"], "https://api.deepseek.com")
        self.assertEqual(openai["provider"], "OpenAI")
        self.assertEqual(openai["model"], "gpt-6.2-sol")

    def test_no_cloud_credentials_defaults_to_local_ollama(self):
        with patch.dict(os.environ, {}, clear=True):
            config = pipeline.model_config("quality")
        self.assertEqual(config["provider"], "Ollama (local)")
        self.assertEqual(config["base"], "http://127.0.0.1:11434/v1")
        self.assertEqual(config["model"], "qwen3:8b")

    def test_vercel_without_cloud_credentials_never_defaults_to_local_ollama(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=True):
            config = pipeline.model_config("quality")
        self.assertEqual(config["provider"], "OpenRouter")
        self.assertEqual(config["base"], "https://openrouter.ai/api/v1")
        self.assertEqual(config["model"], "google/gemma-4-26b-a4b-it:free")
        self.assertEqual(config["key"], "")

    def test_openrouter_key_is_detected_without_provider_override(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-test-key"}, clear=True):
            config = pipeline.model_config("quality")
        self.assertEqual(config["provider"], "OpenRouter")
        self.assertEqual(config["base"], "https://openrouter.ai/api/v1")
        self.assertEqual(config["key"], "or-test-key")

    def test_ollama_local_route_uses_chat_completions_and_parses_json(self):
        response_body = json.dumps({"choices": [{"message": {"content": json.dumps({"answer": "local"})}}], "usage": {"prompt_tokens": 12, "completion_tokens": 4}}).encode()
        mock_response = unittest.mock.MagicMock()
        mock_response.__enter__.return_value.read.return_value = response_body
        env = {"SIGNALDESK_QUALITY_PROVIDER": "ollama", "SIGNALDESK_QUALITY_API_BASE": "http://127.0.0.1:11434/v1", "SIGNALDESK_QUALITY_MODEL": "qwen3:8b"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline.urllib.request, "urlopen", return_value=mock_response) as urlopen:
            result = pipeline._model_call("Return JSON.", {"input": "test"}, route="quality")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/v1/chat/completions")
        self.assertEqual(result["answer"], "local")
        self.assertEqual(result["_signaldeskMeta"]["provider"], "Ollama (local)")

    def test_gemini_native_adapter_uses_google_key_and_normalizes_response(self):
        response_body = json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps({"answer": "gemini"})}]}}], "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 5}}).encode()
        mock_response = unittest.mock.MagicMock()
        mock_response.__enter__.return_value.read.return_value = response_body
        env = {"SIGNALDESK_QUALITY_PROVIDER": "gemini", "SIGNALDESK_QUALITY_API_KEY": "google-test-key", "SIGNALDESK_QUALITY_MODEL": "gemini-test"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline.urllib.request, "urlopen", return_value=mock_response) as urlopen:
            result = pipeline._model_call("Return JSON.", {"input": "test"}, route="quality")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent")
        self.assertEqual(request.get_header("X-goog-api-key"), "google-test-key")
        self.assertEqual(result["answer"], "gemini")
        self.assertEqual(result["_signaldeskMeta"]["inputTokens"], 20)

    def test_anthropic_messages_adapter_uses_native_headers_and_parses_text(self):
        response_body = json.dumps({"content": [{"type": "text", "text": "```json\n{\"answer\": \"claude\"}\n```"}], "usage": {"input_tokens": 15, "output_tokens": 4}}).encode()
        mock_response = unittest.mock.MagicMock()
        mock_response.__enter__.return_value.read.return_value = response_body
        env = {"SIGNALDESK_QUALITY_PROVIDER": "anthropic", "SIGNALDESK_QUALITY_API_KEY": "anthropic-test-key", "SIGNALDESK_QUALITY_MODEL": "claude-test"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline.urllib.request, "urlopen", return_value=mock_response) as urlopen:
            result = pipeline._model_call("Return JSON.", {"input": "test"}, route="quality")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(request.get_header("X-api-key"), "anthropic-test-key")
        self.assertEqual(request.get_header("Anthropic-version"), "2023-06-01")
        self.assertEqual(result["answer"], "claude")

    def test_chat_completions_adapter_normalizes_openai_compatible_response(self):
        response_body = json.dumps({"choices": [{"message": {"content": "```json\n{\"answer\": \"chat\"}\n```"}}], "usage": {"prompt_tokens": 11, "completion_tokens": 3}}).encode()
        mock_response = unittest.mock.MagicMock()
        mock_response.__enter__.return_value.read.return_value = response_body
        env = {"SIGNALDESK_QUALITY_PROVIDER": "chat", "SIGNALDESK_QUALITY_API_KEY": "compatible-key", "SIGNALDESK_QUALITY_API_BASE": "https://example.ai/v1", "SIGNALDESK_QUALITY_MODEL": "compatible-model"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline.urllib.request, "urlopen", return_value=mock_response) as urlopen:
            result = pipeline._model_call("Return JSON.", {"input": "test"}, route="quality")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.ai/v1/chat/completions")
        self.assertEqual(result["answer"], "chat")
        self.assertEqual(result["_signaldeskMeta"]["outputTokens"], 3)

    def test_responses_adapter_uses_configured_base_and_output_text(self):
        response_body = json.dumps({"output_text": "{\"answer\": \"router\"}", "usage": {"input_tokens": 8, "output_tokens": 2}}).encode()
        mock_response = unittest.mock.MagicMock()
        mock_response.__enter__.return_value.read.return_value = response_body
        env = {"SIGNALDESK_QUALITY_PROVIDER": "responses", "SIGNALDESK_QUALITY_API_KEY": "router-key", "SIGNALDESK_QUALITY_MODEL": "test-responses-model", "SIGNALDESK_QUALITY_API_BASE": "https://openrouter.ai/api/v1"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline.urllib.request, "urlopen", return_value=mock_response) as urlopen:
            result = pipeline._model_call("Return JSON.", {"input": "test"}, route="quality")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://openrouter.ai/api/v1/responses")
        self.assertEqual(result["answer"], "router")

    def test_openrouter_uses_pinned_non_dynamic_fallback_by_default(self):
        config = {"providerId": "openrouter", "model": "google/gemma-4-26b-a4b-it:free"}
        with patch.dict(os.environ, {"SIGNALDESK_QUALITY_FALLBACK_MODEL": "openrouter/free"}, clear=True):
            self.assertEqual(pipeline._openrouter_fallback_model(config, "quality"), "baidu/ernie-5.5-flash-preview:free")

    def test_openrouter_retry_tracks_primary_and_actual_backup_models(self):
        data = pipeline.validate_input({"communicationType": "customer_update", "person": "Alex Morgan", "objective": "Share the pilot update and ask for a technical review", "referenceContent": "The demo pilot is complete. The rollout checklist is ready."})
        answer = {"subject": "Pilot update", "body": "The demo pilot is complete, and the rollout checklist is ready. Could you review the next step?", "grounding": "Based on the supplied update.", "claims": [{"basis": "user_input", "evidenceIds": ["U1"]}]}
        backup_response = {"model": "baidu/ernie-5.5-flash-preview:free", "choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 40, "completion_tokens": 30}}
        mock_response = unittest.mock.MagicMock()
        mock_response.__enter__.return_value.read.return_value = json.dumps(backup_response).encode()
        rate_limit = urllib.error.HTTPError("https://openrouter.ai/api/v1/chat/completions", 429, "rate limited", {}, io.BytesIO(b'{"error":{"message":"shared pool limit"}}'))
        env = {"SIGNALDESK_QUALITY_PROVIDER": "openrouter", "SIGNALDESK_QUALITY_API_KEY": "test-key", "SIGNALDESK_QUALITY_MODEL": "google/gemma-4-26b-a4b-it:free"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline.urllib.request, "urlopen", side_effect=[rate_limit, mock_response]) as urlopen:
            draft, _evidence, mode, fallback_reason = pipeline.create_email_draft(data)

        self.assertEqual(mode, "model")
        self.assertEqual(draft["modelName"], "baidu/ernie-5.5-flash-preview:free")
        self.assertEqual(draft["modelTelemetry"]["configuredModel"], "google/gemma-4-26b-a4b-it:free")
        self.assertEqual(draft["modelTelemetry"]["model"], "baidu/ernie-5.5-flash-preview:free")
        self.assertEqual([(a["model"], a["status"]) for a in draft["modelTelemetry"]["attempts"]], [("google/gemma-4-26b-a4b-it:free", "failed"), ("baidu/ernie-5.5-flash-preview:free", "succeeded")])
        self.assertEqual(fallback_reason, "")
        self.assertIn("backup model answered", draft["modelTelemetry"]["fallbackReason"])
        self.assertEqual(urlopen.call_count, 2)

    def test_non_json_model_text_is_preserved_for_human_review(self):
        raw_text = "Hi Jordan,\n\nYour team may find our audit workflow useful. Would you be open to a short conversation?"
        response_body = json.dumps({"model": "google/gemma-4-26b-a4b-it:free", "choices": [{"message": {"content": raw_text}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 15, "completion_tokens": 20}}).encode()
        mock_response = unittest.mock.MagicMock()
        mock_response.__enter__.return_value.read.return_value = response_body
        env = {"SIGNALDESK_QUALITY_PROVIDER": "openrouter", "SIGNALDESK_QUALITY_API_KEY": "test-key", "SIGNALDESK_QUALITY_MODEL": "google/gemma-4-26b-a4b-it:free"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline.urllib.request, "urlopen", return_value=mock_response):
            result = pipeline._model_call("Return JSON.", {"input": "test"}, route="quality")

        self.assertEqual(result["body"], raw_text)
        self.assertEqual(result["_signaldeskMeta"]["attempts"][0]["status"], "succeeded_with_format_warning")
        self.assertIn("preserved for human review", result["_signaldeskMeta"]["fallbackReason"])

    def test_cold_outreach_prompts_avoid_generic_praise_and_stacked_asks(self):
        answer = {"subject": "AI workflow controls", "body": "If this is a priority for your team, would a short conversation be useful?", "grounding": "Uses supplied context.", "claims": []}
        env = {"SIGNALDESK_QUALITY_PROVIDER": "openrouter", "SIGNALDESK_QUALITY_API_KEY": "test-key", "SIGNALDESK_QUALITY_MODEL": "test-model"}
        data = pipeline.validate_input({"communicationType": "cold_outreach", "person": "Jordan Lee", "role": "VP, Business Applications", "company": "Example Co", "offer": "AI workflow controls and audit trails", "objective": "Discuss workflow governance"})
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline, "_model_call", return_value=answer) as model_call:
            pipeline.build_contextual_draft(data, None, {"state": "unverified", "confidence": 20})
            pipeline.create_email_draft(data)

        self.assertEqual(model_call.call_count, 2)
        for call in model_call.call_args_list:
            instructions = call.args[0]
            self.assertIn("describe their role to them in third person", instructions)
            self.assertIn("one clear ask", instructions)
            self.assertIn("company praise", instructions)
            self.assertIn("Use a natural opening that refers to one specific supplied", instructions)
            self.assertIn("Use one or two sentences to connect the detail", instructions)
            self.assertIn("end with the supplied CTA verbatim once", instructions)
            self.assertIn("Do not invent a plausible-sounding scene", instructions)
            self.assertIn("The recipient's company is not the sender's company", instructions)
            self.assertIn("end with the placeholder '[Your name]'", instructions)
            self.assertIn("cta", call.args[1])

    def test_style_plan_uses_explicit_audience_inputs_and_never_infers_age(self):
        payload = {"communicationType": "inbound_reply", "person": "Jordan", "objective": "Answer the request", "audienceName": "New buyers", "audienceRole": "First-time homebuyer", "audienceNeeds": "Clear financing steps", "audienceLocation": "Vancouver", "audienceAgeSegment": "25-34", "brandVoice": "Calm and helpful", "formality": "4", "playfulness": "1", "warmth": "5", "brevity": "3"}
        data = pipeline.validate_input(payload)
        self.assertEqual(data["stylePlan"]["axes"]["formality"], 4)
        self.assertTrue(data["stylePlan"]["usedAgeSegment"])
        self.assertIn("explicitly selected audience age segment", data["stylePlan"]["rationale"])
        self.assertIn("no individual age", data["stylePlan"]["rationale"])
        no_age = pipeline.validate_input({"communicationType": "follow_up", "person": "Jordan", "objective": "Check in"})
        self.assertFalse(no_age["stylePlan"]["usedAgeSegment"])
        self.assertIn("Age is used only if the operator selected", no_age["stylePlan"]["rationale"])

    def test_saved_audience_profile_stores_brand_voice_and_style(self):
        profile = pipeline.validate_profile({"audienceName": "Weekend runners", "brandVoice": "Playful, upbeat, never pushy", "audienceRole": "Retail customer", "audienceNeeds": "Comfort and durability", "audienceAgeSegment": "25-34", "styleAxes": {"formality": 2, "playfulness": 5, "warmth": 4, "brevity": 4}})
        previous = store.PROFILES_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                store.PROFILES_PATH = Path(folder) / "profiles.json"
                saved = store.save_profile(profile)
                self.assertEqual(store.list_profiles()[0]["brandVoice"], "Playful, upbeat, never pushy")
                self.assertEqual(saved["styleAxes"]["playfulness"], 5)
        finally:
            store.PROFILES_PATH = previous

    def test_non_string_email_type_and_excess_source_urls_rejected(self):
        with self.assertRaises(pipeline.InputError):
            pipeline.validate_input({"communicationType": [], "person": "Jordan"})
        with self.assertRaises(pipeline.InputError):
            pipeline.validate_input({"communicationType": "follow_up", "person": "Jordan", "objective": "Check in", "sourceUrls": ["https://a.example/1", "https://b.example/2", "https://c.example/3", "https://d.example/4"]})
        linked = pipeline.validate_input({"communicationType": "customer_update", "person": "Jordan", "sourceUrls": "https://example.com/release"})
        self.assertEqual(linked["sourceUrls"], ["https://example.com/release"])

    def test_revision_output_must_preserve_valid_evidence_references(self):
        source = {"id": "S1", "kind": "public_url", "title": "Update", "url": "https://example.com", "text": "The project ships on Friday.", "verified": True}
        draft = {"subject": "Update", "body": "We ship Friday.", "grounding": "Based on the update.", "claims": [{"statement": "The project ships Friday.", "basis": "source", "evidenceIds": ["S1"]}]}
        answer = {"subject": "Project timing", "body": "The project is scheduled to ship Friday.", "grounding": "The date comes from the provided source.", "claims": [{"statement": "The project is scheduled to ship Friday.", "basis": "source", "evidenceIds": ["S1"]}]}
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}), patch.object(pipeline, "_model_call", return_value=answer):
            revised = pipeline.revise_email({"communicationType": "customer_update"}, draft, [source], "Make it more direct.")
        self.assertEqual(revised["mode"], "model_revision")
        self.assertEqual(revised["claims"][0]["evidenceIds"], ["S1"])

    def test_draft_claim_metadata_variants_do_not_discard_user_supported_draft(self):
        draft = {"subject": "Pilot update", "body": "The demo pilot is complete and the rollout checklist is ready.", "grounding": "Based on the reviewer-provided update.", "claims": [{"basis": "user_input", "evidenceIds": ["U1"]}]}
        validated = pipeline._validate_draft_output(draft, set(), user_input_ids={"U1"})
        self.assertEqual(validated["claims"], [{"statement": draft["body"], "basis": "user_input", "evidenceIds": []}])

        alias_draft = {**draft, "claims": [{"text": "The pilot is complete.", "basis": "user_input", "evidenceIds": []}]}
        aliased = pipeline._validate_draft_output(alias_draft, set(), user_input_ids={"U1"})
        self.assertEqual(aliased["claims"][0]["statement"], "The pilot is complete.")

    def test_complete_email_survives_missing_claim_metadata(self):
        data = pipeline.validate_input({"communicationType": "customer_update", "person": "Alex Morgan", "objective": "Share the pilot update and ask for a technical review", "referenceContent": "The demo pilot is complete. The rollout checklist is ready."})
        response = {"subject": ["invalid type"], "body": "The demo pilot is complete, and the rollout checklist is ready. Could you review the next step?", "grounding": {"invalid": "shape"}, "claims": [{"basis": "user_input", "evidenceIds": ["U1"]}]}

        def model_response(instructions, *_args):
            self.assertIn('"statement":"..."', instructions)
            self.assertIn("Every non-source claim must have evidenceIds: []", instructions)
            return response

        env = {"SIGNALDESK_QUALITY_PROVIDER": "openrouter", "SIGNALDESK_QUALITY_API_KEY": "test-key", "SIGNALDESK_QUALITY_MODEL": "google/gemma-4-26b-a4b-it:free"}
        with patch.dict(os.environ, env, clear=True), patch.object(pipeline, "_model_call", side_effect=model_response):
            draft, _evidence, mode, fallback_reason = pipeline.create_email_draft(data)

        self.assertEqual(mode, "model")
        self.assertEqual(fallback_reason, "")
        self.assertEqual(draft["subject"], "An update")
        self.assertIn("rollout checklist is ready", draft["body"])
        self.assertEqual(draft["claims"][0]["basis"], "user_input")
        self.assertEqual(draft["claims"][0]["statement"], draft["body"])
        self.assertIn("claim metadata", draft["grounding"].lower())

    def test_no_signal_model_draft_survives_invalid_auxiliary_fields(self):
        data = pipeline.validate_input({"communicationType": "cold_outreach", "person": "Taylor Demo", "role": "Operations Director", "company": "Northstar Demo Industries", "offer": "We help teams automate routine approval workflows with AI."})
        response = {"subject": ["invalid type"], "body": ["We help teams automate routine approval workflows with AI. ", {"text": "If useful, I can share a short overview."}], "grounding": 17, "claims": {"invalid": "shape"}, "_signaldeskMeta": {"model": "test-model", "provider": "DeepSeek", "latencyMs": 4}}
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=True), patch.object(pipeline, "_model_call", return_value=response):
            draft, mode, fallback_reason = pipeline.build_contextual_draft(data, None, {"state": "unverified", "confidence": 20})

        self.assertEqual(mode, "model")
        self.assertEqual(fallback_reason, "")
        self.assertEqual(draft["subject"], "A question for Northstar Demo Industries")
        self.assertIn("automate routine approval workflows", draft["body"])
        self.assertEqual(draft["claims"][0]["basis"], "inference")
        self.assertIn("claim metadata", draft["grounding"].lower())
        fallback = pipeline.build_template(data, None, {"state": "unverified"})
        self.assertIn(data["offer"], fallback["body"])
        self.assertIn("Would a short conversation next week be useful?", fallback["body"])
        self.assertNotIn("exploring workflow automation", fallback["body"])

    def test_whole_entity_match_avoids_substring_collision(self):
        self.assertFalse(pipeline.entity_in_text("Art", "The article discusses AI"))
        self.assertTrue(pipeline.entity_in_text("Acme Systems, Inc.", "Acme Systems launched a product"))

    def test_review_history_and_same_length_edits_are_recorded(self):
        previous = store.RUNS_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                store.RUNS_PATH = Path(folder) / "runs.json"
                run = {"id": "run_test", "originalDraft": {"body": "abcdefghij"}, "draft": {"body": "abcdefghij"}}
                store.save_run(run)
                reviewed = store.update_review("run_test", "edit", "subject", "abcdEfghij", "", 17, {"toneFit": 4, "brandFit": 5})
                self.assertEqual(reviewed["review"]["editedCharacters"], 1)
                store.update_review("run_test", "approve", "subject", "abcdEfghij", "", 9)
                self.assertEqual(len(store.get_run("run_test")["reviewEvents"]), 2)
                self.assertEqual(store.feedback_summary()["averageToneFit"], 4.0)
        finally:
            store.RUNS_PATH = previous

    def test_future_date_and_unavailable_full_text_rejected(self):
        future = article("Acme Systems launches AI workflow controls", "The launch adds audit trails.", dateState="future_date", ageDays=-1)
        partial = article("Acme Systems launches AI workflow controls", "The launch adds audit trails.", fetchStatus="short_text")
        pipeline.assess_signals([future, partial], DATA, {"state": "unverified"})
        self.assertIn("future-dated", future["hardReject"])
        self.assertIn("Full article", partial["hardReject"])

    def test_outreach_decision_exposes_no_trigger_reasoning(self):
        decision = pipeline.decide_outreach([], {"state": "unverified", "confidence": 31}, None)
        self.assertEqual(decision["action"], "no_suitable_trigger")
        self.assertIn("No candidate passed", decision["reason"])

    def test_low_identity_confidence_requests_clarification(self):
        decision = pipeline.decide_outreach([], {"state": "ambiguous", "confidence": 20, "needsClarification": True, "clarification": "Provide a profile URL."}, None)
        self.assertEqual(decision["action"], "request_clarification")

    def test_ssrf_filter_rejects_private_and_redirect_targets(self):
        with patch.object(pipeline.socket, "getaddrinfo", return_value=[(None, None, None, None, ("127.0.0.1", 443))]):
            self.assertFalse(pipeline._safe_https("https://example.com/path"))
        self.assertFalse(pipeline._safe_https("http://example.com"))
        self.assertFalse(pipeline._safe_https("https://user:pass@example.com"))

    def test_suppression_and_atomic_cross_campaign_dedupe(self):
        old_batches, old_suppressions = store.BATCHES_PATH, store.SUPPRESSIONS_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                store.BATCHES_PATH = Path(folder) / "batches.json"
                store.SUPPRESSIONS_PATH = Path(folder) / "suppressions.json"
                store.add_suppressions([{"email": "blocked@example.com", "reason": "opt-out"}])
                self.assertEqual(store.list_suppressions()[0]["email"], "blocked@example.com")
                first = {"id": "b1", "campaignName": "First", "records": [{"id": "r1", "contact": {"email": "same@example.com"}, "status": "approved"}]}
                store.create_batch_with_dedupe(first)
                second = {"id": "b2", "campaignName": "Second", "records": [{"id": "r2", "contact": {"email": "same@example.com"}, "status": "approved"}]}
                store.create_batch_with_dedupe(second)
                self.assertEqual(store.get_batch("b2")["records"][0]["status"], "excluded")
        finally:
            store.BATCHES_PATH, store.SUPPRESSIONS_PATH = old_batches, old_suppressions

    def test_interrupted_smtp_attempt_is_delivery_unknown(self):
        old_batches = store.BATCHES_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                store.BATCHES_PATH = Path(folder) / "batches.json"
                store.save_batch({"id": "b1", "status": "sending", "records": [{"id": "r1", "status": "sending"}]})
                store.recover_interrupted_batches()
                batch = store.get_batch("b1")
                self.assertEqual(batch["status"], "paused")
                self.assertEqual(batch["records"][0]["status"], "delivery_unknown")
        finally:
            store.BATCHES_PATH = old_batches

    def test_atomic_send_claim_blocks_duplicate_and_suppressed_recipients(self):
        old_batches, old_suppressions = store.BATCHES_PATH, store.SUPPRESSIONS_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                store.BATCHES_PATH = Path(folder) / "batches.json"
                store.SUPPRESSIONS_PATH = Path(folder) / "suppressions.json"
                store.save_batch({"id": "b1", "campaignName": "A", "status": "sent", "records": [{"id": "r1", "contact": {"email": "same@example.com"}, "status": "sent"}]})
                store.save_batch({"id": "b2", "campaignName": "B", "status": "sending", "records": [{"id": "r2", "contact": {"email": "same@example.com"}, "status": "approved"}]})
                claimed = store.claim_batch_recipient_send("b2", "r2", "key", "<message@example.com>", "2026-11-30T00:00:00+00:00")
                self.assertEqual(claimed["records"][0]["status"], "excluded")
                self.assertIn("Duplicate", claimed["records"][0]["reason"])
                store.save_batch({"id": "b3", "campaignName": "C", "status": "sending", "records": [{"id": "r3", "contact": {"email": "blocked@example.com"}, "status": "approved"}]})
                store.add_suppressions([{"email": "blocked@example.com", "reason": "opt-out"}])
                blocked = store.claim_batch_recipient_send("b3", "r3", "key2", "<message2@example.com>", "2026-11-30T00:00:00+00:00")
                self.assertEqual(blocked["records"][0]["status"], "excluded")
        finally:
            store.BATCHES_PATH, store.SUPPRESSIONS_PATH = old_batches, old_suppressions

    def test_multi_index_search_preserves_provider_provenance_and_dedupes(self):
        def fake_search(query, engine):
            return [{"title": "Acme Systems launches governed AI workflows", "publisher": "Reuters", "originalUrl": "https://reuters.com/story", "query": query, "sourceEngine": engine}]
        with patch.object(pipeline, "search_query", side_effect=fake_search):
            result = pipeline.run_research(DATA)
        self.assertEqual(len(result["signals"]), 1)
        self.assertEqual(set(result["signals"][0]["searchSources"]), {"Google News RSS", "Bing News RSS", "GDELT DOC"})
        self.assertEqual(result["sourceCoverage"]["providerRequestCount"], 10)
        self.assertEqual(result["sourceCoverage"]["resultCounts"]["GDELT DOC"], 1)
        self.assertTrue(pipeline.has_sufficient_signal_coverage(result["sourceCoverage"]))

    def test_optional_profile_timeout_does_not_block_empty_news_indexes(self):
        data = pipeline.validate_input({"communicationType": "cold_outreach", "person": "Taylor Demo", "role": "Operations Director", "company": "Northstar Demo Industries", "offer": "We help teams automate approvals."})
        with patch.dict(os.environ, {"SIGNALDESK_PROFILE_SEARCH_PROVIDER": "tavily", "TAVILY_API_KEY": "test-key"}, clear=True), patch.object(pipeline, "search_query", return_value=[]), patch.object(pipeline, "search_person_profiles", side_effect=RuntimeError("TLS handshake timed out")):
            result = pipeline.run_research(data)

        self.assertEqual(result["signals"], [])
        self.assertTrue(any(row["sourceEngine"] == "Tavily web search" for row in result["failures"]))
        self.assertEqual(result["sourceCoverage"]["signalEnginesResponded"], ["Google News RSS", "Bing News RSS", "GDELT DOC"])
        self.assertTrue(pipeline.has_sufficient_signal_coverage(result["sourceCoverage"]))
        self.assertFalse(pipeline.has_sufficient_signal_coverage({"signalEngineSuccessCount": 1}))

    def test_rss_parser_retains_publisher_and_search_engine(self):
        xml = b'''<rss><channel><item><title>Acme releases controls</title><link>https://publisher.example/story</link><description>Article summary</description><pubDate>Sun, 30 Nov 2026 10:00:00 GMT</pubDate><source url="https://publisher.example">Publisher</source></item></channel></rss>'''
        parsed = pipeline._parse_rss(xml, "Bing News RSS")
        self.assertEqual(parsed[0]["publisher"], "Publisher")
        self.assertEqual(parsed[0]["sourceEngine"], "Bing News RSS")
        self.assertEqual(parsed[0]["originalUrl"], "https://publisher.example/story")

    def test_gdelt_observation_time_is_not_mislabeled_as_publication_date(self):
        from unittest.mock import Mock
        previous = pipeline._gdelt_last_request
        pipeline._gdelt_last_request = 1.0
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps({"articles": [{"title": "Acme announces controls", "url": "https://publisher.example/story", "domain": "publisher.example", "seendate": "20261201T090000Z", "language": "English", "sourceCountry": "US"}]}).encode()
        try:
            with patch.object(pipeline.urllib.request, "urlopen", return_value=response):
                item = pipeline._fetch_gdelt('"Acme Systems" AI controls')[0]
            self.assertEqual(item["sourceEngine"], "GDELT DOC")
            self.assertIsNone(item["ageDays"])
            self.assertEqual(item["publishedAt"], "")
            self.assertTrue(item["providerObservedAt"].startswith("2026-12-01"))
        finally:
            pipeline._gdelt_last_request = previous

    def test_public_greenhouse_board_is_active_context_with_association_guard(self):
        from unittest.mock import Mock
        html_description = "<div>We are hiring for AI operations, production workflow governance, access controls and audit trails. </div>" * 12
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps({"jobs": [{"title": "AI Operations Lead", "content": html_description, "absolute_url": "https://boards.greenhouse.io/acme/jobs/123", "location": {"name": "Seattle"}}]}).encode()
        with patch.object(pipeline, "_safe_https", return_value=True), patch.object(pipeline.urllib.request, "build_opener", return_value=Mock(open=Mock(return_value=response))):
            items, engine, error = pipeline._fetch_operator_source("https://boards.greenhouse.io/acme", 1, DATA)
        self.assertEqual(engine, "Greenhouse public jobs API")
        self.assertFalse(error)
        self.assertEqual(items[0]["dateState"], "current_posting")
        self.assertEqual(items[0]["publishedAt"], "")
        self.assertTrue(items[0]["sourceAssociationMatch"])
        pipeline.assess_signals(items, DATA, {"state": "unverified"})
        self.assertTrue(items[0]["eligible"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
