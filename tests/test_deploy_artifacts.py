import re
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]


def loopback_private(listeners, port):
    matching = [x for x in listeners if x.rsplit(":", 1)[-1] == str(port)]
    return bool(matching) and all(
        re.match(r"^(127\.0\.0\.1|\[::1\]):", x) for x in matching
    )


class DeploymentArtifactTests(unittest.TestCase):
    def test_all_nginx_generators_have_approved_entry_routes(self):
        for name in (
            "prepare-nginx-candidate.ps1",
            "prepare-https-certificate.ps1",
            "publish-sgi-release.ps1",
        ):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("location = / {\n        return 308 /sgi;", text)
            self.assertRegex(
                text,
                r"location = /sgi \{\s+proxy_pass http://127\.0\.0\.1:3000;",
            )
            self.assertNotIn("location = /sgi {\n        return 308 /sgi/;", text)
            self.assertIn("location ^~ /sgi/ {\n        proxy_pass http://127.0.0.1:3000;", text)

    def test_postcheck_uses_exact_loopback_allowlist(self):
        text = (ROOT / "SGI-pos-check-publicacao.ps1").read_text(encoding="utf-8")
        self.assertIn(r"/^(127\.0\.0\.1|\[::1\]):/", text)

    def test_listener_fixtures(self):
        self.assertTrue(loopback_private(["127.0.0.1:3000"], 3000))
        self.assertTrue(loopback_private(["127.0.0.1:8000"], 8000))
        self.assertTrue(loopback_private(["[::1]:3000"], 3000))
        self.assertTrue(loopback_private(["[::1]:8000"], 8000))
        self.assertFalse(loopback_private(["0.0.0.0:3000"], 3000))
        self.assertFalse(loopback_private(["[::]:8000"], 8000))
        self.assertFalse(loopback_private(["203.0.113.10:3000"], 3000))
        self.assertFalse(loopback_private([], 3000))
        self.assertFalse(loopback_private(["127.0.0.1:3000", "0.0.0.0:3000"], 3000))


if __name__ == "__main__":
    unittest.main()
