# Deploy SignalDesk with GitHub and Vercel

SignalDesk can deploy from a GitHub repository. A commit pushed to the production branch triggers a new Vercel deployment; pull requests and other branches can create Preview deployments. The Vercel app entry point is `vercel_app.py`, which adapts the existing request handlers to FastAPI/ASGI while `python server.py` remains the local development path.

## 1. Prepare a clean GitHub repository

Create a repository containing the contents of this `signaldesk` directory. Keep API keys, `.env` files, local `data/*.json`, and `work/` out of Git. `.gitignore` covers those paths. Do not push prospect records, batch recipients, or reviewer history from a real account.

From PowerShell, if this folder is not already part of a Git repository:

```powershell
cd C:\path\to\signaldesk
git init -b main
git add .
git status
git commit -m "Prepare SignalDesk for deployment"
git remote add origin https://github.com/YOUR-ACCOUNT/signaldesk.git
git push -u origin main
```

Review `git status` before committing. It should not list `.env` files or JSON data under `data/`.

## 2. Create the Vercel project from GitHub

1. In Vercel, choose **Add New → Project** and import the GitHub repository.
2. If the repository contains only SignalDesk files, leave **Root Directory** as `.`. If SignalDesk is inside a larger repository, set the root to its `signaldesk` subfolder.
3. Let Vercel detect the Python project from `pyproject.toml`; it reads the `vercel_app:app` entry point and installs the listed dependencies.
4. Add environment variables before using the Preview deployment. Vercel applies environment variable changes only to later deployments, so redeploy after changing them.

## 3. Configure durable storage

Add a Postgres database using Vercel Marketplace (for example, Neon or Supabase) and expose its connection string to the project as `DATABASE_URL` or `POSTGRES_URL`. SignalDesk creates its JSONB document table on first use. Local JSON records are not migrated automatically; use a new empty database for a demo or plan a reviewed migration for records you actually need.

The deployment intentionally fails closed for data operations if it detects Vercel without a database URL. Vercel Function files are not durable storage.

## 4. Configure approved reviewer sign-in

Create a **Web application** OAuth client in Google Cloud Console. Add the deployed Vercel origin (for example, `https://your-project.vercel.app`) to **Authorized JavaScript origins**. This Google Identity Services flow does not use an OAuth redirect URI.

Add these Vercel environment variables:

| Variable | Value |
| --- | --- |
| `SIGNALDESK_GOOGLE_CLIENT_ID` | Google OAuth Web client ID |
| `SIGNALDESK_REVIEWER_EMAILS` | Comma-separated allowlist of reviewer Google account emails |
| `SIGNALDESK_SESSION_SECRET` | Random secret with at least 32 bytes |
| `SIGNALDESK_AUTH_REQUIRED` | `true` |

Generate a session secret locally with `python -c "import secrets; print(secrets.token_urlsafe(48))"`, then enter the result directly in Vercel Project Settings → Environment Variables. Don’t commit or paste it into the code. The Google sign-in token is verified server-side; only verified emails on the allowlist receive an eight-hour, HTTP-only, secure session cookie. Local `python server.py` remains unauthenticated for local use.

Set these variables for **Preview** while you verify the deployment, then add them to **Production**. The Preview URL’s origin must also be included in Google’s allowed JavaScript origins if reviewers sign in there.

## 5. Configure drafting and research providers

Add model keys using Vercel environment variables, not source files. To keep quality and economy routing distinct, configure both routes explicitly. Local development defaults to Ollama when no cloud key is present; Vercel never defaults to a localhost Ollama server. Add a remote provider key before expecting model-generated drafts. For example:

```text
SIGNALDESK_QUALITY_PROVIDER=deepseek
SIGNALDESK_QUALITY_MODEL=deepseek-flash
SIGNALDESK_QUALITY_API_KEY=<your quality-route key>
SIGNALDESK_ECONOMY_PROVIDER=openrouter
SIGNALDESK_ECONOMY_MODEL=<a model you have verified>
SIGNALDESK_ECONOMY_API_KEY=<your economy-route key>
```

Use the exact model IDs and provider names supported by the chosen service. Add `TAVILY_API_KEY` or `BRAVE_SEARCH_API_KEY` only if profile discovery is needed. Configure the two routes separately and confirm `/api/status` reports the intended models; setting only a shared key/model may cause both routes to use the same model.

## 6. Deploy a Preview, then Production

Importing the repository creates the initial Preview deployment. Open its Vercel URL and verify:

1. An unapproved Google account is denied and an allowlisted account can sign in.
2. `/api/status` reports the intended provider routes and batch sending is not configured unless you explicitly set it up.
3. A synthetic one-to-one run and a small synthetic CSV batch can be created, edited, and reviewed.
4. Saved runs and opt-outs remain after a new deployment.
5. No email is sent during drafting; batch delivery remains disabled until SMTP/TLS is deliberately configured and validated.

After Preview checks pass, use Vercel’s **Promote to Production** action or merge/push to the configured production branch. Vercel will deploy again automatically on later pushes.

The Python function has a 300-second maximum on Vercel Hobby. Batch drafting is concurrent in groups of three and has provider retries, so start with a few synthetic contacts and watch function logs before trying the 20-contact limit. Longer campaign jobs should move to a durable background queue. Vercel Hobby is intended for personal projects; check its current usage and plan terms before using it for a business deployment.

## Relevant settings

- `DATABASE_URL` or `POSTGRES_URL` — durable Postgres storage (required on Vercel).
- `SIGNALDESK_GOOGLE_CLIENT_ID`, `SIGNALDESK_REVIEWER_EMAILS`, `SIGNALDESK_SESSION_SECRET` — approved reviewer sign-in (required when auth is on).
- `SIGNALDESK_QUALITY_*`, `SIGNALDESK_ECONOMY_*` — separate model routes.
- `TAVILY_API_KEY`, `BRAVE_SEARCH_API_KEY` — optional profile discovery.
- `SIGNALDESK_SMTP_HOST`, `SIGNALDESK_SMTP_PORT`, `SIGNALDESK_SMTP_USERNAME`, `SIGNALDESK_SMTP_PASSWORD`, `SIGNALDESK_SMTP_FROM` — optional batch delivery. Leave unset for a review-only demo.
