import csv
import tempfile
import unittest
from pathlib import Path

import httpx

from scripts.discover_startups import discover_and_update_csv, infer_niche


class DiscoverStartupsTests(unittest.TestCase):
    def test_discovers_dedupes_and_enforces_25_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "startups.csv"
            with csv_path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(
                    handle, fieldnames=["id", "name", "website", "niche", "notes"]
                )
                writer.writeheader()
                # Pre-populate 23 rows so max_total=25 only allows 2 additions
                for i in range(1, 24):
                    writer.writerow(
                        {
                            "id": f"seed-{i}",
                            "name": f"Seed {i}",
                            "website": f"https://seed{i}.example",
                            "niche": "Developer Tools",
                            "notes": "Existing seed",
                        }
                    )

            def handler(request: httpx.Request) -> httpx.Response:
                url = str(request.url)
                if "hn.algolia.com" in url:
                    return httpx.Response(
                        200,
                        json={
                            "hits": [
                                # Duplicate domain of seed1 -> must be skipped
                                {
                                    "title": "Show HN: Seed 1 Duplicate - Existing",
                                    "url": "https://www.seed1.example/launch",
                                    "points": 50,
                                },
                                # Excluded social/code host -> must be skipped
                                {
                                    "title": "Show HN: RepoOnly - Cool tool",
                                    "url": "https://github.com/org/repo",
                                    "points": 90,
                                },
                                # Valid new AI coding startup
                                {
                                    "title": "Show HN: PatchPilot - AI code review assistant",
                                    "url": "https://patchpilot.example/blog",
                                    "points": 42,
                                },
                                # Valid new Voice AI startup
                                {
                                    "title": "Show HN: VoxLoop - Low-latency voice agent API",
                                    "url": "https://voxloop.example",
                                    "points": 30,
                                },
                                # 3rd valid candidate (must NOT exceed 25 cap!)
                                {
                                    "title": "Show HN: OverflowAI - Should not exceed cap",
                                    "url": "https://overflow.example",
                                    "points": 25,
                                },
                            ]
                        },
                    )
                if "api.github.com" in url:
                    return httpx.Response(200, json={"items": []})
                if request.url.host in ("patchpilot.example", "voxloop.example", "overflow.example"):
                    return httpx.Response(
                        200,
                        text="<html><head><meta name='description' content='Verified AI SaaS product page.'></head><body><h1>Hello</h1></body></html>",
                        headers={"content-type": "text/html"},
                    )
                return httpx.Response(404)

            transport = httpx.MockTransport(handler)
            rows = discover_and_update_csv(
                csv_path=csv_path,
                max_total=25,
                max_new=5,
                verify_delay=0.0,
                transport=transport,
            )

            self.assertEqual(len(rows), 25)
            ids = [r["id"] for r in rows]
            self.assertIn("patchpilot", ids)
            self.assertIn("voxloop", ids)
            self.assertNotIn("overflowai", ids)

            by_id = {r["id"]: r for r in rows}
            self.assertEqual(by_id["patchpilot"]["website"], "https://patchpilot.example")
            self.assertEqual(by_id["patchpilot"]["niche"], "AI Coding")
            self.assertEqual(by_id["voxloop"]["niche"], "Voice AI")

            # Running again when already at 25 must remain strictly 25
            rows_again = discover_and_update_csv(
                csv_path=csv_path,
                max_total=25,
                max_new=5,
                verify_delay=0.0,
                transport=transport,
            )
            self.assertEqual(len(rows_again), 25)

    def test_niche_inference(self) -> None:
        self.assertEqual(infer_niche("TraceFlow", "LLM observability and tracing"), "AI Observability")
        self.assertEqual(infer_niche("DocuMind", "AI documentation for APIs"), "DevDocs & AI")
        self.assertEqual(infer_niche("SimpleNote", "Minimalist note taker"), "Indie AI SaaS")


if __name__ == "__main__":
    unittest.main()
