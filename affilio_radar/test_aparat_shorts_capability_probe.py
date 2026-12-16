import unittest

from aparat_shorts_capability_probe import inspect_shortcut_surface, parse_aparat_cookies


class AparatShortcutCapabilityProbeTests(unittest.TestCase):
    def test_cookie_parser_accepts_authv1_and_other_cookie(self):
        cookies = parse_aparat_cookies("AuthV1=header.payload.signature; theme=dark")
        self.assertEqual({item["name"] for item in cookies}, {"AuthV1", "theme"})
        self.assertTrue(all(item["domain"] == ".aparat.com" for item in cookies))

    def test_cookie_parser_ignores_set_cookie_attributes(self):
        cookies = parse_aparat_cookies("AuthV1=header.payload.signature; Path=/; Secure; HttpOnly; theme=dark")
        self.assertEqual({item["name"] for item in cookies}, {"AuthV1", "theme"})

    def test_cookie_parser_accepts_cookie_header_prefix(self):
        cookies = parse_aparat_cookies("Cookie: AuthV1=header.payload.signature; theme=dark")
        self.assertEqual({item["name"] for item in cookies}, {"AuthV1", "theme"})

    def test_cookie_parser_rejects_missing_authv1(self):
        with self.assertRaises(ValueError):
            parse_aparat_cookies("theme=dark")

    def test_detects_shortcut_and_direct_publish_control(self):
        result = inspect_shortcut_surface(
            "https://www.aparat.com/dashboard/shortcut",
            "شورت‌کات\nدرخواست جدید\nانتشار مستقیم",
            [{"text": "شورت‌کات", "href": "https://www.aparat.com/dashboard/shortcut"}],
            ["درخواست جدید", "انتشار مستقیم"],
        )
        self.assertTrue(result["authenticated_aparat_page"])
        self.assertTrue(result["shortcut_surface_detected"])
        self.assertTrue(result["new_request_control_visible"])
        self.assertTrue(result["direct_publish_control_visible"])

    def test_login_page_is_not_authenticated(self):
        result = inspect_shortcut_surface("https://www.aparat.com/login", "ورود به حساب کاربری", [], ["ورود"])
        self.assertFalse(result["authenticated_aparat_page"])
        self.assertFalse(result["shortcut_surface_detected"])

    def test_external_host_is_not_authenticated(self):
        result = inspect_shortcut_surface("https://example.com/dashboard", "شورت‌کات", [], [])
        self.assertFalse(result["authenticated_aparat_page"])


if __name__ == "__main__":
    unittest.main()
