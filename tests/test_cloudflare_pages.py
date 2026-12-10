import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CloudflarePagesBuildTest(unittest.TestCase):
    def test_static_output_is_rendered_from_the_current_flask_template(self):
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "build_cloudflare_pages.py")],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        public = ROOT / "cloudflare" / "pages" / "public"
        page = (public / "index.html").read_text(encoding="utf-8")

        self.assertIn("<strong>05 ", page)
        self.assertIn("⚡ ZapZap ⚡ · 🎭 Carnaval 🎭 · 🏃 Ligeirinho 🏃 · 🚲 Bike 🚲", page)
        self.assertIn('href="/static/css/home.css?v=2"', page)
        self.assertIn('value="/manifest.json"', page)
        self.assertNotIn("{{", page)
        self.assertNotIn("{%", page)
        self.assertTrue((public / "static" / "js" / "home.js").is_file())
        self.assertTrue((public / "static" / "img" / "hero-green.webp").is_file())
        headers = (public / "_headers").read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy:", headers)
        self.assertIn("max-age=3600", headers)


if __name__ == "__main__":
    unittest.main()
