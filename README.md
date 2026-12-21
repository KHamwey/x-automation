# x-automation

CLI tools for your X account: bulk delete, emoji-targeted delete, and approve-first posting from RSS/Grok/Cursor drafts. LinkedIn is separate: industry posts are generated and published on a schedule with no approval step.

Requires [X Developer Console](https://console.x.com) credits + OAuth app. X Premium does not include API access.

## Setup

```bash
cd x-automation
python3 -m venv .venv && source .venv/bin/activate
python -m pip install --upgrade pip && python -m pip install -e ".[dev]"

cp .env.example .env          # CLIENT_ID, CLIENT_SECRET, REDIRECT_URI
python -m x_automation.cli auth
```

Run all commands from this directory. Python 3.10 or newer.

Tests (no network, no credits):

```bash
python -m pytest -q
```

## Delete

Dry-run by default. Pass `--execute` to actually delete.

```bash
python -m x_automation.cli delete-all                    # preview all
python -m x_automation.cli delete-all --execute          # type DELETE ALL
python -m x_automation.cli delete-all --execute --resume # after interruption

cp tags.json.example data/tags.json
python -m x_automation.cli delete --emoji "🏗" --execute
python -m x_automation.cli delete --tag manufacturing --execute
```

Posts must contain the emoji in their text to match. Progress saved to `data/checkpoint.json`.

## Drafts (RSS + Grok + Cursor)

Manual posting waits until you approve. `drafts autopost` skips that and posts on its own. The global cap is **3 posts per category per UTC day** (`DRAFTS_DAILY_CAP` in `.env`, otherwise `defaults.daily_publish_cap` in `feeds.yaml`). A category publishes a different number when it sets `daily_publish_cap`, or when it is listed under `defaults.category_caps`. The category key wins over the map, and either one wins over the global cap. Categories without an override stay on the global cap. A cap of 0 pauses a category. The example config mirrors the live setup: `cnc` 9, `comedy`/`ufo`/`drones` 1 each, and `news`/`motocross`/`printing3d` paused at 0.

```yaml
defaults:
  daily_publish_cap: 3
  category_caps:
    cnc: 9
    comedy: 1
    news: 0        # paused
```

`feeds.yaml` is gitignored. An existing local file is left as-is when you pull, so add those keys there (on the category, or under `defaults.category_caps`) for the override to apply. Fetch rotates across categories so the first feed does not starve the rest.

**Drafts per category per run.** Fetch creates at most `defaults.max_drafts_per_category` drafts per category each run. To let one category create more, set `defaults.category_draft_caps` (a map) or `categories.<name>.max_drafts_per_run` (on the category). The category key wins over the map. An explicit value replaces the base budget. `defaults.max_drafts_per_fetch` is still the ceiling for the whole run and is shared by all categories in order, so set it at or above the sum of the budgets you want, or later categories get nothing.

**Skipping capped categories.** Before fetching a category, ingest checks how many posts it can still publish today (UTC day): its daily publish cap, minus posts already published today, minus approved drafts still waiting to publish. If that is zero, for example a category with a cap of 0 or one that already hit its cap, ingest creates no drafts for it and logs `[skip]`. A category's draft budget is also trimmed to that remaining room, so drafts do not pile up as approved-but-unpublished.

```yaml
defaults:
  category_caps:
    cnc: 9
    news: 0
  category_draft_caps:
    cnc: 3
  max_drafts_per_fetch: 12
```

```bash
cp feeds.yaml.example feeds.yaml
cp prompts.yaml.example prompts.yaml
cp tags.json.example data/tags.json
# .env: XAI_API_KEY=... (optional; use --no-grok without xAI)

python -m x_automation.cli drafts fetch              # RSS → Grok → pending
python -m x_automation.cli drafts fetch --no-grok    # RSS only, no xAI

python -m x_automation.cli drafts import-inbox       # from data/inbox/cursor/

python -m x_automation.cli drafts list --status pending
python -m x_automation.cli drafts approve <id>
python -m x_automation.cli drafts reject <id>

python -m x_automation.cli drafts publish            # dry-run
python -m x_automation.cli drafts publish --execute

python -m x_automation.cli drafts autopost --dry-run # fetch + approve, no post
python -m x_automation.cli drafts autopost           # fetch, approve, post

python -m x_automation.cli drafts stats
python -m x_automation.cli drafts analytics          # engagement report per category (billed X reads)
```

Unattended posts run from cron at 8:00, 13:00, and 18:00 America/New_York:

```bash
chmod +x scripts/autopost.sh
# crontab lines:
# CRON_TZ=America/New_York
# 0 8,13,18 * * * /home/wadeflavor/projects/x-automation/scripts/autopost.sh
```

Output is appended to `data/autopost.log`. News headlines become dry, sarcastic lines in a right-leaning voice (`voice: sarcastic_conservative` in `feeds.yaml`); tragic stories are dropped when Grok replies `SKIP`. Comedy uses `sarcastic_comedy` (the same slant when the source is politics or culture). Motocross stays on the race with `sarcastic_sports`. Voice text lives under `voices:` in `prompts.yaml`. Each feed sets `include_url`; a post with a link costs more on the X API than a text-only post. If an older local `prompts.yaml` has no `voices:` section, copy `prompts.yaml.example` over it.

Hashtags and @mentions are optional and come from local config (these files are gitignored, so copy the keys from the examples):

- `topic_hashtags`, `keep_static_hashtags` (0 or 1), `max_topic_hashtags`, and `max_hashtags` on each category in `feeds.yaml`. The draft step asks Grok for one or two story tags (`#FBI`, `#SNL`, `#Supercross`) and can keep the first static tag in `hashtags`. A post ends up with at most 2–3 tags. Without those keys, every static tag is still appended.
- `mentions` and `max_mentions` on each category. The main public figure or organization is @mentioned only after `GET /2/users/search` finds one verified account whose display name matches. Private people, victims, and minors are not tagged. If lookup fails or the match is ambiguous, the post tags nobody. Mentions are placed after the text so the post does not open with `@`.
- `annotations` in `prompts.yaml` (the JSON instructions for that draft step). If the key is missing, no story tags or mention subjects are requested.

Cursor agents: drop JSON in `data/inbox/cursor/` → `import-inbox`. See [docs/CURSOR_AGENTS.md](docs/CURSOR_AGENTS.md).

**Cron health and housekeeping.** `scripts/autopost.sh` needs `.venv` (it no longer falls back to system python) and fails with exit 2 if the venv is missing or broken. After every run it rewrites `data/autopost.status` with one line: `OK`, `FAILED exit=<n>`, `X_CREDITS_EXHAUSTED exit=3` (X answered 402 Payment Required; the run stops at the first 402 and logs `[X-CREDITS]`), or `SETUP_FAILED <reason>`. `data/autopost.log` and `data/linkedin-dispatch.log` rotate at 1 MiB with 5 old copies (`scripts/rotate-log.sh`). Each `drafts autopost` run also expires approved drafts older than `defaults.approved_draft_max_age_hours` (default 24; status `expired`, never posted) and prunes published/rejected/expired drafts older than `defaults.draft_retention_days` (default 60). `data/seen_rss.json` keeps the newest `defaults.seen_rss_max_entries` keys (default 5000). Set any of these to 0 to turn it off.

## LinkedIn autopost

LinkedIn posts go out on their own. There is no approve step. X drafts are unchanged and still require `drafts approve` before `drafts publish --execute`.

The publisher uses LinkedIn's official APIs only:

- OAuth 2.0 authorization-code (3-legged) flow
- scopes `openid profile w_member_social`
- member id from `GET https://api.linkedin.com/v2/userinfo` (`sub`)
- `POST https://api.linkedin.com/rest/posts` with author `urn:li:person:<id>`
- headers `LinkedIn-Version` (current `YYYYMM`, `202611` as of November 2026) and `X-Restli-Protocol-Version: 2.0.0`

Personal access tokens last about 60 days. LinkedIn returns a refresh token only if the app is approved for programmatic refresh. This project uses a refresh token when one is present. Otherwise it stops on expiry or HTTP 401 and the GitHub Actions job fails with `LINKEDIN AUTH FAILURE`.

### Industries

Edit `linkedin_feeds.yaml` (tracked; Actions uses it) and `linkedin_prompts.yaml` (also tracked). `linkedin_feeds.yaml.example` is the same starter; a test checks the two parse to the same settings. Shipped topics:

| Id | Weight | What it posts |
|----|--------|----------------|
| `fedramp` | 3 | FedRAMP authorizations, GovCloud, federal cloud, and the defense / AWS connection when the source supports it |
| `aerospace_defense` | 1 | Aerospace, space, and defense |
| `tech` | 1 | Software and infrastructure |
| `aws_cloud` | 1 | AWS integration and cloud infrastructure, including FedRAMP when the source says so |

Weight 3 on FedRAMP produces this cycle, then it repeats:

`fedramp`, `aerospace_defense`, `fedramp`, `tech`, `fedramp`, `aws_cloud`

About half of posts are FedRAMP. The other three rotate through the remaining slots. Set `enabled: false` or change `weight` to shift that. Prompts are told never to invent an authorization status, impact level, or customer.

Each run publishes at most one post, skips items already in `state/linkedin_posted.json`, and stops at 2 posts per America/New_York day or when the previous post was under 3 hours ago.

### One-time LinkedIn app setup

1. Open [LinkedIn Developer Apps](https://www.linkedin.com/developers/apps) and create an app.
2. On the Products tab, add both:
   - **Share on LinkedIn** (scope `w_member_social`)
   - **Sign In with LinkedIn using OpenID Connect** (scopes `openid` and `profile`)
3. On the Auth tab, add this redirect URL exactly:

   `http://127.0.0.1:8765/callback`

4. Copy the client id and client secret into `.env`:

```bash
cp .env.example .env
# LINKEDIN_CLIENT_ID, LINKEDIN_CLIENT_SECRET, LINKEDIN_REDIRECT_URI
# XAI_API_KEY is also required (Grok writes the post)
```

5. Authorize your member account (this is local and interactive; Actions cannot do it):

```bash
python -m x_automation.cli linkedin auth
```

The browser consent screen must include `openid`, `profile`, and `w_member_social`. The command writes `data/linkedin_token.json` (gitignored) and prints the expiry and whether a refresh token was granted. It does not print the token.

6. Try a post without publishing (this still calls xAI):

```bash
python -m x_automation.cli linkedin autopost --dry-run
python -m x_automation.cli linkedin autopost --dry-run --industry fedramp
```

7. Publish once from your machine if you want to confirm the API before weekday dispatch takes over:

```bash
python -m x_automation.cli linkedin autopost
```

### GitHub secrets

Repository secrets (Settings → Secrets and variables → Actions). Never commit the token file.

| Secret | Required | Value |
|--------|----------|--------|
| `LINKEDIN_TOKEN_JSON` | Yes, to publish | Entire contents of `data/linkedin_token.json` |
| `XAI_API_KEY` | Yes | xAI API key used to write posts |
| `LINKEDIN_CLIENT_ID` | Only if a refresh token was granted | LinkedIn app client id |
| `LINKEDIN_CLIENT_SECRET` | Only if a refresh token was granted | LinkedIn app client secret |

```bash
gh secret set LINKEDIN_TOKEN_JSON < data/linkedin_token.json
gh secret set XAI_API_KEY
gh secret set LINKEDIN_CLIENT_ID
gh secret set LINKEDIN_CLIENT_SECRET
```

`XAI_MODEL` and `XAI_TIMEOUT_SECONDS` are not secrets. The workflow defaults to `grok-4.7` and a 180-second timeout for each Grok call. Set either repository variable to override it. The timeout is shared by LinkedIn post generation and by X draft transforms.

### Schedule

Weekday posts start from cron on kwade, the always-on home machine (the same host that runs `scripts/autopost.sh`). Cron there uses local America/New_York time, so 9:15 AM and 1:30 PM stay on Eastern time through daylight saving. The two runs are 4 hours 15 minutes apart, which clears the 3-hour minimum spacing. The daily cap is still 2 posts per America/New_York day.

`scripts/linkedin-dispatch.sh` only starts the GitHub Actions workflow. The post is still published by Actions, which holds `LINKEDIN_TOKEN_JSON` and `XAI_API_KEY`. `gh` on kwade is already authenticated. Install the crontab for that same user. Cron has no desktop session, so `gh auth status` has to succeed non-interactively (token in `~/.config/gh/hosts.yml`, or `GH_TOKEN` in the crontab). Do not commit the token. The script resolves `owner/repo` from `origin`, passes it with `-R`, appends a timestamped line to `data/linkedin-dispatch.log`, and exits nonzero if `gh` cannot start the workflow. Before each dispatch it also checks how the previous workflow run ended: a failed, cancelled, or timed-out run is logged as `ALERT previous run …` and written to `data/linkedin-dispatch.alert` (removed again after a successful run), so a health check can spot it. The check never blocks the dispatch.

Inside the workflow, timeouts, dropped connections, and HTTP 429/5xx from xAI on a feed fetch or post generation are retried twice (after 5 seconds, then after 15). Publishing is retried only once, and only when LinkedIn cannot have created the post (connect error or HTTP 429), so a retry never double-posts. A read timeout during publish is not retried. Each error line names the step (`[feed]`, `[generate]`, `[publish]`), the exception type, and its message. The log does not print the member URN, because Actions logs on this public repo are readable by anyone.

```bash
chmod +x scripts/linkedin-dispatch.sh
# crontab lines (kwade local time is America/New_York):
# 15 9 * * 1-5 /home/wadeflavor/projects/x-automation/scripts/linkedin-dispatch.sh
# 30 13 * * 1-5 /home/wadeflavor/projects/x-automation/scripts/linkedin-dispatch.sh
```

That runs `gh workflow run linkedin-autopost.yml -f dry_run=false` against this repo.

`.github/workflows/linkedin-autopost.yml` is started with `workflow_dispatch`. GitHub's `schedule` cron is left off: it skipped runs and started others hours late, and a late start falls inside the 3-hour spacing window so the on-time dispatch publishes nothing.

Run it by hand with **Actions → LinkedIn autopost → Run workflow**. Check "Generate a post without publishing" for a dry run. From a shell:

```bash
gh workflow run linkedin-autopost.yml -f dry_run=true
gh workflow run linkedin-autopost.yml -f dry_run=false
```

After a successful publish, the workflow commits `state/linkedin_posted.json` so the next run does not repeat the story. That commit needs permission to push to the default branch. If branch protection blocks the GitHub Actions bot, the post can still go out and the job then fails; fix the ruleset (or allow that bot to update `state/linkedin_posted.json`) so the next run does not post the same item again.

### When the token expires

The Actions log shows a `LINKEDIN AUTH FAILURE` block and the job is marked failed. The failure step also raises a GitHub error annotation.

1. On your machine: `python -m x_automation.cli linkedin auth`
2. Update the secret: `gh secret set LINKEDIN_TOKEN_JSON < data/linkedin_token.json`
3. Re-run the **LinkedIn autopost** workflow.

If the saved token includes `refresh_token` and the client id and secret secrets are set, the workflow refreshes an access token that is expired or inside its last day. The refreshed access token is used for that run. The secret can keep the previous JSON until refresh itself is rejected (refresh tokens are typically a year, and LinkedIn can revoke them). When refresh fails, do the same re-auth steps.

Image posts are optional. Set `attach_images: true` in `linkedin_feeds.yaml` to upload a feed image through the Images API (`initializeUpload`, then the post `content.media.id`). A failed upload still publishes the text.

## Costs (approx)

| Action | Cost |
|--------|------|
| List your posts (owned read) | ~$0.001/post |
| Delete post | ~$0.005–0.010 each |
| Post text-only | ~$0.015 |
| Post with URL | ~$0.20 |
| Grok rewrite | xAI billing (separate) |

## Notes

- `--execute` required for real deletes and posts
- Deletions are irreversible — review `data/inventory-*.json` first
- Rate limits enforced automatically ([docs](https://docs.x.com/x-api/fundamentals/rate-limits))
- Local API testing: [X API Playground](https://github.com/xdevplatform/playground) + `--api-base-url http://localhost:8080`
