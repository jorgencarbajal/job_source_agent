# Job Source Agent

## Goal

The goal is to give the agent a LinkedIn job posting and have it find the company's own job board. For example `linkedin.com/jobs/view/4456337928/` → Honeywell → honeywell.com → `careers.honeywell.com/en/sites/Honeywell/jobs`. It takes about 20 seconds and shows its reasoning at every step.

It works in two stages. Stage 1 figures out who the company is. A LinkedIn job page names the employer but not their website, so we make two API calls (ScrapingDog): one for the posting, one for the company profile. Stage 2 opens the company website in a real browser, looks at every link, picks the one heading toward jobs, and repeats until it finds the listings (up to 5 hops).

We tried guessing the URL first (e.g. `jobs.ashbyhq.com/{company}`) but only 1 of 20 real companies were on a guessable URL. Most use Oracle HCM, Workday, iCIMS, etc. where the URL can't be worked out from the company name. So the approach is browser-first, no guessing.

The hard part is knowing when to stop. Each page gets scored on 8 signals in two tiers:
- Tier 1 (carries the score): are there actual job rows? (job counts like "204 open positions", links to single postings, job titles, "City, ST" locations)
- Tier 2 (worth little): does the page look like a careers page? (keywords in the title/URL, known job board host)

The split matters because a careers landing page with no jobs on it (like AMETEK's) scores full marks on Tier 2 and zero on Tier 1. The weights were measured with `benchmark/calibrate.py`, not guessed.

Stack: Python 3.12, uv, Playwright, FastAPI, Claude Haiku 4.5, ScrapingDog. Self-hosted behind a Cloudflare Tunnel.

## Structure

We use `uv` to manage the project.

**src/job_source_agent:** is where all the magic lives.
- `linkedin.py`: stage 1, job URL → company + website (the only paid code)
- `browser.py`: renders a page and pulls every link (Playwright)
- `arrival.py`: decides if a page is a job listings page (owns the signals)
- `llm.py`: ranks links, then Haiku picks one (the only LLM call)
- `navigator.py`: the hop loop, decides when to stop and what to keep
- `pipeline.py`: stage 1 + stage 2
- `api.py`: the demo
- `config.py`: every tunable setting in one place
- `models.py`: what gets passed between stages

**benchmark:** is a folder for measuring the agent against 20 companies walked by hand (`ground_truth.csv`).

**docs:** `project_sequence.md` explains what every file does and why.

## Pipeline (how to run)

1. `uv sync` to sync the dependencies.

2. `uv run playwright install chrome` installs real Chrome. Bundled Chromium gets blocked by some sites (CarMax returns 403 to Chromium and 200 to Chrome).

3. `cp .env.example .env` and add your API keys.

4. `uv run uvicorn job_source_agent.api:app` runs the demo. Don't use `--reload` on Windows, it breaks Playwright. Open http://127.0.0.1:8000 and paste up to 10 LinkedIn job URLs.
- The public demo costs real money per lookup, so it's guarded by `DEMO_ACCESS_KEY` (leave blank locally to turn the gate off). `DEMO_DAILY_CREDITS` caps daily spending and `NTFY_TOPIC` sends one phone notification when the cap is hit.

5. `uv run python -m job_source_agent.pipeline <linkedin job url>` runs one URL end to end without the demo.

## Additional files (helpers, not crucial to pipeline)

- Free tools (no credits) for seeing inside the agent:
   - `uv run python -m job_source_agent.browser <url>`: what links a page has
   - `uv run python -m job_source_agent.arrival <url>`: is this a job board?
   - `uv run python -m job_source_agent.llm <url>`: how links are ranked
   - `uv run python -m job_source_agent.navigator <company site>`: the full walk, hop by hop

- `uv run python benchmark/run.py` scores the agent on the 20 companies (free).

- `uv run python benchmark/calibrate.py` shows how well each signal separates job boards from non-job boards.

- `benchmark/dump_pages.py` caches 40 rendered pages for offline work.

## Results

On the 20 development companies: 16/20 exact URL match, 18/20 verified correct, 0 navigation failures. Median 3 hops and 20 seconds per company. Honeywell and Realm Alliance were correct but on a different URL than the one recorded. CarMax and Reyes stopped one hop short of the full board. Every threshold was tuned on these 20, so the real rate needs to come from a fresh set.

Running 2 browsers at once scored better and finished faster than 4 (16/20 in 423s vs 14/20 in 584s), because pages got snapshotted half-loaded when resources were tight.

## Known issues / next steps

- Job aggregators (LinkedIn, Indeed, Glassdoor) aren't blocked yet, so the agent can end up on the company's LinkedIn page. Fix is a list of aggregator hosts to penalize and refuse as a final answer. This is the first thing to fix.
- CarMax and Reyes stop one hop short. Add a tiebreaker based on job count when two pages both pass.
- Speed is limited by the browser, not the model. Stop early on known job board hosts, cache companies already resolved, and raise concurrency on better hardware.
- Run the benchmark with "always take the top-ranked link" to measure what the LLM actually adds.
- Use leave-one-out on the 20 companies to check whether the thresholds hold up.
- Save the intermediate pages from each run as negatives (pages that weren't the answer).
- Add an `also_accept` column to the ground truth so verified equivalent URLs count as matches.
- The daily budget lives in memory and resets on restart. Needs a shared store and a queue for anything beyond one machine.
- Scoring system needs to change.

Part 2 of the Jobnova AI Engineer take-home.
