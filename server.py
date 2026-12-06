"""Local HTTP/SSE application server for SignalDesk."""
from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import smtplib
import ssl
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import parseaddr
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from difflib import SequenceMatcher

import pipeline
import store

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
PORT = int(os.environ.get("SIGNALDESK_PORT", "8765"))
MAX_BODY = 48_000
BATCH_MAX_BODY = 512_000
logging.basicConfig(level=os.environ.get("SIGNALDESK_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("signaldesk.server")
_smtp_validated_fingerprint = ""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def smtp_settings() -> dict:
    host = os.environ.get("SIGNALDESK_SMTP_HOST", "").strip()
    port_text = os.environ.get("SIGNALDESK_SMTP_PORT", "587").strip()
    username = os.environ.get("SIGNALDESK_SMTP_USERNAME", "").strip()
    password = os.environ.get("SIGNALDESK_SMTP_PASSWORD", "").strip()
    sender = os.environ.get("SIGNALDESK_SMTP_FROM", username).strip()
    address = parseaddr(sender)[1]
    if not host or any(c.isspace() for c in host) or port_text not in {"465", "587"} or not username or not password or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", address):
        raise pipeline.InputError("Configure an SMTP host, port 465/587, username, password, and valid sender address.")
    value = {"host": host, "port": int(port_text), "username": username, "password": password, "sender": sender}
    value["fingerprint"] = hashlib.sha256("\0".join(str(value[k]) for k in ("host", "port", "username", "password", "sender")).encode()).hexdigest()
    return value


def open_smtp(settings: dict):
    context = ssl.create_default_context()
    if settings["port"] == 465:
        connection = smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=20, context=context)
    else:
        connection = smtplib.SMTP(settings["host"], settings["port"], timeout=20)
        connection.ehlo()
        connection.starttls(context=context)
        connection.ehlo()
    connection.login(settings["username"], settings["password"])
    return connection


def valid_optout_footer(value: str) -> bool:
    text = value.casefold()
    has_instruction = any(term in text for term in ("unsubscribe", "opt out", "opt-out", "contact preferences"))
    return has_instruction and bool(re.search(r"https://[^\s<>]+|mailto:[^\s<>]+", value, re.I))


def _exclude_record(batch: dict, record_id: str, reason: str) -> None:
    record = next((item for item in batch.get("records", []) if item.get("id") == record_id), None)
    if record and record.get("status") == "approved":
        record["status"] = "excluded"
        record["reason"] = reason
        batch["updatedAt"] = utc_now()


class Handler(BaseHTTPRequestHandler):
    server_version = "SignalDesk/0.2"

    def log_message(self, format: str, *args) -> None:
        log.info("http %s", format % args)

    def _json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self, max_body: int = MAX_BODY) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise pipeline.InputError("Invalid Content-Length header.") from exc
        if length <= 0 or length > max_body:
            raise pipeline.InputError(f"Request body must be between 1 byte and {max_body // 1000} KB.")
        try:
            payload = json.loads(self.rfile.read(length))
            reviewer = getattr(self, "reviewer_email", None)
            if reviewer and isinstance(payload, dict) and self.path in {"/api/review", "/api/batch/review", "/api/batch/send"}:
                payload["_reviewerEmail"] = reviewer
            return payload
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise pipeline.InputError("Request body must contain valid JSON.") from exc

    def _send_event(self, payload: dict) -> bool:
        try:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # Keep processing and persist the run even if the browser has gone away.
            return False

    def do_GET(self) -> None:
        if self.path == "/api/status":
            config = pipeline.model_config()
            economy = pipeline.model_config("economy")
            configured = bool(config["key"])
            try:
                smtp = smtp_settings()
                smtp_configured = True
                smtp_validated = bool(_smtp_validated_fingerprint and _smtp_validated_fingerprint == smtp["fingerprint"])
            except pipeline.InputError:
                smtp_configured, smtp_validated = False, False
            quality_fallback = pipeline._openrouter_fallback_model(config, "quality")
            economy_fallback = pipeline._openrouter_fallback_model(economy, "economy")
            quality_last_resort = pipeline._openrouter_last_resort_model(config, "quality")
            economy_last_resort = pipeline._openrouter_last_resort_model(economy, "economy")
            self._json(200, {"modelConfigured": configured, "model": config["model"] if configured else "Deterministic template", "provider": config["provider"] if configured else "local template", "qualityRoute": {"configured": bool(config["key"]), "model": config["model"], "provider": config["provider"], "fallbackModel": quality_fallback or None, "lastResortModel": quality_last_resort or None}, "economyRoute": {"configured": bool(economy["key"]), "model": economy["model"], "provider": economy["provider"], "fallbackModel": economy_fallback or None, "lastResortModel": economy_last_resort or None}, "networkResearch": True, "modelApiBase": config["base"] if configured else "", "batchSendingConfigured": smtp_configured, "batchSendingValidated": smtp_validated, "batchSendingProvider": "SMTP/TLS" if smtp_configured else "Not configured"})
            return
        if self.path == "/api/runs":
            self._json(200, store.list_runs())
            return
        if self.path == "/api/profiles":
            self._json(200, store.list_profiles())
            return
        if self.path == "/api/batches":
            self._json(200, store.list_batches())
            return
        if self.path == "/api/suppressions":
            self._json(200, store.list_suppressions())
            return
        if self.path == "/api/feedback":
            summary = store.feedback_summary()
            events = [event for batch in store.list_batches() for record in batch.get("records", []) for event in record.get("reviewEvents", [])]
            summary["batch"] = {"reviewedRecipients": len(events), "approved": sum(event.get("action") == "approved" for event in events), "excluded": sum(event.get("action") == "excluded" for event in events), "edited": sum(event.get("editedCharacters", 0) > 0 for event in events), "averageReviewSeconds": round(sum(event.get("durationSeconds", 0) for event in events) / max(1, len(events))), "editedCharacters": sum(event.get("editedCharacters", 0) for event in events)}
            self._json(200, summary)
            return
        if self.path == "/app.js":
            try:
                content = (STATIC / "app.js").read_bytes()
            except OSError:
                self.send_error(500, "Application script is missing.")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        try:
            content = (STATIC / "index.html").read_bytes()
        except OSError:
            self.send_error(500, "Interface file is missing.")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_DELETE(self) -> None:
        if self.path != "/api/suppressions":
            self.send_error(404)
            return
        try:
            payload = self._read_json()
            email = pipeline.clean_text(payload.get("email", ""), 254).lower()
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                raise pipeline.InputError("Provide a valid email address to remove from suppression.")
            self._json(200, store.remove_suppression(email))
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})

    def do_POST(self) -> None:
        if self.path == "/api/suppressions":
            self._update_suppressions()
            return
        if self.path == "/api/batch/smtp-check":
            self._check_smtp()
            return
        if self.path == "/api/batch/control":
            self._control_batch()
            return
        if self.path == "/api/batch/verify":
            self._verify_delivery()
            return
        if self.path == "/api/batch/draft":
            self._draft_batch()
            return
        if self.path == "/api/batch/review":
            self._review_batch()
            return
        if self.path == "/api/batch/send":
            self._send_batch()
            return
        if self.path == "/api/profiles":
            self._save_profile()
            return
        if self.path == "/api/review":
            self._save_review()
            return
        if self.path == "/api/revise":
            self._revise_run()
            return
        if self.path != "/api/run":
            self.send_error(404)
            return
        try:
            data = pipeline.validate_input(self._read_json())
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})
            return

        run = {"id": "run_" + uuid.uuid4().hex[:16], "startedAt": utc_now(), "person": data["person"], "role": data["role"], "company": data["company"], "recipientEmail": data.get("recipientEmail", ""), "communicationType": data["communicationType"], "stylePlan": data["stylePlan"], "inputSnapshot": data, "status": "Researching", "decision": "in_progress", "queryPlan": [], "signals": [], "evidence": [], "identity": {}, "warnings": [], "draft": None, "originalDraft": None, "review": None, "reviewEvents": [], "revisionHistory": []}
        store.save_run(run)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        disconnected = False

        def progress(stage: str, status: str, label: str) -> None:
            nonlocal disconnected
            if not self._send_event({"type": "stage", "stage": stage, "status": status, "label": label}):
                disconnected = True

        try:
            progress("validate", "running", "Checking target fields and optional profile/domain inputs.")
            if data["communicationType"] != "cold_outreach":
                progress("validate", "complete", "Email type, recipient, purpose and reference material validated.")
                progress("research", "complete", "Using the operator-provided inbound email, notes and requested URLs.")
                progress("evidence", "running", "Collecting pasted context and up to three safe HTTPS sources.")
                draft, evidence, draft_mode, fallback_reason = pipeline.create_email_draft(data)
                run["draft"], run["evidence"], run["draftMode"] = draft, evidence, draft_mode
                run["draftFallbackReason"] = fallback_reason
                run["warnings"].extend({"type": "source", "message": x["error"] + " " + x.get("url", "")} for x in evidence if x.get("error"))
                run["decision"] = "email_draft_ready"
                run["eligibleSignalCount"] = 0
                run["status"] = "Ready to review"
                run["finishedAt"] = utc_now()
                run["originalDraft"] = dict(draft)
                if fallback_reason:
                    run["warnings"].append({"type": "draft_fallback", "message": fallback_reason})
                progress("evidence", "complete", f"{sum(bool(x.get('text')) for x in evidence)} reference item(s) have readable content.")
                progress("identity", "complete", "Recipient identity comes from the operator's selected message or input.")
                progress("rank", "complete", "Draft uses the selected email type and fixed claim/evidence contract.")
                progress("draft", "complete", f"{draft_mode} email prepared; nothing sent.")
                store.save_run(run)
                self._send_event({"type": "complete", "run": run, "disconnectedDuringRun": disconnected})
                log.info("run=%s type=%s draft_mode=%s", run["id"], run["communicationType"], draft_mode)
                return
            plan = pipeline.query_plan(data)
            run["queryPlan"] = plan
            progress("validate", "complete", f"Validated input; research budget is {len(plan)} queries.")
            research = pipeline.run_research(data, progress)
            run["queryPlan"] = research["queryPlan"]
            run["sourceCoverage"] = research.get("sourceCoverage", {})
            run["warnings"].extend(research["failures"])
            progress("identity", "running", "Checking public name, company, role and location references.")
            if not research["signals"]:
                if not pipeline.has_sufficient_signal_coverage(research.get("sourceCoverage", {})):
                    raise RuntimeError("Too few independent news indexes responded to classify this as a no-signal case. Retry the search or add a source URL; partial failures are recorded in this run.")
                run["signals"] = []
                run["identity"] = pipeline.resolve_identity(data, [])
                run["identity"]["profileCandidates"] = research.get("identityCandidates", [])
                run["identity"]["companyContext"] = research.get("companyContext")
                progress("identity", "complete", f"Identity is {run['identity']['state']} ({run['identity']['confidence']}/100).")
                progress("rank", "running", "No articles were returned; preserving the no-signal path.")
                progress("rank", "complete", "No result cleared signal eligibility.")
                run["decision"] = "no_credible_signal"
                run["outreachDecision"] = pipeline.decide_outreach([], run["identity"], None)
                progress("draft", "running", "Building a conservative no-trigger fallback.")
                draft, draft_mode, fallback_reason = pipeline.build_contextual_draft(data, None, run["identity"])
                run["draft"], run["draftMode"], run["draftFallbackReason"] = draft, draft_mode, fallback_reason
            else:
                enriched = pipeline.enrich_and_rank(research, data, progress)
                run["signals"] = enriched["signals"]
                run["identity"] = enriched["identity"]
                progress("identity", "complete", f"Identity is {run['identity']['state']} ({run['identity']['confidence']}/100).")
                if run["identity"].get("needsClarification"):
                    run["decision"] = "needs_clarification"
                    run["outreachDecision"] = pipeline.decide_outreach(run["signals"], run["identity"], None)
                    run["clarification"] = run["identity"]["clarification"]
                    progress("draft", "running", "Stopping person-specific drafting until identity is clarified.")
                    run["draft"] = {"subject": "Confirm prospect identity", "body": "", "grounding": run["identity"]["clarification"], "claims": [], "mode": "none"}
                    run["draftMode"] = "blocked_identity"
                else:
                    progress("contextual", "running", "Applying contextual role/offer relevance where configured; hard rules stay in control.")
                    contextual, rank_mode, rank_note = pipeline.contextual_rank(run["signals"], data, run["identity"])
                    run["signals"] = contextual
                    run["rankMode"] = rank_mode
                    run["warnings"].append({"type": "contextual_rank", "message": rank_note})
                    progress("contextual", "complete", rank_note)
                    eligible = pipeline.select_signals(run["signals"], rank_mode)
                    progress("rank", "complete", f"{len(eligible)} signals passed hard filters; alternatives remain visible.")
                    selected = next((item for item in run["signals"] if item.get("selected")), None)
                    run["selectedSignalId"] = selected.get("evidenceId", "E1") if selected else None
                    if selected:
                        selected["evidenceId"] = "E1"
                    run["outreachDecision"] = pipeline.decide_outreach(run["signals"], run["identity"], selected)
                    if selected:
                        run["decision"] = "grounded_signal_found"
                    else:
                        run["decision"] = "no_credible_signal"
                    progress("draft", "running", "Preparing a reviewable draft with claim-to-evidence references.")
                    draft, draft_mode, fallback_reason = pipeline.build_contextual_draft(data, selected, run["identity"])
                    run["draft"], run["draftMode"], run["draftFallbackReason"] = draft, draft_mode, fallback_reason
                    run["eligibleSignalCount"] = len(eligible)
                    if fallback_reason:
                        run["warnings"].append({"type": "draft_fallback", "message": fallback_reason})
                if run["identity"].get("clarification"):
                    run["warnings"].append({"type": "identity", "message": run["identity"]["clarification"]})

            run["finishedAt"] = utc_now()
            run["originalDraft"] = dict(run.get("draft") or {})
            run["status"] = {"grounded_signal_found": "Ready for review", "no_credible_signal": "Review needed · no credible trigger", "needs_clarification": "Clarification needed"}.get(run["decision"], "Review needed")
            store.save_run(run)
            progress("draft", "complete", f"{run['draftMode']} draft prepared; nothing was sent.")
            self._send_event({"type": "complete", "run": run, "disconnectedDuringRun": disconnected})
            log.info("run=%s decision=%s signals=%d rank_mode=%s draft_mode=%s", run["id"], run["decision"], len(run.get("signals", [])), run.get("rankMode", "n/a"), run.get("draftMode", "n/a"))
        except Exception as exc:
            run["finishedAt"] = utc_now()
            run["status"] = "Research failed · inspect run warnings"
            run["decision"] = "research_failed"
            run["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
            run["warnings"].append({"type": "pipeline", "message": run["error"]})
            store.save_run(run)
            self._send_event({"type": "error", "message": run["error"], "run": run})
            log.exception("run=%s stage_failure", run["id"])

    def _update_suppressions(self) -> None:
        try:
            payload = self._read_json(BATCH_MAX_BODY)
            if not isinstance(payload, dict) or not isinstance(payload.get("emails"), list):
                raise pipeline.InputError("Provide a list of addresses to suppress.")
            reason = pipeline.clean_text(payload.get("reason", ""), 200) or "Operator added to global suppression list."
            if len(payload["emails"]) > 500:
                raise pipeline.InputError("Add no more than 500 addresses in one request.")
            entries = []
            for raw in payload["emails"]:
                email = pipeline.clean_text(raw, 254).casefold()
                if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                    raise pipeline.InputError("Every suppression entry must be a valid email address.")
                entries.append({"email": email, "reason": reason, "addedAt": utc_now()})
            suppressions = store.add_suppressions(entries)
            suppressed = {item["email"].casefold() for item in entries}
            for prior in store.list_batches():
                def apply(batch):
                    for record in batch.get("records", []):
                        if record.get("contact", {}).get("email", "").casefold() in suppressed and record.get("status") in {"pending_review", "approved", "failed"}:
                            record["status"] = "excluded"
                            record["reason"] = "Added to global suppression list."
                    batch["updatedAt"] = utc_now()
                store.mutate_batch(prior["id"], apply)
            self._json(200, suppressions)
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})

    def _check_smtp(self) -> None:
        global _smtp_validated_fingerprint
        connection = None
        try:
            smtp = smtp_settings()
            connection = open_smtp(smtp)
            connection.quit()
            connection = None
            _smtp_validated_fingerprint = smtp["fingerprint"]
            self._json(200, {"validated": True, "provider": "SMTP/TLS", "sender": parseaddr(smtp["sender"])[1]})
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            _smtp_validated_fingerprint = ""
            log.warning("smtp validation failed error_type=%s", type(exc).__name__)
            self._json(502, {"error": f"SMTP/TLS validation failed ({type(exc).__name__}); sending remains disabled."})
        finally:
            if connection:
                try:
                    connection.close()
                except Exception:
                    pass

    def _control_batch(self) -> None:
        try:
            payload = self._read_json()
            if not isinstance(payload, dict):
                raise pipeline.InputError("Batch control request must be an object.")
            batch_id = pipeline.clean_text(payload.get("id", ""), 80)
            action = payload.get("action")
            allowed = {"pause", "resume", "cancel"}
            if action not in allowed:
                raise pipeline.InputError("Choose pause, resume, or cancel.")
            def update(batch):
                status = batch.get("status")
                if action == "pause" and status == "sending":
                    batch["status"] = "paused"
                elif action == "resume" and status == "paused":
                    batch["status"] = "approved"
                elif action == "cancel" and status not in {"sent", "cancelled"}:
                    batch["status"] = "cancelled"
                else:
                    raise pipeline.InputError(f"Cannot {action} a campaign in state {status}.")
                batch["updatedAt"] = utc_now()
            batch = store.mutate_batch(batch_id, update)
            if batch is None:
                self._json(404, {"error": "Batch was not found."})
                return
            self._json(200, {"batch": batch})
        except pipeline.InputError as exc:
            self._json(409, {"error": str(exc)})

    def _verify_delivery(self) -> None:
        try:
            payload = self._read_json()
            if not isinstance(payload, dict):
                raise pipeline.InputError("Delivery verification must be an object.")
            batch_id = pipeline.clean_text(payload.get("id", ""), 80)
            record_id = pipeline.clean_text(payload.get("recordId", ""), 80)
            decision = payload.get("decision")
            note = pipeline.clean_text(payload.get("verificationNote", ""), 500)
            if decision not in {"confirmed_sent", "confirmed_not_sent"} or len(note) < 12:
                raise pipeline.InputError("Choose a delivery outcome and record at least 12 characters explaining how it was verified.")
            def update(batch):
                record = next((item for item in batch.get("records", []) if item.get("id") == record_id), None)
                if not record or record.get("status") != "delivery_unknown":
                    raise pipeline.InputError("Only an unknown delivery can be manually verified.")
                record["status"] = "sent" if decision == "confirmed_sent" else "approved"
                record["deliveryVerifiedAt"] = utc_now()
                record["verificationNote"] = note
                if decision == "confirmed_sent":
                    record["sentAt"] = record.get("sentAt") or utc_now()
                else:
                    record.pop("sendError", None)
                batch["status"] = "paused"
                batch["updatedAt"] = utc_now()
            batch = store.mutate_batch(batch_id, update)
            if batch is None:
                self._json(404, {"error": "Batch was not found."})
                return
            self._json(200, {"batch": batch})
        except pipeline.InputError as exc:
            self._json(409, {"error": str(exc)})

    def _draft_batch(self) -> None:
        try:
            payload = self._read_json(BATCH_MAX_BODY)
            if not isinstance(payload, dict):
                raise pipeline.InputError("Batch request must be an object.")
            def text_field(key: str, limit: int) -> str:
                value = payload.get(key, "")
                if not isinstance(value, str) or len(value) > limit:
                    raise pipeline.InputError(f"{key} must be text no longer than {limit} characters.")
                return pipeline.clean_text(value, limit)
            name = text_field("campaignName", 120)
            offer = text_field("offer", 700)
            objective = text_field("objective", 500)
            footer = text_field("footer", 500)
            recipients = payload.get("recipients")
            if not name or not offer or not objective:
                raise pipeline.InputError("Campaign name, offer, and goal are required.")
            if not valid_optout_footer(footer):
                raise pipeline.InputError("The footer must name unsubscribe/contact preferences and include an HTTPS or mailto destination.")
            if not isinstance(recipients, list) or not 1 <= len(recipients) <= 20:
                raise pipeline.InputError("A batch must contain between 1 and 20 rows.")
            seen = set()
            records = []
            prepared = []
            axes = payload.get("styleAxes", {})
            if not isinstance(axes, dict):
                raise pipeline.InputError("Style axes must be an object.")
            allowed_contact_fields = {"name", "email", "company", "role", "need", "location", "context", "doNotContact", "modelRoute"}
            field_limits = {"name": 120, "email": 254, "company": 160, "role": 160, "need": 500, "location": 120, "context": 1400}
            suppressed = {item["email"].casefold(): item for item in store.list_suppressions()}
            prior_addresses = {record.get("contact", {}).get("email", "").casefold()
                               for prior in store.list_batches() for record in prior.get("records", [])
                               if record.get("contact", {}).get("email")}
            for index, contact in enumerate(recipients, start=1):
                if not isinstance(contact, dict):
                    raise pipeline.InputError(f"Row {index} must be an object.")
                unexpected = set(contact) - allowed_contact_fields
                if unexpected:
                    raise pipeline.InputError(f"Row {index} has unexpected field(s): {', '.join(sorted(unexpected))}.")
                if any(not isinstance(contact.get(key, ""), str) or len(contact.get(key, "")) > limit for key, limit in field_limits.items()):
                    raise pipeline.InputError(f"Row {index} has a non-text or over-length field.")
                if not isinstance(contact.get("doNotContact", False), bool):
                    raise pipeline.InputError(f"Row {index} do_not_contact must be a true/false value.")
                route = contact.get("modelRoute", "economy")
                if route not in {"economy", "quality"}:
                    raise pipeline.InputError(f"Row {index} model_route must be economy or quality.")
                name_value = pipeline.clean_text(contact.get("name", ""), 120)
                email = pipeline.clean_text(contact.get("email", ""), 254).lower()
                company = pipeline.clean_text(contact.get("company", ""), 160)
                if not name_value or not email or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                    raise pipeline.InputError(f"Row {index} needs a name and valid email address.")
                if email in seen:
                    raise pipeline.InputError(f"Duplicate recipient address in row {index}: {email}.")
                seen.add(email)
                record_id = "contact_" + uuid.uuid4().hex[:12]
                contact_summary = {"name": name_value, "email": email, "company": company, "role": contact.get("role", ""), "need": contact.get("need", ""), "location": contact.get("location", ""), "context": contact.get("context", ""), "modelRoute": route}
                if contact.get("doNotContact") or email in suppressed or email in prior_addresses:
                    reason = "Marked do not contact in the uploaded list." if contact.get("doNotContact") else "Address is on the global suppression list." if email in suppressed else "Duplicate contact already exists in a prior campaign."
                    records.append({"id": record_id, "contact": contact_summary, "status": "excluded", "reason": reason})
                    continue
                fields = {
                    "communicationType": "cold_outreach", "person": name_value,
                    "recipientEmail": email, "company": company or "your team",
                    "role": pipeline.clean_text(contact.get("role", ""), 160),
                    "audienceRole": pipeline.clean_text(contact.get("role", ""), 160),
                    "audienceName": text_field("audienceName", 120),
                    "audienceNeeds": pipeline.clean_text(contact.get("need", ""), 500),
                    "audienceLocation": pipeline.clean_text(contact.get("location", ""), 120),
                    "referenceContent": pipeline.clean_text(contact.get("context", ""), 1400),
                    "objective": objective, "offer": offer,
                    "cta": text_field("cta", 180),
                    "brandVoice": text_field("brandVoice", 500),
                    "styleRationale": text_field("styleRationale", 700),
                    "formality": axes.get("formality", 3), "playfulness": axes.get("playfulness", 2),
                    "warmth": axes.get("warmth", 3), "brevity": axes.get("brevity", 4),
                    "modelRoute": route,
                }
                data = pipeline.validate_input(fields)
                prepared.append((record_id, fields, data))

            def draft_contact(item: tuple[str, dict, dict]) -> dict:
                record_id, fields, data = item
                draft, evidence, mode, fallback_reason = pipeline.create_email_draft(data)
                if footer.casefold() not in draft["body"].casefold():
                    draft["body"] = draft["body"].rstrip() + "\n\n" + footer
                return {"id": record_id, "contact": {"name": data["person"], "email": data["recipientEmail"], "company": data["company"], "role": fields["role"], "need": fields["audienceNeeds"], "location": fields["audienceLocation"], "context": fields["referenceContent"], "modelRoute": data["modelRoute"]}, "inputSnapshot": data, "draft": draft, "originalDraft": {"subject": draft.get("subject", ""), "body": draft.get("body", "")}, "evidence": evidence, "draftMode": mode, "fallbackReason": fallback_reason, "status": "pending_review"}

            with ThreadPoolExecutor(max_workers=3) as pool:
                records.extend(pool.map(draft_contact, prepared))
            batch = {"id": "batch_" + uuid.uuid4().hex[:16], "createdAt": utc_now(), "campaignName": name, "audienceName": text_field("audienceName", 120), "objective": objective, "offer": offer, "cta": text_field("cta", 180), "footer": footer, "brandVoice": text_field("brandVoice", 500), "styleAxes": axes, "modelRoute": "mixed" if any(r.get("contact", {}).get("modelRoute") == "quality" for r in records) else "economy", "records": records, "status": "ready_for_review"}
            store.create_batch_with_dedupe(batch)
            self._json(200, {"batch": batch})
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            log.exception("batch draft failed")
            frames = traceback.extract_tb(exc.__traceback__)
            origin = f" at {frames[-1].name}:{frames[-1].lineno}" if frames else ""
            detail = f"missing field {str(exc.args[0])[:100]}" if isinstance(exc, KeyError) and exc.args else type(exc).__name__
            detail += origin
            self._json(502, {"error": f"Batch drafting failed ({detail}); no emails were sent."})

    def _review_batch(self) -> None:
        try:
            payload = self._read_json(BATCH_MAX_BODY)
            if not isinstance(payload, dict):
                raise pipeline.InputError("Batch review request must be an object.")
            batch_id = pipeline.clean_text(payload.get("id", ""), 80)
            changes = payload.get("records")
            if not isinstance(changes, list):
                raise pipeline.InputError("Batch review changes must be a list.")
            duration = payload.get("reviewDurationSeconds", 0)
            if not isinstance(duration, int) or isinstance(duration, bool):
                raise pipeline.InputError("Review duration must be an integer.")
            def update(batch):
                by_id = {record["id"]: record for record in batch["records"]}
                if batch.get("status") in {"sending", "cancelled", "sent"}:
                    raise pipeline.InputError(f"Cannot edit a campaign in state {batch.get('status')}.")
                for change in changes:
                    if not isinstance(change, dict) or change.get("id") not in by_id:
                        raise pipeline.InputError("A reviewed recipient was not found in this batch.")
                    record = by_id[change["id"]]
                    if record.get("status") in {"sent", "sending", "delivery_unknown"} or (record.get("status") == "excluded" and not record.get("draft")):
                        continue
                    subject = pipeline.clean_text(change.get("subject", record.get("draft", {}).get("subject", "")), 120)
                    raw_body = change.get("body", record.get("draft", {}).get("body", ""))
                    if not isinstance(raw_body, str):
                        raise pipeline.InputError("Draft bodies must be text.")
                    body = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", raw_body.replace("\r", ""))).strip()[:5000]
                    action_status = {"approve": "approved", "approved": "approved", "exclude": "excluded", "excluded": "excluded", "pending_review": "pending_review"}.get(change.get("action"))
                    if action_status is None:
                        raise pipeline.InputError("Choose approve, exclude, or pending review.")
                    if action_status == "approved" and (not subject or not body):
                        raise pipeline.InputError("Approved drafts need both a subject and a message.")
                    old_body = record.get("draft", {}).get("body", "")
                    edited = sum(max(i2-i1, j2-j1) for tag, i1, i2, j1, j2 in SequenceMatcher(None, old_body, body).get_opcodes() if tag != "equal")
                    record.setdefault("reviewEvents", []).append({"action": action_status, "at": utc_now(), "reviewerEmail": payload.get("_reviewerEmail"), "durationSeconds": max(0, min(duration, 86400)), "editedCharacters": edited})
                    record["reviewEvents"] = record["reviewEvents"][-20:]
                    record.setdefault("draft", {})["subject"] = subject
                    record["draft"]["body"] = body
                    record["status"] = action_status
                    if action_status == "approved":
                        record.pop("sendError", None)
                    record["reviewedAt"] = utc_now()
                active = [record for record in batch["records"] if record.get("status") != "excluded"]
                batch["status"] = "approved" if active and all(record.get("status") in {"approved", "sent"} for record in active) else "ready_for_review"
                batch["updatedAt"] = utc_now()
            batch = store.mutate_batch(batch_id, update)
            if batch is None:
                self._json(404, {"error": "Batch was not found."})
                return
            self._json(200, {"batch": batch})
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})

    def _send_batch(self) -> None:
        try:
            payload = self._read_json(BATCH_MAX_BODY)
            if not isinstance(payload, dict):
                raise pipeline.InputError("Batch send request must be an object.")
            batch_id = pipeline.clean_text(payload.get("id", ""), 80)
            batch = store.get_batch(batch_id)
            if not batch:
                self._json(404, {"error": "Batch was not found."})
                return
            if batch.get("status") in {"sending", "paused", "cancelled", "sent"}:
                raise pipeline.InputError(f"Campaign is currently {batch.get('status')}; use the campaign controls first.")
            smtp = smtp_settings()
            if not _smtp_validated_fingerprint or _smtp_validated_fingerprint != smtp["fingerprint"]:
                self._json(409, {"error": "SMTP/TLS credentials changed or have not been validated. Validate the connection before sending."})
                return
            ready = [record for record in batch["records"] if record.get("status") == "approved"]
            expected = payload.get("expectedCount")
            if not isinstance(expected, int) or expected != len(ready) or expected < 1:
                raise pipeline.InputError("The approved recipient count changed. Review the batch again before sending.")
            if payload.get("confirmBatchName") != batch.get("campaignName"):
                raise pipeline.InputError("Enter the exact campaign name to confirm this send.")
            if any(record.get("status") == "pending_review" for record in batch["records"]):
                raise pipeline.InputError("Review, approve, or exclude every draft before sending.")
            if any(record.get("status") in {"delivery_unknown", "sending"} for record in batch["records"]):
                raise pipeline.InputError("Resolve every delivery-unknown recipient manually before resuming this campaign.")
            suppressed = {item["email"].casefold() for item in store.list_suppressions()}
            newly_suppressed = [record for record in ready if record.get("contact", {}).get("email", "").casefold() in suppressed]
            if newly_suppressed:
                def exclude_suppressed(current):
                    for record in current["records"]:
                        if record.get("contact", {}).get("email", "").casefold() in suppressed and record.get("status") == "approved":
                            record["status"] = "excluded"
                            record["reason"] = "Address is on the global suppression list."
                    current["updatedAt"] = utc_now()
                batch = store.mutate_batch(batch_id, exclude_suppressed)
                self._json(409, {"error": "The global suppression list excluded one or more approved recipients. Review the updated batch." , "batch": batch})
                return
            for record in ready:
                recipient = record.get("contact", {}).get("email", "")
                body = record.get("draft", {}).get("body", "")
                if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", recipient):
                    raise pipeline.InputError("An approved recipient address is invalid.")
                if not valid_optout_footer(batch.get("footer", "")) or batch.get("footer", "").casefold() not in body.casefold():
                    raise pipeline.InputError("An approved message is missing a valid unsubscribe/contact-preference footer.")
            # TLS handshake and auth happen before any delivery state changes.
            smtp = open_smtp(smtp)
            def start_campaign(current):
                if current.get("status") not in {"ready_for_review", "approved", "partially_sent"}:
                    raise pipeline.InputError(f"Campaign cannot start from {current.get('status')}.")
                current["status"] = "sending"
                current["sendConfirmedBy"] = payload.get("_reviewerEmail")
                current["sendConfirmedAt"] = utc_now()
                current["updatedAt"] = utc_now()
            try:
                batch = store.mutate_batch(batch_id, start_campaign)
            except Exception:
                try:
                    smtp.quit()
                except Exception:
                    pass
                raise
            try:
                for record in ready:
                    current = store.get_batch(batch_id)
                    if not current or current.get("status") != "sending":
                        break
                    current_record = next((item for item in current["records"] if item.get("id") == record["id"]), None)
                    if not current_record or current_record.get("status") != "approved":
                        continue
                    email = current_record["contact"]["email"].casefold()
                    stable_key = hashlib.sha256(f"{batch_id}\0{record['id']}".encode()).hexdigest()
                    from_domain = parseaddr(smtp["sender"])[1].rsplit("@", 1)[-1]
                    message_id = f"<signaldesk-{stable_key[:32]}@{from_domain}>"
                    current = store.claim_batch_recipient_send(batch_id, record["id"], stable_key, message_id, utc_now())
                    current_record = next(item for item in current["records"] if item["id"] == record["id"])
                    if current_record.get("status") != "sending":
                        continue
                    message = EmailMessage()
                    message["From"] = smtp["sender"]
                    message["To"] = current_record["contact"]["email"]
                    message["Subject"] = current_record["draft"]["subject"]
                    message["Message-ID"] = message_id
                    message.set_content(current_record["draft"]["body"])
                    try:
                        refused = smtp.send_message(message)
                        state, error = ("failed", "Recipient rejected by mail server") if refused else ("sent", "")
                    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPHeloError) as exc:
                        state, error = "failed", type(exc).__name__
                    except Exception as exc:
                        state, error = "delivery_unknown", type(exc).__name__
                    def finish_record(current_batch):
                        current_record = next(item for item in current_batch["records"] if item["id"] == record["id"])
                        if current_record.get("status") != "sending" or current_record.get("sendIdempotencyKey") != stable_key:
                            return
                        current_record["status"] = state
                        current_record["sendError"] = error
                        if state == "sent":
                            current_record["sentAt"] = utc_now()
                            current_record.pop("sendError", None)
                        current_batch["updatedAt"] = utc_now()
                    store.mutate_batch(batch_id, finish_record)
                    if state == "delivery_unknown":
                        store.mutate_batch(batch_id, lambda b: b.update({"status": "paused", "updatedAt": utc_now()}))
                        break
                    if record != ready[-1]:
                        time.sleep(1.0)
            finally:
                try:
                    smtp.quit()
                except Exception:
                    pass
            def finish_campaign(current):
                if current.get("status") != "sending":
                    return
                statuses = [item.get("status") for item in current.get("records", [])]
                current["status"] = "sent" if statuses and all(status in {"sent", "excluded"} for status in statuses) else "partially_sent" if any(status == "sent" for status in statuses) else "approved"
                current["updatedAt"] = utc_now()
            batch = store.mutate_batch(batch_id, finish_campaign)
            self._json(200, {"batch": batch})
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            log.warning("batch send failed error_type=%s", type(exc).__name__)
            self._json(502, {"error": f"Batch delivery failed before or during sending ({type(exc).__name__}); inspect saved recipient states. Unknown outcomes are never automatically retried."})

    def _save_review(self) -> None:
        try:
            payload = self._read_json()
            if not isinstance(payload, dict):
                raise pipeline.InputError("Review request must be an object.")
            run_id = pipeline.clean_text(payload.get("id", ""), 80)
            action = pipeline.clean_text(payload.get("action", ""), 20)
            reason = pipeline.clean_text(payload.get("reason", ""), 300)
            subject = pipeline.clean_text(payload.get("subject", ""), 240)
            body = payload.get("body", "")
            if not isinstance(body, str):
                raise pipeline.InputError("Draft body must be text.")
            body = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", body.replace("\r", ""))).strip()[:5000]
            duration = payload.get("reviewDurationSeconds", 0)
            if not isinstance(duration, int):
                raise pipeline.InputError("Review duration must be an integer.")
            feedback = {}
            for key in ("toneFit", "brandFit"):
                value = payload.get(key)
                if value not in (None, ""):
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        raise pipeline.InputError(f"{key} must be rated from 1 to 5.")
                    if not 1 <= value <= 5:
                        raise pipeline.InputError(f"{key} must be rated from 1 to 5.")
                    feedback[key] = value
            if action not in {"approve", "edit", "reject"}:
                raise pipeline.InputError("Review action must be approve, edit, or reject.")
            if action == "reject" and not reason:
                raise pipeline.InputError("Choose a rejection reason so the feedback is useful.")
            run = store.update_review(run_id, action, subject, body, reason, duration, feedback, payload.get("_reviewerEmail"))
            if run is None:
                self._json(404, {"error": "Run not found."})
                return
            if payload.get("styleRationale") is not None:
                run.setdefault("stylePlan", {})["rationale"] = pipeline.clean_text(payload.get("styleRationale", ""), 700)
                run["stylePlan"]["rationaleSource"] = "operator-edited"
                run.setdefault("inputSnapshot", {})["styleRationale"] = run["stylePlan"]["rationale"]
                store.save_run(run)
            self._json(200, {"run": run})
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})

    def _revise_run(self) -> None:
        try:
            payload = self._read_json()
            if not isinstance(payload, dict):
                raise pipeline.InputError("Revision request must be an object.")
            run_id = pipeline.clean_text(payload.get("id", ""), 80)
            instruction = pipeline.clean_text(payload.get("instruction", ""), 500)
            if not run_id or not instruction:
                raise pipeline.InputError("Run ID and revision instruction are required.")
            run = store.get_run(run_id)
            if run is None:
                self._json(404, {"error": "Run not found."})
                return
            if not run.get("draft") or not run["draft"].get("body"):
                self._json(409, {"error": "This run does not have a revisable draft."})
                return
            previous_draft = dict(run["draft"])
            if "subject" in payload:
                if not isinstance(payload["subject"], str):
                    raise pipeline.InputError("Draft subject must be text.")
                previous_draft["subject"] = pipeline.clean_text(payload["subject"], 240)
            if "body" in payload:
                if not isinstance(payload["body"], str):
                    raise pipeline.InputError("Draft body must be text.")
                previous_draft["body"] = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", payload["body"].replace("\r", ""))).strip()[:5000]
            if not previous_draft.get("body"):
                raise pipeline.InputError("Draft body cannot be empty before revision.")
            evidence = list(run.get("evidence", []))
            selected = next((x for x in run.get("signals", []) if x.get("selected")), None)
            if selected:
                evidence.append({"id": selected.get("evidenceId", "E1"), "kind": "public_article", "title": selected.get("title"), "url": selected.get("canonicalUrl") or selected.get("resolvedUrl") or selected.get("originalUrl"), "text": selected.get("excerpt", ""), "verified": bool(selected.get("dateVerified"))})
            data = run.get("inputSnapshot", {})
            style_plan = dict(run.get("stylePlan") or pipeline.build_style_plan(data))
            rationale = payload.get("styleRationale")
            if rationale is not None:
                style_plan["rationale"] = pipeline.clean_text(rationale, 700)
                style_plan["rationaleSource"] = "operator-edited"
            revised = pipeline.revise_email(data, previous_draft, evidence, instruction, style_plan)
            run.setdefault("revisionHistory", []).append({"at": utc_now(), "instruction": instruction, "previousDraft": previous_draft, "previousStylePlan": run.get("stylePlan")})
            run["revisionHistory"] = run["revisionHistory"][-20:]
            run["draft"] = revised
            run["stylePlan"] = style_plan
            run["inputSnapshot"]["styleRationale"] = style_plan["rationale"]
            run["review"] = None
            run["status"] = "Revised · pending review"
            run["warnings"] = [x for x in run.get("warnings", []) if x.get("type") != "revision"]
            store.save_run(run)
            self._json(200, {"run": run})
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})
        except RuntimeError as exc:
            self._json(503, {"error": str(exc)})
        except Exception as exc:
            log.exception("draft revision failed")
            data = locals().get("data", {})
            route = data.get("modelRoute", "quality") if isinstance(data, dict) else "quality"
            config = pipeline.model_config(route)
            detail = pipeline._model_error_detail(exc, config.get("key", ""))
            self._json(502, {"error": f"Revision failed ({detail}); your current draft is unchanged."})

    def _save_profile(self) -> None:
        try:
            profile = pipeline.validate_profile(self._read_json())
            saved = store.save_profile(profile)
            self._json(200, {"profile": saved, "profiles": store.list_profiles()})
        except pipeline.InputError as exc:
            self._json(400, {"error": str(exc)})


def main() -> None:
    store.recover_interrupted_batches()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log.info("SignalDesk listening on http://127.0.0.1:%s", PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("SignalDesk stopped")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
