import json
import tempfile
import unittest
from pathlib import Path

from scripts import collect as c


class CollectorUnitTests(unittest.TestCase):
    def test_endpoint_construction(self):
        self.assertEqual(c.endpoint_for({"ats": "greenhouse", "token": "a b"}), "https://boards-api.greenhouse.io/v1/boards/a%20b/jobs?content=true")
        self.assertIn("api.lever.co/v0/postings/fampay?mode=json", c.endpoint_for({"ats": "lever", "token": "fampay"}))
        self.assertIn("api.ashbyhq.com/posting-api/job-board/niural", c.endpoint_for({"ats": "ashby", "token": "niural"}))

    def test_location_is_conservative(self):
        self.assertTrue(c.is_india_location("Bengaluru, Karnataka"))
        self.assertTrue(c.is_india_location("India, Remote"))
        self.assertTrue(c.is_india_location("Remote", "This position is remote within India."))
        self.assertFalse(c.is_india_location("Remote, US", "The company also has a team in India."))
        self.assertFalse(c.is_india_location("Remote"))
        self.assertFalse(c.is_india_location("New York, USA"))

    def test_role_family_and_exclusions(self):
        self.assertEqual(c.classify_role("Senior Data Analyst"), "Data & BI")
        self.assertEqual(c.classify_role("Sr. Product Analyst - Trust & Safety"), "Product & Growth")
        self.assertEqual(c.classify_role("Marketing Operations Analyst"), "Growth & Insights")
        self.assertEqual(c.classify_role("Business Analyst", "Build SQL reports and dashboards for leaders."), "Business & Operations")
        self.assertIsNone(c.classify_role("Business Analyst", "Support contracts and procurement."))
        self.assertIsNone(c.classify_role("Data Engineer"))
        self.assertIsNone(c.classify_role("Data Scientist"))
        self.assertIsNone(c.classify_role("Analytics Manager"))

    def test_normalization_and_stable_source_namespaced_id(self):
        board = {"ats": "greenhouse", "token": "company", "company": "Example Co", "board_url": "https://example.com/jobs"}
        row = {
            "id": 987,
            "title": "Senior Data Analyst",
            "location": {"name": "Bengaluru, India"},
            "absolute_url": "https://example.com/jobs/987",
            "first_published": "2026-12-01T09:00:00Z",
            "content": "Use SQL, Python, Excel and Power BI to build dashboards and validate data quality.",
        }
        job = c.normalize_job(board, row, "2026-12-04T00:00:00Z")
        self.assertIsNotNone(job)
        self.assertEqual(job["id"], "greenhouse:company:987")
        self.assertEqual(job["company"], "Example Co")
        self.assertIn("SQL", job["skills"])
        self.assertIn("Data quality", job["skills"])
        self.assertEqual(job["url"], row["absolute_url"])
        self.assertEqual(job["source_stale"], False)
        self.assertEqual(job["published_at"], "2026-12-01T09:00:00Z")

    def test_ambiguous_location_is_not_inferred_from_generic_description(self):
        board = {"ats": "ashby", "token": "example", "company": "Example", "board_url": "https://jobs.ashbyhq.com/example"}
        row = {"id": "x1", "title": "Data Analyst", "location": "Remote, US", "jobUrl": "https://example.com/job", "descriptionPlain": "Our team has an office in India."}
        self.assertIsNone(c.normalize_job(board, row, "2026-12-04T00:00:00Z"))

    def test_skill_counts_once_per_job(self):
        jobs = [{"skills": ["SQL", "Python", "SQL"]}, {"skills": ["SQL"]}]
        self.assertEqual(c._skill_counts(jobs), [{"skill": "SQL", "jobs": 2}, {"skill": "Python", "jobs": 1}])

    def test_parse_lever_milliseconds(self):
        result = c._published_at("lever", {"createdAt": 1796115600000})
        self.assertTrue(result and result.endswith("Z"))
        self.assertTrue(result.startswith("2026-12-01"))

    def test_load_registry_and_reject_duplicate_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boards.json"
            item = {"ats": "lever", "token": "one", "company": "One", "board_url": "https://jobs.lever.co/one"}
            path.write_text(json.dumps([item, item]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                c.load_boards(path)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "boards.json"
        self.data_dir = self.root / "data"
        self.board_a = {"ats": "greenhouse", "token": "one", "company": "One Co", "board_url": "https://boards.greenhouse.io/one"}
        self.board_b = {"ats": "lever", "token": "two", "company": "Two Co", "board_url": "https://jobs.lever.co/two"}
        self.config.write_text(json.dumps([self.board_a, self.board_b]), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def _greenhouse_row(job_id="1", title="Data Analyst"):
        return {"id": job_id, "title": title, "location": {"name": "Bengaluru, India"}, "absolute_url": f"https://example.com/jobs/{job_id}", "content": "SQL, Python, Excel, reporting and dashboard skills."}

    @staticmethod
    def _lever_row(job_id="2", title="Product Analyst"):
        return {"id": job_id, "text": title, "categories": {"location": "Pune, India"}, "hostedUrl": f"https://example.org/jobs/{job_id}", "descriptionPlain": "Analyze product metrics with SQL and Python."}

    def test_collect_writes_real_schema_and_baseline(self):
        def fake(url):
            if "boards-api.greenhouse.io" in url:
                return {"jobs": [self._greenhouse_row()]}
            return [self._lever_row()]
        result = c.collect(self.data_dir, self.config, fetch_json=fake)
        current = result["current"]
        self.assertEqual(current["summary"]["active_jobs"], 2)
        self.assertIsNone(current["summary"]["new_observed"])
        self.assertEqual(current["summary"]["healthy_sources"], 2)
        self.assertTrue((self.data_dir / "current.json").exists())
        self.assertTrue((self.data_dir / "history.json").exists())
        self.assertTrue((self.data_dir / "jobs.csv").exists())
        self.assertEqual(len(result["history"]), 1)

    def test_failure_retains_last_good_jobs_as_stale(self):
        def good(url):
            if "boards-api.greenhouse.io" in url:
                return {"jobs": [self._greenhouse_row()]}
            return [self._lever_row()]
        first = c.collect(self.data_dir, self.config, fetch_json=good)
        old_id = next(j["id"] for j in first["current"]["jobs"] if j["source_key"] == "lever:two")
        def partial(url):
            if "boards-api.greenhouse.io" in url:
                return {"jobs": []}
            raise RuntimeError("simulated upstream outage")
        second = c.collect(self.data_dir, self.config, fetch_json=partial)
        self.assertEqual(second["current"]["summary"]["healthy_sources"], 1)
        retained = [j for j in second["current"]["jobs"] if j["id"] == old_id]
        self.assertEqual(len(retained), 1)
        self.assertTrue(retained[0]["source_stale"])
        two_source = next(s for s in second["current"]["sources"] if s["key"] == "lever:two")
        self.assertEqual(two_source["status"], "stale")

    def test_all_sources_fail_does_not_overwrite_good_snapshot(self):
        self.data_dir.mkdir(parents=True)
        current = self.data_dir / "current.json"
        current.write_text('{"keep":"good"}\n', encoding="utf-8")
        before = current.read_text(encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Every configured source failed"):
            c.collect(self.data_dir, self.config, fetch_json=lambda _url: (_ for _ in ()).throw(RuntimeError("down")))
        self.assertEqual(current.read_text(encoding="utf-8"), before)

    def test_same_day_rerun_does_not_duplicate_history(self):
        def fake(url):
            return {"jobs": [self._greenhouse_row()]} if "boards-api.greenhouse.io" in url else [self._lever_row()]
        c.collect(self.data_dir, self.config, fetch_json=fake)
        second = c.collect(self.data_dir, self.config, fetch_json=fake)
        dates = [row["date"] for row in second["history"]]
        self.assertEqual(len(dates), len(set(dates)))
        self.assertEqual(second["current"]["summary"]["new_observed"], 0)

    def test_new_job_count_is_difference_from_prior_successful_sample(self):
        state = {"rows": [self._greenhouse_row()]}
        def fake(url):
            if "boards-api.greenhouse.io" in url:
                return {"jobs": state["rows"]}
            return [self._lever_row()]
        c.collect(self.data_dir, self.config, fetch_json=fake)
        state["rows"].append(self._greenhouse_row("3", "Senior Data Analyst"))
        result = c.collect(self.data_dir, self.config, fetch_json=fake)
        self.assertEqual(result["current"]["summary"]["new_observed"], 1)

    def test_check_only_does_not_write(self):
        def fake(url):
            return {"jobs": [self._greenhouse_row()]} if "boards-api.greenhouse.io" in url else [self._lever_row()]
        result = c.collect(self.data_dir, self.config, fetch_json=fake, write=False)
        self.assertEqual(result["current"]["summary"]["active_jobs"], 2)
        self.assertFalse((self.data_dir / "current.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
