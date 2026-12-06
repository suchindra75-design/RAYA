import unittest
from unittest import mock

from actions import youtube_video as yt


class TrendingTests(unittest.TestCase):
    def test_uses_a_web_search_not_the_retired_page(self):
        with mock.patch("actions.web_search._search", return_value="1. Some AI video\n2. Another") as s, \
                mock.patch.object(yt.requests if yt._REQUESTS_OK else yt, "get", create=True) as get:
            out = yt._handle_trending({"action": "trending", "region": "IN", "query": "AI"}, None, None)
        s.assert_called_once_with("trending AI videos on YouTube this week in India")
        get.assert_not_called()
        self.assertIn("Some AI video", out)
        self.assertNotIn("Try searching to get started", out)

    def test_defaults_to_india_and_all_topics(self):
        with mock.patch("actions.web_search._search", return_value="results") as s:
            yt._handle_trending({}, None, None)
        s.assert_called_once_with("top trending YouTube videos this week in India")

    def test_says_so_when_nothing_is_found(self):
        with mock.patch("actions.web_search._search", side_effect=RuntimeError("offline")):
            out = yt._handle_trending({"region": "us"}, None, None)
        self.assertIn("couldn't find", out)


if __name__ == "__main__":
    unittest.main()
