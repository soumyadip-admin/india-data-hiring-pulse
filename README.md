# India Data & Analytics Hiring Pulse

A transparent, automatically refreshed view of a **curated sample** of public India-based data and analytics job postings. The project tracks what selected employer career boards currently publish; it is not a census of all hiring in India and it does not scrape LinkedIn, Indeed, or candidate data.

**Live site:** configure GitHub Pages after pushing this repository.  
**Data checked:** the public board endpoints below were queried during the initial build on 2026-12-04. Availability and open roles change; the daily workflow rechecks them.

## Why this exists

Job seekers often see generic “learn these skills” lists without a clear link to current employer requirements. This project asks a narrower, auditable question: **among the public employer boards we monitor, what skills and role types are appearing in India-based analytics postings?**

The project emphasizes source freshness, reproducible counts, and explicit limitations. A failed source is never reported as zero jobs; its last known-good results are retained and visibly marked stale.

## Current source coverage

The initial source registry contains 11 employer boards across Greenhouse, Lever, and Ashby. Their public job-posting endpoints were independently probed during development. The first filtered snapshot found 27 matching postings across the selected sample (2026-12-04); this is a point-in-time baseline, not a promise of future volume or a market-wide estimate.

| ATS | Employer board | Public board |
| --- | --- | --- |
| Greenhouse | AiDASH | [careers](https://job-boards.greenhouse.io/aidashinc) |
| Greenhouse | Anaplan | [careers](https://job-boards.greenhouse.io/anaplan) |
| Greenhouse | TEGNA India | [careers](https://job-boards.greenhouse.io/tegnaindia) |
| Greenhouse | Capco | [careers](https://boards.greenhouse.io/capco) |
| Greenhouse | Pure Storage | [careers](https://boards.greenhouse.io/purestorage) |
| Greenhouse | AlphaSense India | [careers](https://boards.greenhouse.io/alphasenseindia) |
| Greenhouse | Precision AQ | [careers](https://boards.greenhouse.io/precisionaq) |
| Lever | HighLevel | [careers](https://jobs.lever.co/gohighlevel) |
| Lever | Fam | [careers](https://jobs.lever.co/fampay) |
| Ashby | CertifyOS | [careers](https://jobs.ashbyhq.com/certifyos) |
| Ashby | Niural | [careers](https://jobs.ashbyhq.com/niural) |

The source sample is deliberately curated and biased toward companies with machine-readable public boards. A posting appears only if its title matches the documented analyst-role rules and its location is explicitly India or a recognized Indian city/state. “Remote” without India evidence is not assumed to mean remote-from-India.

## What the app shows

- Current matching openings, searchable by title, employer, skill, city, and role family.
- New observations since the prior successful snapshot and a daily active-posting trend.
- Skill mentions counted once per job, using a transparent vocabulary and alias list.
- Source health, last successful observation, and stale-data warnings.
- Salary only when a source supplies a structured salary value. Missing salary is not estimated.
- Direct links to employer postings and a downloadable normalized CSV.

## Run locally

Requires Python 3.11+; the collector and tests use only the Python standard library.

```bash
python scripts/collect.py
python -m http.server 8000 --directory site
```

Open `http://localhost:8000`. The collector makes one polite request per configured employer board, with bounded concurrency, request timeouts, retries, and a descriptive User-Agent. It stores normalized metadata only; job-description text is processed in memory and not published.

Run tests without network access:

```bash
python -m unittest discover -s tests -v
```

Check the full pipeline against the real public endpoints:

```bash
python scripts/collect.py --check-only
```

## Automation and hosting

`.github/workflows/publish.yml` runs tests, refreshes the sample, commits changed data, and deploys the static site to GitHub Pages. It runs daily and can also be started manually from the Actions tab. GitHub scheduled workflows are best-effort; the UI exposes the last successful refresh and marks sources stale rather than pretending a missed run succeeded.

To enable Pages after pushing: **Repository → Settings → Pages → Build and deployment → Source: GitHub Actions**. The workflow needs repository Actions permissions to read/write contents and deploy Pages. If Render is preferred, the included `render.yaml` describes a static-site deployment; the same committed `site/` output is served there.

## Data dictionary and methodology

- **A posting** is a public role returned by the employer's ATS. A stable ATS job ID is preferred; URL is the fallback key.
- **Newly observed** means the job key was absent from the previous successful current snapshot. It does not necessarily equal the employer's original publish date.
- **Active** means the posting appeared in that board's latest successful response. A source outage does not close all of its jobs.
- **Location** comes from the board fields. Indian cities and regions are matched using a small, inspectable list in `scripts/collect.py`. Unknown/ambiguous locations are excluded rather than guessed.
- **Role family** is a title-based classification. Business Analyst titles require analytics-related language in the public description to avoid treating every generic BA vacancy as an analytics job.
- **Skill mentions** are deterministic keyword/alias matches in public job descriptions. They indicate wording frequency in this sample, not importance, proficiency level, or causation.
- **Salary** is not imputed. Values may be absent, have varying intervals/currencies, or reflect multiple compensation tiers.
- Historical data begins when this project is first run. This project cannot reconstruct postings that opened and closed between polls.

## Reliability & privacy

- Per-source failures retain last-good data and display the source as stale.
- If every source fails, collection exits non-zero and leaves the last published data untouched.
- Duplicate workflow runs on the same UTC day replace that day's aggregate snapshot, rather than adding duplicates.
- Only public job posting data is requested. Applicant forms, candidate information, and personal contact details are not collected or stored.
- The dashboard links users to the employer's own posting for applications.

## Limitations

This is a selected sample, not a representative labor-market survey. ATS coverage, employer selection, role titles, posting dates, locations, and descriptions vary. Jobs may be duplicated across locations, changed without a new role, or removed between daily polls. Keyword-based skills can miss synonyms and context. Salary availability is selective. Always verify an opening and its details on the employer's careers page.

## License

MIT. See `LICENSE`.
