from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from backend.app.infrastructure.settings import get_identity_trusted_proxies
from backend.app.services.identity_confirmation import (
    IdentityConfirmationService,
    InMemoryIdentityConfirmationSender,
)


class IdentityOriginResolutionTests(unittest.TestCase):
    def _service(
        self, trusted: frozenset[str] = frozenset()
    ) -> IdentityConfirmationService:
        return IdentityConfirmationService(
            "unused",
            InMemoryIdentityConfirmationSender(),
            environment_id="origin-unit",
            release_identity="test-release",
            origin_secret="test-origin-secret",
            trusted_proxy_addresses=trusted,
        )

    def test_direct_client_ignores_forged_forwarded_header(self) -> None:
        self.assertEqual(
            self._service().resolve_origin(
                direct_ip="198.51.100.10",
                forwarded_for="203.0.113.10",
            ),
            "198.51.100.10",
        )

    def test_trusted_proxy_chain_resolves_ipv4_client(self) -> None:
        service = self._service(frozenset({"127.0.0.1", "10.0.0.2", "10.0.0.3"}))
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="198.51.100.10, 10.0.0.2, 10.0.0.3",
            ),
            "198.51.100.10",
        )

    def test_forged_leftmost_value_cannot_override_nearest_untrusted_hop(self) -> None:
        service = self._service(frozenset({"127.0.0.1"}))
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="203.0.113.99, 198.51.100.10",
            ),
            "198.51.100.10",
        )

    def test_missing_invalid_and_all_trusted_chains_fail_closed_to_peer(self) -> None:
        service = self._service(frozenset({"127.0.0.1", "10.0.0.2"}))
        self.assertEqual(
            service.resolve_origin(direct_ip="127.0.0.1", forwarded_for=None),
            "127.0.0.1",
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="198.51.100.10, not-an-ip",
            ),
            "127.0.0.1",
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="10.0.0.2",
            ),
            "127.0.0.1",
        )

    def test_ipv6_is_normalized_and_supported(self) -> None:
        service = self._service(frozenset({"::1", "2001:db8::2"}))
        self.assertEqual(
            service.resolve_origin(
                direct_ip="0:0:0:0:0:0:0:1",
                forwarded_for="2001:db8::7, 2001:0db8:0:0:0:0:0:2",
            ),
            "2001:db8::7",
        )

    def test_x_real_ip_is_not_part_of_backend_origin_contract(self) -> None:
        self.assertEqual(
            self._service(frozenset({"127.0.0.1"})).resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for=None,
            ),
            "127.0.0.1",
        )

    def test_trusted_proxy_configuration_is_normalized_and_rejects_invalid_values(
        self,
    ) -> None:
        with patch.dict(
            os.environ,
            {"SGI_IDENTITY_TRUSTED_PROXIES": " 127.0.0.1, 2001:0db8:0:0:0:0:0:1 "},
            clear=False,
        ):
            self.assertEqual(
                get_identity_trusted_proxies(),
                frozenset({"127.0.0.1", "2001:db8::1"}),
            )
        with patch.dict(
            os.environ,
            {"SGI_IDENTITY_TRUSTED_PROXIES": "127.0.0.1/not-an-address"},
            clear=False,
        ):
            with self.assertRaisesRegex(RuntimeError, "only IP addresses"):
                get_identity_trusted_proxies()


if __name__ == "__main__":
    unittest.main()
