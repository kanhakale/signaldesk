# Product direction: a guarded email workbench

Research snapshot: 1 December 2026. Model prices change; check the linked provider pages again before a deployment decision.

## Product goal

Support both high-touch one-to-one messages and small, reviewed outreach campaigns with a consistent contract:

1. Choose the email job: research-backed outreach, inbound reply, follow-up, meeting recap, customer update, or apology/resolution.
2. Bring the relevant material: an inbound message or notes pasted by the operator, up to three selected HTTPS sources, and for cold outreach the bounded company/news research already in SignalDesk.
3. Generate under one output contract: subject, body, stated objective, source/user-provided facts, inference labels, and claim-to-evidence IDs. The type-specific templates set structure and tone boundaries; the model fills only supported content.
4. Let a reviewer edit in place or write a plain-language revision instruction. Keep each prior draft and instruction so the operator can see what changed.
5. Record approve/edit/reject and review effort. One-to-one approval opens prefilled Gmail compose; the reviewer checks and sends there.
6. For batch campaigns, import a CSV segment (up to 20), generate per-recipient drafts under a shared campaign brief, inspect/edit/approve or exclude each record, then type the campaign name and confirm a separate send action. Delivery uses configured SMTP over TLS and records a status per recipient.

This keeps the send decision with the human and makes review shorter: the reviewer sees the source material, the draft, and which statements depend on which facts in one workbench.

### One-to-one and campaign modes

One-to-one uses the quality model route for high-touch work and keeps the Gmail handoff. Campaign mode takes a CSV with `name,email` and optional `company,role,need,location,context,do_not_contact`, plus one shared brief and voice. The operator-selected row context is the only recipient-specific personalization source in batch mode; no per-person web research is performed. Duplicate or invalid addresses are rejected, marked do-not-contact rows are excluded, and the send cap is 20 recipients per batch. Every generated message can be edited and must be approved or excluded before send. Approved messages can also be exported to CSV.

Campaign sending is disabled until SMTP host/port/credentials are configured. Sending requires an exact campaign-name confirmation and a second confirmation, transmits one message per second, persists outcomes, and does not retry sent records. A retry is available for recorded failures. The campaign footer must use a real, monitored preference/unsubscribe path. This prototype does not process unsubscribe replies or maintain a global suppression list, so the operator must keep uploaded lists current. SMTP acceptance is not proof of inbox delivery. Keep the local server bound to localhost and configure provider/domain authentication and sending limits before real use.

### Brand voice, audience fit, and reviewer control

The operator sets a reusable profile before drafting: brand voice, audience label, role, needs/situation, optional location, optional broad age segment, and four 1–5 style axes (formality, playfulness, warmth, concision). The app writes a rationale from those supplied inputs and shows it before drafting. The reviewer can edit the rationale after generation and request a new version; the app preserves the previous copy, rationale, and revision instruction for comparison. Reviewer tone-fit and brand-fit ratings are saved with the review event and summarized across runs.

Treat audience attributes as explicit context, not individual-level inference. Age is blank by default, restricted to broad adult segments, and only passed along when the operator selects it. Never infer a person's age or preferences from their name, location, role, or other proxies. The operator should describe relevant needs and choose the voice axes; age alone should not be treated as a reason to stereotype or change the message. Reviewer ratings are currently captured for analysis and do not automatically train or silently change future drafts.

## Model research and selection

Compare the cost of ordinary short text calls rather than selecting by brand. The indicative estimate below assumes 5,000 input tokens and 500 output tokens per run, excludes search/fetch fees, and uses public list rates.

| Candidate | Current listed text price per million input/output tokens | Approx. model cost per 5k/500-token run | Fit |
|---|---:|---:|---|
| DeepSeek V4.1 Flash API (`deepseek-flash`) | Peak $0.30 / $1.20; off-peak $0.15 / $0.60 | $0.0021 peak; $0.00105 off-peak | Recommended low-cost benchmark candidate. Its current docs list JSON output, tool calls, and Responses API support. |
| OpenAI GPT-6.2 Sol | Standard $2 / $10 | $0.015 | Strong reference/fallback candidate; materially higher token cost for this routine drafting task. |
| Gemini 3.6 Flash | $0.75 / $3.75 through 31 Dec 2026; listed to double on 1 Jan 2027 | $0.005625 at the current rate | A useful alternate provider to benchmark; its current price is time-limited. |

For this prototype, use **DeepSeek Flash as the default configured model**, but keep the provider endpoint and model name configurable. This task is short, structured, and tolerant of a local template fallback; the primary goal is fast, inexpensive JSON that obeys the contract. Do not describe it as “best” until it wins a blind evaluation on the team's email scenarios. The current API page documents a Responses endpoint and JSON output; the adapter uses those capabilities. Price can change, and provider latency/quality has not been benchmarked with this account.

For zero model API spend during local development, the adapter also supports **Ollama local inference** using its OpenAI-compatible Chat Completions endpoint and JSON mode. Set `SIGNALDESK_QUALITY_PROVIDER=ollama` and/or `SIGNALDESK_ECONOMY_PROVIDER=ollama`; each route can specify its own local base URL and model. Ollama requires a local model download and uses local CPU/GPU/RAM. Network research still needs internet access, and template fallback remains available. See [Ollama API compatibility](https://docs.ollama.com/api/openai-compatibility) and [structured outputs](https://docs.ollama.com/capabilities/structured-outputs).

Provider-neutral settings:

```powershell
$env:DEEPSEEK_API_KEY = "your-key"
$env:SIGNALDESK_MODEL = "deepseek-flash"
python server.py
```

For a compatible endpoint, set `SIGNALDESK_API_BASE` and `SIGNALDESK_API_KEY`. The existing OpenAI path remains available through `OPENAI_API_KEY`; its model defaults to `gpt-6.2-sol`, and `SIGNALDESK_MODEL` can override it. A configured key is not proof of model availability: request failures are surfaced and the local template remains available. Do not pass confidential inbox material to an external model until the provider's data terms and the user's organization policy have been reviewed.

The adapter supports separate quality and economy routes, each with provider, model, base URL, and key settings. One-to-one drafts choose quality; batch drafts choose economy. Explicit route credentials/model take precedence over common settings; with no cloud credential the route uses local Ollama. The provider adapter currently covers OpenAI Responses, OpenAI-compatible Responses, OpenAI-compatible Chat Completions, Gemini native `generateContent`, Gemini OpenAI-compatible Chat Completions, Anthropic Messages, and Ollama Chat Completions. A provider ID selects its wire format and header scheme; a generic `responses` or `chat` setting supports other compatible endpoints. The adapter normalizes text and token metadata, while downstream schema/evidence validation remains provider-independent. Route labels express the operator's intent; quality, speed, and price still need to be benchmarked on the same scenarios.

### Cost control

- Use deterministic rules for simple field checks, date/source checks, risk exclusions, and claim-ID validation. These do not need tokens.
- Send at most the selected signal/shortlist, three chosen URLs, and bounded pasted context to the model; never send a whole mailbox.
- Route high-touch one-to-one drafts to the configured quality model and high-volume batch drafts to the configured economy model. Limit each batch to 20 drafts, cap context and outputs, and avoid unnecessary per-recipient research calls.
- Log model name, latency, input/output token usage, and failure/fallback. Add a budget alert before a multi-user deployment.
- Keep a local template when no key is configured, so the app still works and has a predictable zero-model-cost path.

## Consistent output and guardrails

Every draft uses the same structural contract: `subject`, `body`, `grounding`, `claims[]`. The email type selects a bounded structure (for example, reply, recap, follow-up, customer update, or apology/resolution). The model receives separate fields for recipient, objective, tone, operator guidance, evidence, and email type rather than one mixed prompt blob.

Hard constraints stay in deterministic code: field validation, recipient syntax, safe HTTPS fetches, evidence ID membership, required source references, output size, and cold-outreach safety rules. Source text is treated as untrusted data. The model can propose language; it cannot initiate delivery. A batch send is performed only by the separate SMTP route after explicit reviewer confirmation. A source-backed statement is marked separately from user-supplied content and an inference. A human checks meaning and appropriateness.

## Source connector strategy

The current implementation has four input paths:

- **Public news discovery adapters:** bounded Google News RSS and Bing News RSS searches, plus one GDELT DOC article-list search on the top query. Remaining query variants are split across Google and Bing. Each finding records its discovery index; identical headlines from the same publisher merge their index provenance instead of becoming false corroboration. GDELT's observed time is not treated as a publication date; its result remains ineligible until a publisher page supplies a usable date.
- **Publisher evidence:** shortlisted articles are fetched from their publisher URL with the existing HTTPS/SSRF checks; publisher, page date when present, excerpt, retrieval date, and canonical URL are retained. Search engines discover leads; they are not treated as the source of truth.
- **Company primary sources:** reviewers can provide up to three HTTPS newsroom, company blog, filing, interview, or public repository links. Greenhouse and Lever hosted board links use their public postings APIs; active roles are shown as current at retrieval time rather than given a guessed publication date. The board identifier must match part of the supplied company name before it can qualify. Generic company careers pages still use safe page extraction.
- **Operator-selected URL adapter:** up to three HTTPS pages, fetched through SSRF-safe redirects and parsed for main text; failures show in the review panel. Public SEC filings are accepted when a reviewer selects a specific filing; issuer-name searches are not automated because names can collide. LinkedIn is never authenticated to or scraped; reviewers can add an accessible public link or paste a permitted excerpt.
- **Operator-provided content adapter:** paste the relevant inbound email, thread excerpt, meeting notes, or approved business facts. No inbox search or entire-thread import is done.

Keep adapters behind one evidence shape (`id`, `kind`, `title`, `url`, `text`, `verified`, `error`) so another source—CRM, calendar, company newsroom, or a Gmail add-on—can be included without changing the drafting contract. Each source should be explicit and user-selected, with provenance and a failure message. News-index coverage differs by geography and publisher, but overlapping indexes still often return the same article; corroboration is counted by distinct publishers, not by the number of search engines that found it.

Greenhouse's public Job Board API is intended for public job posts; Lever's Postings API returns published postings. Ashby's documented `jobPosting.list` endpoint requires `jobsRead` credentials and by default includes unlisted postings, so this prototype does not call it without credentials or an explicit listed-only design. Direct operator-provided Ashby URLs remain best-effort page evidence. See the vendor docs: [Greenhouse API overview](https://support.greenhouse.io/hc/en-us/articles/10568627186203-Greenhouse-API-overview), [Lever Postings API](https://github.com/lever/postings-api), and [Ashby jobPosting.list](https://developers.ashbyhq.com/reference/jobpostinglist).

## Gmail delivery and inbound path

The one-to-one flow is input/paste or URL → draft/revision → human approval → **open prefilled Gmail compose** → human checks and sends. The batch flow is CSV + campaign brief → individual drafts → individual approval/exclusion → exact-name and second confirmation → configured SMTP send with per-recipient status. The local app does not authenticate to Gmail or read inboxes; the operator pastes the chosen inbound message.

For a direct Gmail connector later, prefer a Gmail add-on that acts only when the user invokes it on a selected message/compose. Google lists `gmail.addons.current.action.compose` as a non-sensitive scope for managing drafts/sending when the add-on is interacted with. A separate local web app using the Gmail API can create and send drafts, but `gmail.compose` is classified restricted and `gmail.send` sensitive; Google documents OAuth verification and security assessment conditions. Request the narrowest scope, create a Gmail draft first, show it to the reviewer, and send only after a second explicit confirmation. Never ask for broad `mail.google.com` access when sending from a draft is sufficient.

## Evaluation plan

The offline fixture set now has 36 synthetic cold-outreach signals, including strong offers, irrelevant/no-trigger news, weak evidence, stale dates, conflicts, speculation, sensitive coverage, and incorrect entities. It compares the reconstructed keyword baseline with deterministic eligibility and reports evidence/role/problem/timing/entity dimension averages. Those numbers are a rule regression check, not proof of real-world relevance or generated draft quality.

The paired route harness (`evaluation/compare_routes.py`) runs identical email briefs through configured quality and economy routes and captures model/provider, latency, token use, optional estimated cost, drafts, and fields for reviewer ratings. Human review should score evidence grounding, personalization, offer relevance, factual accuracy, intent preservation, tone, clarity, completeness, edit distance, review time, acceptance/rejection, and send readiness. Report cost per acceptable draft only after those ratings exist. Compare one-to-one and batch cohorts separately; the batch feedback summary records reviewed recipients, approval/exclusion, edit counts and review time. No human-rated route comparison is claimed until the harness output has been reviewed.

## Implementation notes and limitations

- `pipeline.py` owns source retrieval, draft contracts, evidence labels, model adapter, and revision validation.
- `server.py` orchestrates run, review, revision, and persistence APIs.
- `store.py` keeps local versions, profiles, campaign batches, and feedback; this is not production multi-user storage.
- `static/app.js` renders the workbench, revision instructions, review controls, and Gmail compose handoff.
- Gmail authentication/inbox reading, provider-originated unsubscribe ingestion, bounce handling, and production campaign analytics remain follow-up work. A local suppression registry, duplicate exclusion, safe retry states, SMTP/TLS preflight, per-recipient escalation, and pause/resume/cancel controls are implemented. SMTP batch sending is available when configured and should be tested only with designated test recipients first.
- Delivery states distinguish definite failure from `delivery_unknown`; a crash or ambiguous SMTP error requires mailbox/provider verification before retry. Stable message IDs and persisted pre-send attempts reduce duplicates, but SMTP cannot guarantee exactly-once delivery across arbitrary provider/network failures.
- Route telemetry includes model/provider, latency, returned token counts, fallback reason, and estimated cost only if per-route rates are configured. Cost estimates should be checked against the provider's current billing and cached-input rules before production use.
- No real provider benchmark or human-rated draft quality claim exists yet; synthetic rule-evaluation numbers are reported separately in `evaluation/results.json`.

## Primary sources

- [DeepSeek API models and pricing](https://api-docs.deepseek.com/quick_start/pricing/)
- [DeepSeek Responses API](https://api-docs.deepseek.com/api/create-response/)
- [DeepSeek JSON Output](https://api-docs.deepseek.com/guides/json_mode/)
- [OpenAI API pricing](https://developers.openai.com/api/docs/pricing)
- [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing)
- [Gmail API create and send drafts](https://developers.google.com/workspace/gmail/api/guides/drafts)
- [Gmail API scopes and OAuth requirements](https://developers.google.com/workspace/gmail/api/auth/scopes)
- [GDELT DOC 2.0 API article-list mode](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/)
- [Bing News RSS announcement](https://blogs.bing.com/search/April-2008/News-Search-%E2%80%93-now-with-RSS)
- [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)
- [OpenRouter Responses API](https://openrouter.ai/docs/api/api-reference/responses/create-a-response)
- [Groq Responses API](https://console.groq.com/docs/responses-api)
- [Google Gemini API](https://ai.google.dev/gemini-api/docs)
- [Anthropic Messages API](https://docs.anthropic.com/en/api/messages)
- [Ollama OpenAI API compatibility](https://docs.ollama.com/api/openai-compatibility)
