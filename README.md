# SignalDesk

SignalDesk is a local PS-3 email workbench for research-backed outreach, inbound replies, follow-ups, meeting recaps, customer updates, and apology/resolution drafts. It uses explicit reference material, evidence-aware templates, human revision/review, and a deliberate Gmail handoff.

It has two outreach modes: one-to-one drafting for high-touch messages, and a recipient-level campaign workflow for CSV segments of up to 20 contacts.

## Run locally

1. Open a terminal in this folder.
2. Run `python server.py` (Python 3.10+; standard library only).
3. Open `http://127.0.0.1:8765`.

## Deploy on Vercel through GitHub

The local app still runs with `python server.py`. For Vercel, this project now has a FastAPI entry point, a Postgres-backed store selected by `DATABASE_URL`/`POSTGRES_URL`, and Google sign-in restricted to an approved reviewer email list. Follow [the Vercel deployment guide](docs/VERCEL_DEPLOY.md) to create the GitHub repository, import it into Vercel, configure PostgreSQL and Google OAuth, set model-provider environment variables, and deploy a Preview before Production. Do not deploy with real contact data until authentication and durable storage are configured.

Cold outreach searches Google News RSS, Bing News RSS, and GDELT DOC. The highest-priority query is checked across all three; the remaining bounded queries are split across Google and Bing. You can also add up to three public URLs, such as a company newsroom post, filing, interview, or public GitHub page. Public Greenhouse and Lever career-board URLs are read through their public postings APIs; current job listings are labeled by retrieval time, not misreported as publication dates. Other email types use pasted inbound mail/notes and optionally up to three specific HTTPS sources. Article retrieval is bounded and blocks unsafe destinations. Review cards identify the index that discovered a result, while publisher pages remain the evidence source. Run history and review data are stored in `data/runs.json` locally; treat it as prospect/email data.

For automatic general public-web/profile discovery in cold outreach, Tavily is the easiest free setup: its current Researcher tier lists 1,000 monthly API credits and does not require a credit card. Set your key in the same PowerShell window before starting the server:

```powershell
$env:TAVILY_API_KEY = "your-tavily-key"
python server.py
```

This lookup sends the supplied prospect name and optional company, role, and location to Tavily. It returns profile candidates as unverified links for reviewer confirmation. The existing Brave Search adapter also remains available using `BRAVE_SEARCH_API_KEY`; to force either provider when both keys exist, set `SIGNALDESK_PROFILE_SEARCH_PROVIDER` to `tavily` or `brave`. See [Tavily pricing](https://www.tavily.com/pricing) and [Brave pricing](https://brave.com/search/api/). Without either key, the app keeps the news-only path and shows that web profile discovery is unavailable. For a completely no-key workflow, use **Search Google for this prospect** and paste a verified result URL into the profile field.

When no cloud API key is configured, SignalDesk now tries a local Ollama model first; deterministic templates are the final fallback if the local model is unavailable or returns invalid output. To use the default local model, install [Ollama](https://ollama.com/download) and download the model once. Ollama serves inference on your computer without per-token charges. The default `qwen3:8b` download is about 5.2 GB, so use a smaller model tag if your hardware is constrained. [Ollama model library](https://ollama.com/library/qwen3)

```powershell
ollama pull qwen3:8b
python server.py
```

Ollama must be running in the background. No API key is needed for its local endpoint. By default, the same `qwen3:8b` model handles quality and economy; you can assign different locally installed models with `SIGNALDESK_QUALITY_MODEL` and `SIGNALDESK_ECONOMY_MODEL`. This has no model-token charge, but uses your computer's resources; web research still requires an internet connection. The local model gets up to two minutes to load on a cold start before it is considered unavailable.

For paid cloud-model routes, DeepSeek Flash is the recommended low-cost benchmark candidate. Configure it in PowerShell:

```powershell
$env:DEEPSEEK_API_KEY = "your-key"
$env:SIGNALDESK_MODEL = "deepseek-flash"
python server.py
```

For compatible endpoints, set `SIGNALDESK_API_BASE` and `SIGNALDESK_API_KEY`. `OPENAI_API_KEY` is also supported and defaults to `gpt-6.2-sol` unless overridden. Only the current task fields and selected evidence are sent. Keys are not persisted. `/api/status` reports configuration, not actual provider availability. Failures are surfaced and use the deterministic template. Read [product direction, model research, and rationale](docs/PRODUCT_DIRECTION.md).

Model routes are configurable. One-to-one drafts use the quality route; batch drafts use the economy route. Set route-specific `SIGNALDESK_QUALITY_PROVIDER`, `SIGNALDESK_QUALITY_MODEL`, `SIGNALDESK_QUALITY_API_BASE`, `SIGNALDESK_QUALITY_API_KEY` and/or the corresponding `SIGNALDESK_ECONOMY_*` variables. Route-specific credentials and models take precedence over common settings. If you omit credentials, the default remains local Ollama.

To use Gemini for both routes, set `GEMINI_API_KEY`; if no other provider or route override is configured, SignalDesk selects Gemini 3.8 Flash. A no-signal fallback is also sent to the configured model, with instructions to use only operator-supplied facts and keep the absent trigger out of the email copy. Google's free-tier terms say submitted prompts and responses may be used to improve its products, so use synthetic prospect data for demos unless that data handling is acceptable. See Google's current [model list](https://ai.google.dev/gemini-api/docs/models) and [pricing / free tier](https://ai.google.dev/gemini-api/docs/pricing).

## Provider and API format adapters

SignalDesk translates provider requests into its own fixed input/output contract. Supported provider names are `openai`, `deepseek`, `openrouter`, `groq`, `gemini`, `gemini-chat`, `anthropic`, `ollama`, `responses`, and `chat`. `openai` and `groq` use the OpenAI Responses format; `deepseek` and `openrouter` use Chat Completions with JSON mode; `gemini` uses Gemini's native `generateContent` API; `gemini-chat` uses Google's OpenAI-compatible Chat Completions endpoint; `anthropic` uses Messages; `ollama` uses its local Chat Completions endpoint. Use `responses` or `chat` with `API_BASE` and `API_KEY` for other compatible services. Model IDs are provider-specific; set a route's `*_MODEL` to the exact ID shown by that provider.

| Provider setting | API format | API base default | Key environment variable |
|---|---|---|---|
| `openai` | Responses | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| `deepseek` | Chat Completions with JSON mode | `https://api.deepseek.com` | `DEEPSEEK_API_KEY` |
| `openrouter` | Chat Completions with JSON mode | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `groq` | Responses | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| `gemini` | Gemini `generateContent` | `https://generativelanguage.googleapis.com/v1beta` | `GEMINI_API_KEY` |
| `gemini-chat` | OpenAI-compatible Chat Completions | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| `anthropic` | Messages | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| `ollama` | Local Chat Completions | `http://127.0.0.1:11434/v1` | None |
| `responses`, `chat` | Generic compatible Responses or Chat Completions | Set `*_API_BASE` | Set `*_API_KEY` |

For OpenRouter, SignalDesk uses the configured model first and sets reasoning effort to `none` for that fixed model during structured drafting. If it returns an HTTP 429 or a provider/server error (5xx), SignalDesk tries the pinned backup `baidu/ernie-5.5-flash-preview:free`. If that provider is also unavailable, it makes a final request to `openrouter/free`, which dynamically selects a free model supporting the request; the actual model is recorded in telemetry. This route uses low reasoning effort so reasoning does not consume the output budget before the draft is returned. Override the pinned backup with `SIGNALDESK_QUALITY_FALLBACK_MODEL` or `SIGNALDESK_ECONOMY_FALLBACK_MODEL`, and the final route with `SIGNALDESK_QUALITY_LAST_RESORT_MODEL` or `SIGNALDESK_ECONOMY_LAST_RESORT_MODEL`. The API status endpoint lists both fallback models. OpenRouter's free endpoints have request caps and providers can independently run out of shared capacity, so the deterministic template remains the final fallback if all model routes fail. Use non-sensitive demo data with free model routes; choose a vetted provider and model for production data.

You can instead put credentials in `SIGNALDESK_QUALITY_API_KEY` or `SIGNALDESK_ECONOMY_API_KEY`; those route-specific values take precedence. Generic `responses` and `chat` adapters use Bearer authentication. Provider-specific auth such as AWS SigV4 or Google Cloud service-account OAuth is not included; those need a dedicated adapter or a compatible gateway.

Example: use OpenAI for one-to-one quality drafts and OpenRouter for batch economy drafts:

```powershell
$env:SIGNALDESK_QUALITY_PROVIDER = "openai"
$env:SIGNALDESK_QUALITY_API_KEY = "your-openai-key"
$env:SIGNALDESK_QUALITY_MODEL = "gpt-6.2-sol"

$env:SIGNALDESK_ECONOMY_PROVIDER = "openrouter"
$env:SIGNALDESK_ECONOMY_API_KEY = "your-openrouter-key"
$env:SIGNALDESK_ECONOMY_MODEL = "google/gemma-4-26b-a4b-it:free"
python server.py
```

Set an `*_API_BASE` only when you need to override the provider's built-in default. Each adapter normalizes text and token usage; SignalDesk still validates JSON fields, evidence IDs, and claims after the response. A provider's API can change or support only some capabilities. A request/parse/validation failure is recorded and falls back to the deterministic template. This is broad protocol support, not a guarantee that every provider or model is plug-and-play.

## Workflow

1. Choose an email job. Cold outreach uses bounded company/news research; other types use pasted inbound mail or meeting notes and up to three explicitly selected HTTPS URLs. News feeds are not general people search: profile discovery can use Tavily or Brave when configured. SignalDesk tries a small set of broader and public-profile-specific queries using the supplied name plus optional company, role, and location. Candidate links and match clues appear in the identity panel; they never count as verified identity or outreach evidence. Check candidates yourself before using personal details. For no-trigger drafts, an operator-supplied company website is fetched separately as account background (not as a recent signal) and shown with provenance; without it, do not imply that the offer is specifically relevant to the company's business.
2. Draft to a fixed contract: subject, body, grounding, and claim references. Separate evidence, user-provided facts, and inference.
3. Edit in place or provide a natural-language revision instruction. Prior versions and revision instructions are retained.
4. For one-to-one work, save edits, approve, or reject with a reason. “Approve & open in Gmail” records approval and opens a prefilled Gmail compose window. The reviewer verifies the recipient and message, then presses Gmail Send. This path does not read the inbox or send automatically.
5. Persist run, revision, and reviewer feedback locally.

Without `TAVILY_API_KEY` or `BRAVE_SEARCH_API_KEY`, SignalDesk continues to use its news indexes and explicitly supplied public profile URL. It does not scrape authenticated social networks or infer private profile details. If search results remain ambiguous, use the Google search button, add the prospect's role, company, location, or a known public profile URL; same-name results are shown as leads for human confirmation.

For a batch campaign, upload a CSV with `name,email` and optional `company,role,need,location,context,do_not_contact,model_route` columns. `model_route=quality` escalates a single high-value recipient; all other contacts default to economy. The global suppression list blocks opt-outs across campaigns. Duplicate contacts across campaigns are excluded. The reviewer edits, approves, or excludes every draft before send. Validate SMTP/TLS first; sending requires the campaign name and a second confirmation. Batch size is capped at 20 and sends are separated by one second. Each recipient has a durable attempt state and stable message identifier. Definite failures may be retried after review. An ambiguous SMTP outcome becomes `delivery_unknown`; the reviewer must check the provider/mailbox and record the outcome before retrying. Pause, resume, and cancel are available while sending.

Before drafting, set the brand voice and audience context (stated needs, role, optional location, and optional broad age segment) and tune formality, playfulness, warmth, and concision. The app shows an editable rationale for these choices before drafting and again in review. A saved audience profile reuses the brand voice and style settings. After drafting, edit the rationale and ask for a style-aware revision; prior versions and their rationale remain visible. Reviewer tone-fit and brand-fit ratings are recorded in the local feedback summary. Age is only included when the operator explicitly selects an audience segment; the app does not infer an individual's age or preferences. Ratings are recorded for analysis and do not silently alter future drafts.

## Design and limits

The code separates retrieval, identity resolution, an explicit outreach decision gate, deterministic screening, model drafting, human review, and persistence. Rules handle input validation, source URL safety, evidence IDs, claim references, suppression, and cold-outreach exclusions. Retrieved pages and pasted content are framed as untrusted evidence, never instructions. The model handles language and may revise wording, but cannot fetch arbitrary tools or bypass hard exclusions. Output validation checks shape and evidence IDs; reviewers see provenance, excerpt, and available publication/retrieval dates. A human still checks meaning and whether a source claim is true.

Model costs and provider rationale are in the product-direction doc. Model calls log route, provider, model, latency, token usage where returned, and cost only when per-route rates are configured (`SIGNALDESK_QUALITY_INPUT_USD_PER_M`, `SIGNALDESK_QUALITY_OUTPUT_USD_PER_M`, and equivalent `ECONOMY` settings). The offline evaluation contains 36 synthetic cold-outreach fixtures and reports deterministic screening dimensions, not production quality. `python evaluation\compare_routes.py` compares a deterministic template, economy, quality, and routed output on identical scenarios when both route keys are configured; it emits reviewer fields for grounding, personalization, offer relevance, quality, editing, and acceptance. No model-quality or cost-per-acceptable-draft result is claimed until a reviewer fills those ratings.

One-to-one Gmail remains a compose handoff. Operators paste the inbound message; the app does not authenticate to Gmail or read the mailbox. Batch SMTP delivery is available only when `SIGNALDESK_SMTP_HOST`, `SIGNALDESK_SMTP_PORT` (`465` or `587`), `SIGNALDESK_SMTP_USERNAME`, `SIGNALDESK_SMTP_PASSWORD`, and optionally `SIGNALDESK_SMTP_FROM` are configured. The suppression registry is not connected to a mailing provider; operators must keep it current. A footer URL is checked for basic form only, not that it is live or correctly processes requests. SMTP acceptance is not proof of inbox delivery. Local JSON storage remains a single-user, unauthenticated prototype. The Vercel entry point defaults to Google sign-in with an approved email allowlist and an HTTP-only session; it requires a Postgres URL and auth environment variables before reviewer access works. The deployment guide describes the required setup and limits. Do not expose the local server directly to the internet.

## Checks

```powershell
python -m unittest discover -s evaluation -p "test_*.py" -v
python evaluation\evaluate.py
python evaluation\compare_routes.py  # requires configured quality and economy API keys; incurs provider cost
node --check static\app.js
```

## Useful files

- `pipeline.py` — retrieval, filtering, model adapter, templates, and revision contract.
- `server.py` — local HTTP/SSE, orchestration, review, and revision routes.
- `store.py` — atomic run, profile, batch, and feedback persistence.
- `static/index.html`, `static/app.js` — reviewer workbench and Gmail handoff.
- `docs/PRODUCT_DIRECTION.md` — workflow, provider research, integration choices, and reasoning.
- `evaluation/` — labeled fixtures, metrics, and regression tests.
