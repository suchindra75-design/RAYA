import unittest

from actions.open_app import _normalize, resolve_mac_app, web_app_url

APPS = {n.lower(): n for n in [
    "Claude", "Google Chrome", "Safari", "WhatsApp", "Notes", "Calendar", "System Settings", "Music",
    "Xcode", "Codex", "Mail", "Activity Monitor", "Photos", "Photo Booth", "Terminal", "FaceTime",
]}


class ResolveTests(unittest.TestCase):
    def test_misheard_names(self):
        for heard, real in [("Cloud", "Claude"), ("claw", "Claude"), ("cloth", "Claude"),
                            ("whats app", "WhatsApp"), ("calender", "Calendar"), ("settings", "System Settings"),
                            ("chrome", "Google Chrome"), ("the music app", "Music"), ("x code", "Xcode"),
                            ("Notes", "Notes"), ("activity monitor", "Activity Monitor"), ("Photos", "Photos")]:
            self.assertEqual(resolve_mac_app(heard, APPS), real, heard)

    def test_unknown_or_web_apps_are_not_guessed(self):
        self.assertIsNone(resolve_mac_app("Gmail", APPS), "Gmail is a website, not Mail")
        self.assertIsNone(resolve_mac_app("Instagram", APPS))
        self.assertIsNone(resolve_mac_app("knowledge base", APPS))
        self.assertEqual(web_app_url("Instagram"), "https://www.instagram.com")
        self.assertEqual(web_app_url("gmail app"), "https://mail.google.com")

    def test_aliases_match_whole_words(self):
        self.assertEqual(_normalize("knowledge"), "knowledge")
        self.assertEqual(_normalize("digital"), "digital")


if __name__ == "__main__":
    unittest.main()
