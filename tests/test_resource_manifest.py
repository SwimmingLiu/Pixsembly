import unittest

from skills.pixsembly.scripts.pixsembly.resource_manifest import (
    ResourceManifestError,
    compare_resource_manifests,
    normalize_resource_identity,
)


class ResourceManifestTests(unittest.TestCase):
    def _sha(self, char: str) -> str:
        return "sha256:" + char * 64

    def test_identity_removes_cache_busting_query_parameters(self) -> None:
        self.assertEqual(normalize_resource_identity("http://127.0.0.1:4173/"), "index.html")
        self.assertEqual(normalize_resource_identity("http://127.0.0.1:4173/scene"), "index.html")
        self.assertEqual(normalize_resource_identity("https://example.test/app.js?v=2"), "app.js")
        self.assertEqual(normalize_resource_identity("https://example.test/app.js?locale=zh"), "app.js?locale=zh")

    def test_declared_and_browser_resources_compare_in_both_directions(self) -> None:
        declared = [{"path": "dist/app.js", "sha256": self._sha("a"), "role": "entrypoint", "size": 1}]
        browser = [{"url": "/dist/app.js?v=123", "sha256": self._sha("a"), "content_type": "text/javascript", "status": 200, "size": 1}]
        result = compare_resource_manifests(declared, browser)
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["extra"], [])

        with self.assertRaisesRegex(ResourceManifestError, "changed"):
            compare_resource_manifests(declared, [{**browser[0], "sha256": self._sha("b")}])
        with self.assertRaisesRegex(ResourceManifestError, "changed"):
            compare_resource_manifests(
                [{**declared[0], "size": 2}],
                browser,
            )
        with self.assertRaisesRegex(ResourceManifestError, "extra"):
            compare_resource_manifests(declared, [*browser, {"url": "/dist/extra.js", "sha256": self._sha("c"), "status": 200, "size": 1}])

    def test_browser_resource_origin_is_checked_when_the_page_origin_is_known(self) -> None:
        declared = [{"path": "dist/app.js", "sha256": self._sha("a"), "role": "entrypoint", "size": 1}]
        browser = [{"url": "https://evil.example/dist/app.js", "sha256": self._sha("a"), "content_type": "text/javascript", "size": 1}]
        with self.assertRaisesRegex(ResourceManifestError, "unexpected_origins"):
            compare_resource_manifests(declared, browser, allowed_origins=["https://app.example"])

        declared_remote = [{"path": "https://cdn.example/dist/app.js", "sha256": self._sha("a"), "role": "entrypoint", "size": 1}]
        with self.assertRaisesRegex(ResourceManifestError, "changed"):
            compare_resource_manifests(
                declared_remote,
                [{"url": "https://other.example/dist/app.js", "sha256": self._sha("a"), "content_type": "text/javascript", "size": 1}],
                allowed_origins=["https://other.example"],
            )

    def test_resource_size_is_required_even_when_the_checksum_matches(self) -> None:
        with self.assertRaisesRegex(ResourceManifestError, "byte size"):
            compare_resource_manifests(
                [{"path": "app.js", "sha256": self._sha("a"), "role": "script", "size": 3}],
                [{"url": "/app.js", "sha256": self._sha("a"), "content_type": "text/javascript"}],
            )

    def test_production_comparison_requires_an_allowed_origin(self) -> None:
        with self.assertRaisesRegex(ResourceManifestError, "allowed origin"):
            compare_resource_manifests(
                [{"path": "app.js", "sha256": self._sha("a"), "role": "script", "size": 3}],
                [{"url": "/app.js", "sha256": self._sha("a"), "content_type": "text/javascript", "size": 3}],
                require_allowed_origin=True,
            )


if __name__ == "__main__":
    unittest.main()
