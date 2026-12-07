"""Static release-contract checks; no registry, VPS, or secret is contacted."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class DeliveryContractTests(unittest.TestCase):
    def test_production_compose_uses_only_immutable_images_and_native_database(self) -> None:
        compose = (ROOT / "deployment/production/compose.yaml").read_text(encoding="utf-8")
        self.assertNotIn("postgres:", compose)
        self.assertNotIn("build:", compose)
        self.assertIn("host.docker.internal:172.30.0.1", compose)
        self.assertIn("172.30.0.0/24", compose)
        self.assertIn("127.0.0.1:13000:3000", compose)
        self.assertIn("127.0.0.1:18000:18000", compose)
        self.assertIn("api-proxy:", compose)
        self.assertIn("nginx@sha256:", compose)
        for variable in ("SGI_API_IMAGE", "SGI_WORKER_IMAGE", "SGI_MIGRATIONS_IMAGE", "SGI_FRONTEND_IMAGE"):
            self.assertIn("${" + variable, compose)
        self.assertTrue((ROOT / "deployment/production/synthetic-release.env.example").is_file())

    def test_api_proxy_preserves_bff_namespace_compatibility(self) -> None:
        proxy = (ROOT / "deployment/production/nginx-api-proxy.conf").read_text(encoding="utf-8")
        self.assertIn("location ^~ /academic/catalog/", proxy)
        self.assertIn("proxy_pass http://api:8000/academic/;", proxy)
        self.assertIn("location ^~ /academic/validator-catalog/", proxy)
        self.assertIn("proxy_pass http://api:8000/academic/validators/courses/;", proxy)

    def test_deploy_helper_is_explicit_and_never_restores_automatically(self) -> None:
        helper = (ROOT / "deployment/production/deploy.sh").read_text(encoding="utf-8")
        self.assertIn("--authorization-id", helper)
        self.assertIn("--execute", helper)
        self.assertIn("flock -n", helper)
        self.assertIn("pg_dump --format=custom", helper)
        self.assertIn("sha256sum", helper)
        self.assertIn("nginx -t", helper)
        self.assertIn("--no-deps api api-proxy worker frontend", helper)
        self.assertIn("SGI_NGINX_ACTIVE_LINK", helper)
        self.assertIn("pg_restore --list", helper)
        self.assertIn("systemctl disable sgi-worker.service sgi-api.service sgi-web.service", helper)
        self.assertIn("require_not_enabled sgi-worker.service; require_not_enabled sgi-api.service; require_not_enabled sgi-web.service", helper)
        self.assertNotIn("\nflyway undo", helper)

    def test_publisher_gates_exact_ci_jobs_and_checks_out_sha(self) -> None:
        workflow = (ROOT / ".github/workflows/publish-ghcr.yml").read_text(encoding="utf-8")
        for job_name in (
            "Backend tests (PostgreSQL/Flyway)",
            "Frontend tests, TypeScript and build",
            "Secret scan",
            "Container configuration",
        ):
            self.assertIn(job_name, workflow)
        self.assertIn("ref: ${{ env.RELEASE_SHA }}", workflow)
        self.assertIn("packages: write", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("toLowerCase", workflow)
        self.assertIn("Verify published image provenance", workflow)
        self.assertIn(".Image.Config.Labels", workflow)
        self.assertIn("provenance image=", workflow)
        self.assertIn('"architecture"[[:space:]]*', workflow)
        self.assertIn("release-manifest", workflow)
