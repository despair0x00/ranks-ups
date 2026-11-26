import json
import tempfile
import unittest
from pathlib import Path

import httpx

from scripts.fetch_and_grade import LeaderboardSnapshot, run_pipeline


SAMPLE_HOME_RICH = """
<!doctype html>
<html>
<head>
  <title>AlphaAI - Autonomous Developer Workflows</title>
  <meta name="description" content="Build, trace, and ship reliable AI agents with enterprise security and fast SDKs." />
</head>
<body>
  <h1>Ship reliable AI agents faster</h1>
  <nav>
    <a href="/pricing">Pricing</a>
    <a href="/careers">Careers</a>
    <a href="/blog">Blog</a>
    <a href="/about">About</a>
  </nav>
  <a href="/signup">Get started free</a>
  <a href="https://github.com/alphaai/alpha">GitHub</a>
  <a href="https://x.com/alphaai">X</a>
  <a href="https://www.linkedin.com/company/alphaai">LinkedIn</a>
  <a href="https://discord.gg/alphaai">Discord</a>
  <p>Founded by engineers. Backed by Y Combinator.</p>
</body>
</html>
"""

SAMPLE_PRICING = """
<html><body>
  <h1>Simple Pricing</h1>
  <div>Free tier $0/mo</div>
  <div>Pro tier $29/mo - Start free trial</div>
  <div>Enterprise custom pricing with SSO and SOC 2 - Contact sales</div>
</body></html>
"""

SAMPLE_CAREERS = "<html><body><h1>Join our team</h1><p>Open roles in engineering.</p></body></html>"
SAMPLE_BLOG = "<html><body><h1>Changelog & Blog 2026</h1><p>New release notes.</p></body></html>"
SAMPLE_ABOUT = "<html><body><h1>About Us</h1><p>Our founders built AlphaAI in 2025. Reach us at hello@alpha.example</p></body></html>"


class FetchAndGradeTests(unittest.TestCase):
    def test_pipeline_scores_diffs_and_cached_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "startups.csv"
            snapshots_dir = root / "snapshots"
            leaderboard_path = root / "site" / "data" / "leaderboard.json"
            snapshots_dir.mkdir(parents=True, exist_ok=True)

            csv_path.write_text(
                "id,name,website,niche,notes\n"
                "alpha,AlphaAI,https://alpha.example,AI Infra,Agent platform\n"
                "beta,BetaDev,https://beta.example,DevTools,Blocked this week\n",
                encoding="utf-8",
            )

            # Seed a prior snapshot where beta existed (so timeout triggers cached_retry)
            # and alpha had no pricing/careers yet (so this week detects diff + rank move)
            prior_snapshot = {
                "generated_at": "2026-11-19T06:00:00Z",
                "snapshot_date": "2026-11-19",
                "previous_snapshot_date": None,
                "methodology_version": "1.0",
                "disclaimer": "Public Signal Estimate",
                "total_startups": 2,
                "movers": [],
                "startups": [
                    {
                        "id": "beta",
                        "rank": 1,
                        "rank_change": "0",
                        "name": "BetaDev",
                        "website": "https://beta.example",
                        "niche": "DevTools",
                        "notes": "Blocked this week",
                        "status": "ok",
                        "score": 60,
                        "score_delta": 0,
                        "monetization_label": "Public Signal Estimate",
                        "scores": {"traction": 25, "monetization": 20, "outreach": 15},
                        "score_breakdown": {"traction": [], "monetization": [], "outreach": []},
                        "signals": {"has_pricing": True},
                        "weekly_changes": ["Baseline"],
                        "outreach_angle": "Cached angle for BetaDev",
                        "enrichment_source": "deterministic",
                        "last_scraped_at": "2026-11-19T06:00:00Z",
                    },
                    {
                        "id": "alpha",
                        "rank": 2,
                        "rank_change": "0",
                        "name": "AlphaAI",
                        "website": "https://alpha.example",
                        "niche": "AI Infra",
                        "notes": "Agent platform",
                        "status": "ok",
                        "score": 45,
                        "score_delta": 0,
                        "monetization_label": "Public Signal Estimate",
                        "scores": {"traction": 20, "monetization": 15, "outreach": 10},
                        "score_breakdown": {"traction": [], "monetization": [], "outreach": []},
                        "signals": {"has_pricing": False, "has_careers": False},
                        "weekly_changes": ["Baseline"],
                        "outreach_angle": "Old angle",
                        "enrichment_source": "deterministic",
                        "last_scraped_at": "2026-11-19T06:00:00Z",
                    },
                ],
            }
            (snapshots_dir / "2026-11-19.json").write_text(
                json.dumps(prior_snapshot), encoding="utf-8"
            )

            def handler(request: httpx.Request) -> httpx.Response:
                host = request.url.host
                path = request.url.path
                if host == "beta.example":
                    return httpx.Response(403, text="Just a moment... Cloudflare")
                if host == "alpha.example":
                    if path in ("", "/"):
                        return httpx.Response(200, text=SAMPLE_HOME_RICH, headers={"content-type": "text/html"})
                    if path == "/pricing":
                        return httpx.Response(200, text=SAMPLE_PRICING, headers={"content-type": "text/html"})
                    if path == "/careers":
                        return httpx.Response(200, text=SAMPLE_CAREERS, headers={"content-type": "text/html"})
                    if path == "/blog":
                        return httpx.Response(200, text=SAMPLE_BLOG, headers={"content-type": "text/html"})
                    if path == "/about":
                        return httpx.Response(200, text=SAMPLE_ABOUT, headers={"content-type": "text/html"})
                    return httpx.Response(404, text="Not found")
                return httpx.Response(404)

            transport = httpx.MockTransport(handler)
            result = run_pipeline(
                csv_path=csv_path,
                snapshots_dir=snapshots_dir,
                leaderboard_path=leaderboard_path,
                snapshot_date="2026-11-26",
                domain_delay=0.0,
                transport=transport,
            )

            self.assertEqual(result.total_startups, 2)
            self.assertEqual(result.previous_snapshot_date, "2026-11-19")
            self.assertTrue((snapshots_dir / "2026-11-26.json").exists())
            self.assertTrue(leaderboard_path.exists())

            by_id = {s.id: s for s in result.startups}
            alpha = by_id["alpha"]
            beta = by_id["beta"]

            # Alpha climbed from #2 -> #1 (+1) and got full deterministic score
            self.assertEqual(alpha.status, "ok")
            self.assertEqual(alpha.rank, 1)
            self.assertEqual(alpha.rank_change, "+1")
            self.assertGreater(alpha.score, 85)
            self.assertIn("Added pricing page", alpha.weekly_changes)
            self.assertIn("Hiring page detected", alpha.weekly_changes)

            # Beta was blocked (403), retained cached score 60, marked cached_retry, dropped #1 -> #2 (-1)
            self.assertEqual(beta.status, "cached_retry")
            self.assertEqual(beta.score, 60)
            self.assertEqual(beta.rank, 2)
            self.assertEqual(beta.rank_change, "-1")
            self.assertEqual(beta.outreach_angle, "Cached angle for BetaDev")

            # Validate serialized JSON round-trips cleanly
            loaded = LeaderboardSnapshot.model_validate_json(leaderboard_path.read_text(encoding="utf-8"))
            self.assertEqual(len(loaded.startups), 2)


if __name__ == "__main__":
    unittest.main()
