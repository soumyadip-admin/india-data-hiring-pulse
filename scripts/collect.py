#!/usr/bin/env python3
"""Collect a respectful, resilient snapshot from configured public ATS job boards."""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as dt
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "boards.json"
DEFAULT_DATA_DIR = ROOT / "site" / "data"
USER_AGENT = "IndiaDataHiringPulse/1.0 (+https://github.com/soumyadip-admin/india-data-hiring-pulse; public job-board research)"
MAX_WORKERS = 3
TIMEOUT_SECONDS = 25
RETRIES = 2

INDIAN_LOCATION_TERMS = (
    "india", "bengaluru", "bangalore", "hyderabad", "chennai", "mumbai", "pune",
    "gurugram", "gurgaon", "noida", "new delhi", "delhi", "kolkata", "calcutta",
    "ahmedabad", "jaipur", "coimbatore", "kochi", "thiruvananthapuram", "lucknow",
    "indore", "chandigarh", "vadodara", "surat", "bhubaneswar", "visakhapatnam",
    "mysuru", "mysore", "nagpur", "trivandrum", "faridabad", "mohali", "remote - india",
)

# Count each skill at most once per posting. Aliases are explicit so the dashboard
# stays explainable and the result can be audited by reading this list.
SKILL_PATTERNS: dict[str, re.Pattern[str]] = {
    "SQL": re.compile(r"(?<![A-Za-z0-9])SQL(?![A-Za-z0-9])", re.I),
    "Python": re.compile(r"(?<![A-Za-z0-9])Python(?![A-Za-z0-9])", re.I),
    "Excel": re.compile(r"(?<![A-Za-z0-9])Excel(?![A-Za-z0-9])|Microsoft\s+Excel", re.I),
    "Power BI": re.compile(r"Power\s*BI|PowerBI", re.I),
    "Tableau": re.compile(r"(?<![A-Za-z0-9])Tableau(?![A-Za-z0-9])", re.I),
    "Looker": re.compile(r"(?<![A-Za-z0-9])Looker(?![A-Za-z0-9])", re.I),
    "R": re.compile(r"\bR\s*\(programming language\)|\bR\s+programming\b", re.I),
    "Statistics": re.compile(r"\b(statistics|statistical analysis|hypothesis testing)\b", re.I),
    "A/B testing": re.compile(r"\b(A/B testing|AB testing|experimentation|experiment design)\b", re.I),
    "Data visualization": re.compile(r"\bdata visuali[sz]ation\b", re.I),
    "Dashboards & reporting": re.compile(r"\b(dashboard(?:s|ing)?|reporting)\b", re.I),
    "Data quality": re.compile(r"\b(data quality|data validation|data integrity|data governance)\b", re.I),
    "ETL / pipelines": re.compile(r"\b(ETL|ELT|data pipeline|pipelines|data ingestion)\b", re.I),
    "Cloud warehouse": re.compile(r"\b(BigQuery|Snowflake|Redshift|Databricks|data warehouse)\b", re.I),
    "Communication": re.compile(r"\b(communication skills|communicate findings|stakeholder communication)\b", re.I),
    "Product analytics": re.compile(r"\b(product analytics|product metrics|user behaviour|user behavior|funnel analysis)\b", re.I),
}

TITLE_BLOCKLIST = re.compile(r"\b(engineer(?:ing)?|developer|scientist|architect|recruiter|internship|intern)\b", re.I)
ANALYTICS_EVIDENCE = re.compile(
    r"\b(data\s+analysis|data\s+analytics|business\s+intelligence|SQL|reporting|dashboard(?:s|ing)?|metrics|KPIs|Power\s*BI|Tableau|Looker|Excel|analytics|visuali[sz]ation)\b",
    re.I,
)


def load_boards(path: Path = DEFAULT_CONFIG) -> list[dict[str, str]]:
    boards = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(boards, list) or not boards:
        raise ValueError("Board registry must be a non-empty JSON list")
    seen: set[str] = set()
    for board in boards:
        if not all(board.get(key) for key in ("ats", "token", "company", "board_url")):
            raise ValueError(f"Incomplete board registry entry: {board!r}")
        if board["ats"] not in {"greenhouse", "lever", "ashby"}:
            raise ValueError(f"Unsupported ATS: {board['ats']}")
        key = source_key(board)
        if key in seen:
            raise ValueError(f"Duplicate board in registry: {key}")
        seen.add(key)
    return boards


def source_key(board: dict[str, str]) -> str:
    return f"{board['ats']}:{board['token']}"


def endpoint_for(board: dict[str, str]) -> str:
    token = urllib.parse.quote(board["token"], safe="")
    if board["ats"] == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    if board["ats"] == "lever":
        return f"https://api.lever.co/v0/postings/{token}?mode=json&limit=100"
    if board["ats"] == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true"
    raise ValueError(f"Unsupported ATS: {board['ats']}")


def _request_json(url: str, timeout: int = TIMEOUT_SECONDS) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"Unexpected HTTP status {response.status}")
        return json.loads(response.read().decode("utf-8"))


def fetch_board(board: dict[str, str], fetch_json=_request_json) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Fetch one board with bounded retries; never converts a failure to an empty board."""
    url = endpoint_for(board)
    last_error: Exception | None = None
    for attempt in range(RETRIES + 1):
        try:
            payload = fetch_json(url)
            if board["ats"] == "lever":
                if not isinstance(payload, list):
                    raise ValueError("Lever response was not a JSON array")
                rows = payload
            else:
                if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                    raise ValueError(f"{board['ats']} response did not contain jobs[]")
                rows = payload["jobs"]
            if any(not isinstance(row, dict) for row in rows):
                raise ValueError("Response included a non-object job record")
            return board, rows
        except urllib.error.HTTPError as exc:
            last_error = exc
            # Retrying a bad slug or forbidden board cannot help.
            if exc.code in (400, 401, 403, 404, 410):
                break
            if exc.code != 429 and exc.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError, RuntimeError) as exc:
            last_error = exc
        if attempt < RETRIES:
            time.sleep(0.4 * (2 ** attempt))
    assert last_error is not None
    raise RuntimeError(f"{source_key(board)}: {type(last_error).__name__}: {last_error}") from last_error


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return html.unescape(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return " ".join(_as_text(item) for item in value)
    if isinstance(value, dict):
        return " ".join(_as_text(v) for v in value.values())
    return ""


def _location_for(ats: str, row: dict[str, Any]) -> str:
    bits: list[str] = []
    location = row.get("location")
    primary = _as_text(location.get("name")) if isinstance(location, dict) else _as_text(location)
    if primary:
        bits.append(primary)
    categories = row.get("categories") or {}
    if ats == "lever" and isinstance(categories, dict) and not primary:
        bits.append(_as_text(categories.get("location")))
        bits.extend(_as_text(categories.get("allLocations")).split(","))
    # Use Greenhouse office labels only if its display location is missing; otherwise
    # they often repeat a parent office next to the same city and make the UI noisy.
    if ats == "greenhouse" and not primary:
        for office in row.get("offices", []) or []:
            if isinstance(office, dict):
                bits.extend((_as_text(office.get("location")), _as_text(office.get("name"))))
    # Ashby can publish multiple valid locations; preserve those as options.
    if ats == "ashby":
        for place in row.get("secondaryLocations", []) or []:
            if isinstance(place, dict):
                bits.append(_as_text(place.get("location")))
                address = place.get("address") or {}
                if not place.get("location") and isinstance(address, dict):
                    bits.extend((_as_text(address.get("addressLocality")), _as_text(address.get("addressRegion")), _as_text(address.get("addressCountry"))))
        address = row.get("address") or {}
        if not primary and isinstance(address, dict):
            postal = address.get("postalAddress") or {}
            if isinstance(postal, dict):
                bits.extend((_as_text(postal.get("addressLocality")), _as_text(postal.get("addressRegion")), _as_text(postal.get("addressCountry"))))
    compact: list[str] = []
    for raw in bits:
        bit = re.sub(r"\s+", " ", raw).strip(" ·,;")
        if not bit:
            continue
        folded = bit.casefold()
        if any(folded == existing.casefold() or folded in existing.casefold() for existing in compact):
            continue
        # Prefer the more descriptive version of the same place (e.g. Bengaluru, India
        # replaces a separate "Bengaluru" or "India" office label).
        compact = [existing for existing in compact if existing.casefold() not in folded]
        compact.append(bit)
    return " · ".join(compact)


def is_india_location(location: str, description: str = "") -> bool:
    """Conservative geography check; remote alone does not establish India eligibility."""
    loc = location.casefold()
    if any(re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", loc) for term in INDIAN_LOCATION_TERMS):
        return True
    # Only consult description text when the location itself is explicitly remote;
    # otherwise a boilerplate mention of India must not turn a US posting into an India job.
    if re.search(r"\bremote\b", loc):
        remote_scope = re.search(r"\b(remote\s*[-–,]?\s*india|india\s*[-–,]?\s*remote|based in india|remote within india|remote from india)\b", description[:8000], re.I)
        return bool(remote_scope)
    return False


def classify_role(title: str, description: str = "") -> str | None:
    title = re.sub(r"\s+", " ", title).strip()
    if not title or TITLE_BLOCKLIST.search(title):
        return None
    t = title.casefold()
    if re.search(r"\b(data|business intelligence|bi|reporting|analytics|data quality)\s*(operations\s*)?(analyst|steward)\b|\b(data|business) analytics specialist\b", t):
        return "Data & BI"
    if re.search(r"\b(product|growth)\s+(data\s+)?analyst\b|\bproduct analyst\b", t):
        return "Product & Growth"
    if re.search(r"\b(marketing|revenue|gtm|commercial)\s+(operations\s+|insights\s+)?analyst\b|\binsights analyst\b", t):
        return "Growth & Insights"
    if re.search(r"\b(business|operations|finance|financial|liquidity|risk|remediation)\s+(.*\s)?analyst\b", t):
        if ANALYTICS_EVIDENCE.search(description):
            return "Business & Operations"
    if "business analytics" in t and "specialist" in t and ANALYTICS_EVIDENCE.search(description):
        return "Business & Operations"
    return None


def _published_at(ats: str, row: dict[str, Any]) -> str | None:
    raw: Any = None
    if ats == "greenhouse":
        raw = row.get("first_published") or row.get("updated_at")
    elif ats == "lever":
        raw = row.get("createdAt")
    else:
        raw = row.get("publishedAt")
    try:
        if isinstance(raw, (int, float)):
            stamp = raw / 1000 if raw > 10_000_000_000 else raw
            return dt.datetime.fromtimestamp(stamp, tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")
        if isinstance(raw, str) and raw.strip():
            parsed = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _description(ats: str, row: dict[str, Any]) -> str:
    if ats == "greenhouse":
        return _as_text(row.get("content"))
    if ats == "lever":
        parts = [row.get("descriptionPlain"), row.get("additionalPlain")]
        parts.extend(section.get("content", "") for section in row.get("lists", []) if isinstance(section, dict))
        return _as_text(parts)
    return _as_text(row.get("descriptionPlain") or row.get("descriptionHtml"))


def _salary(ats: str, row: dict[str, Any]) -> str | None:
    candidates = [row.get("salaryRange"), row.get("compensation"), row.get("pay_input_ranges")]
    if ats == "ashby" and isinstance(row.get("compensation"), dict):
        candidates.insert(0, row["compensation"].get("compensationTierSummary"))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()[:160]
        if isinstance(candidate, dict):
            summary = candidate.get("compensationTierSummary") or candidate.get("summary") or candidate.get("description")
            if summary:
                return _as_text(summary)[:160]
            minimum = candidate.get("min") or candidate.get("minValue")
            maximum = candidate.get("max") or candidate.get("maxValue")
            currency = candidate.get("currency") or candidate.get("currencyCode") or ""
            interval = candidate.get("interval") or ""
            if minimum is not None or maximum is not None:
                return f"{currency} {minimum if minimum is not None else '—'}–{maximum if maximum is not None else '—'} {interval}".strip()[:160]
    return None


def _job_id(board: dict[str, str], row: dict[str, Any]) -> str:
    raw = row.get("id") or row.get("postingId") or row.get("absolute_url") or row.get("hostedUrl") or row.get("jobUrl")
    if raw is None:
        raw = f"{row.get('title') or row.get('text','')}-{row.get('location','')}"
    return f"{source_key(board)}:{raw}"


def normalize_job(board: dict[str, str], row: dict[str, Any], observed_at: str) -> dict[str, Any] | None:
    ats = board["ats"]
    title = _as_text(row.get("title") or row.get("text")).strip()
    description = _description(ats, row)
    role_family = classify_role(title, description)
    location = _location_for(ats, row)
    if role_family is None or not is_india_location(location, description):
        return None
    text = f"{title}\n{description}"
    skills = [skill for skill, pattern in SKILL_PATTERNS.items() if pattern.search(text)]
    categories = row.get("categories") or {}
    team = _as_text(categories.get("team") if isinstance(categories, dict) else "") or _as_text(row.get("team"))
    department = _as_text(categories.get("department") if isinstance(categories, dict) else "") or _as_text(row.get("department"))
    url = row.get("absolute_url") or row.get("hostedUrl") or row.get("jobUrl") or row.get("applyUrl")
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    worktype = _as_text(row.get("workplaceType")) or _as_text(row.get("workplace_type")) or None
    if not worktype and re.search(r"remote", location, re.I):
        worktype = "Remote"
    elif not worktype and re.search(r"hybrid", location, re.I):
        worktype = "Hybrid"
    elif not worktype and location:
        worktype = "On-site / not stated"
    return {
        "id": _job_id(board, row),
        "title": title,
        "company": board["company"],
        "role_family": role_family,
        "location": location or "India (location not specified)",
        "workplace_type": worktype,
        "department": department or None,
        "team": team or None,
        "published_at": _published_at(ats, row),
        "observed_at": observed_at,
        "skills": skills,
        "salary": _salary(ats, row),
        "url": url,
        "ats": ats,
        "source_key": source_key(board),
        "source_stale": False,
    }


def normalize_board(board: dict[str, str], rows: list[dict[str, Any]], observed_at: str) -> list[dict[str, Any]]:
    jobs: dict[str, dict[str, Any]] = {}
    for row in rows:
        job = normalize_job(board, row, observed_at)
        if job:
            jobs[job["id"]] = job
    return list(jobs.values())


def _read_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def _atomic_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def _skill_counts(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for job in jobs:
        for skill in set(job.get("skills", [])):
            counts[skill] = counts.get(skill, 0) + 1
    return [{"skill": k, "jobs": v} for k, v in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _aggregate(jobs: list[dict[str, Any]], source_status: list[dict[str, Any]], observed_at: str, previous: dict[str, Any] | None) -> dict[str, Any]:
    prev_jobs = (previous or {}).get("jobs", [])
    current_ids = {job["id"] for job in jobs}
    success_sources = {s["key"] for s in source_status if s.get("status") == "ok"}
    valid_prev_ids = {
        job.get("id") for job in prev_jobs
        if isinstance(job, dict) and job.get("source_key") in success_sources
    }
    new_count: int | None = len(current_ids - valid_prev_ids) if previous else None
    today = observed_at[:10]
    role_counts: dict[str, int] = {}
    location_counts: dict[str, int] = {}
    for job in jobs:
        role_counts[job["role_family"]] = role_counts.get(job["role_family"], 0) + 1
        first_location = re.split(r"[·;,]", job.get("location", ""))[0].strip() or "Not specified"
        location_counts[first_location] = location_counts.get(first_location, 0) + 1
    snapshot = {
        "date": today,
        "active_jobs": len(jobs),
        "new_observed": new_count,
        "healthy_sources": sum(s.get("status") == "ok" for s in source_status),
        "total_sources": len(source_status),
        "role_counts": role_counts,
        "top_skills": _skill_counts(jobs)[:12],
        "locations": location_counts,
    }
    return snapshot


def collect(data_dir: Path = DEFAULT_DATA_DIR, config_path: Path = DEFAULT_CONFIG, fetch_json=_request_json, write: bool = True) -> dict[str, Any]:
    boards = load_boards(config_path)
    current_path = data_dir / "current.json"
    history_path = data_dir / "history.json"
    previous = _read_json(current_path, None)
    previous = previous if isinstance(previous, dict) else None
    old_status = {item.get("key"): item for item in (previous or {}).get("sources", []) if isinstance(item, dict)}
    previous_jobs = (previous or {}).get("jobs", [])
    previous_by_source: dict[str, list[dict[str, Any]]] = {}
    for job in previous_jobs:
        if isinstance(job, dict):
            previous_by_source.setdefault(job.get("source_key", ""), []).append(job)

    observed_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    fetched: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(fetch_board, board, fetch_json): board for board in boards}
        for future in concurrent.futures.as_completed(futures):
            board = futures[future]
            key = source_key(board)
            try:
                _, rows = future.result()
                fetched[key] = rows
            except Exception as exc:  # one source must not destroy a healthy aggregate
                errors[key] = str(exc)

    if not fetched:
        raise RuntimeError("Every configured source failed; leaving last-good data untouched. " + "; ".join(errors.values()))

    all_jobs: dict[str, dict[str, Any]] = {}
    source_status: list[dict[str, Any]] = []
    for board in boards:
        key = source_key(board)
        old = old_status.get(key, {})
        if key in fetched:
            raw_rows = fetched[key]
            normalized = normalize_board(board, raw_rows, observed_at)
            for job in normalized:
                all_jobs[job["id"]] = job
            source_status.append({
                "key": key,
                "ats": board["ats"],
                "company": board["company"],
                "board_url": board["board_url"],
                "status": "ok",
                "last_success": observed_at,
                "raw_postings": len(raw_rows),
                "matching_postings": len(normalized),
                "error": None,
            })
        else:
            last_success = old.get("last_success")
            stale_jobs = previous_by_source.get(key, [])
            for old_job in stale_jobs:
                job = dict(old_job)
                job["source_stale"] = True
                all_jobs[job["id"]] = job
            source_status.append({
                "key": key,
                "ats": board["ats"],
                "company": board["company"],
                "board_url": board["board_url"],
                "status": "stale" if stale_jobs else "failed",
                "last_success": last_success,
                "raw_postings": old.get("raw_postings"),
                "matching_postings": len(stale_jobs),
                "error": errors.get(key, "Source did not return data"),
            })

    jobs = sorted(all_jobs.values(), key=lambda job: (job["source_stale"], job["company"].casefold(), job["title"].casefold(), job["location"].casefold()))
    snapshot = _aggregate(jobs, source_status, observed_at, previous)
    history = _read_json(history_path, [])
    if not isinstance(history, list):
        history = []
    history = [item for item in history if isinstance(item, dict) and item.get("date") != snapshot["date"]]
    history.append(snapshot)
    history.sort(key=lambda item: item.get("date", ""))
    history = history[-400:]

    current = {
        "schema_version": 1,
        "collected_at": observed_at,
        "sample_scope": "Curated public employer boards; not a census of Indian hiring.",
        "jobs": jobs,
        "sources": source_status,
        "summary": {
            "active_jobs": len(jobs),
            "new_observed": snapshot["new_observed"],
            "healthy_sources": snapshot["healthy_sources"],
            "total_sources": snapshot["total_sources"],
            "skills": _skill_counts(jobs),
            "role_counts": snapshot["role_counts"],
            "location_counts": snapshot["locations"],
        },
    }
    if write:
        _atomic_json(current_path, current)
        _atomic_json(history_path, history)
        write_csv(data_dir / "jobs.csv", jobs)
    return {"current": current, "history": history, "errors": errors}


def write_csv(path: Path, jobs: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["id", "title", "company", "role_family", "location", "workplace_type", "department", "team", "published_at", "observed_at", "skills", "salary", "url", "ats", "source_stale"]
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for job in jobs:
            row = dict(job)
            row["skills"] = "; ".join(row.get("skills", []))
            writer.writerow(row)
    temp.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Output data directory (default: site/data)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Board registry JSON")
    parser.add_argument("--check-only", action="store_true", help="Probe sources and print results without writing files")
    args = parser.parse_args()
    try:
        result = collect(args.data_dir, args.config, write=not args.check_only)
    except Exception as exc:
        print(f"COLLECTION FAILED: {exc}", file=sys.stderr)
        return 1
    current = result["current"]
    print(f"Collected {current['summary']['active_jobs']} matching postings across {current['summary']['healthy_sources']}/{current['summary']['total_sources']} healthy sources at {current['collected_at']}.")
    if current["summary"]["new_observed"] is None:
        print("First snapshot: new-posting count will be available on the next successful run.")
    else:
        print(f"Newly observed since prior snapshot: {current['summary']['new_observed']}")
    for source in current["sources"]:
        print(f"  {source['status']:6} {source['key']:24} {source['matching_postings']:>3} matches" + (f" — {source['error']}" if source.get("error") else ""))
    if result["errors"]:
        print(f"Warning: {len(result['errors'])} source(s) failed; last-good postings retained where available.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
