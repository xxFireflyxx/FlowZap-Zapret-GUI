import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from core import announcements


class AnnouncementFetchTests(unittest.TestCase):
    def test_preferred_mirror_falls_back_when_older(self):
        requests = []
        github, gitlab = announcements._urls(announcements.FILE_NAME)

        def get(url, cache):
            requests.append(url)
            if url.endswith(".sig"):
                return b"signature"
            if url == gitlab:
                return b"serial = 1"
            return b"serial = 2"

        with patch.object(announcements, "_get", side_effect=get), patch.object(
            announcements.signing, "verify_file"
        ):
            result = announcements.fetch(2, prefer_mirror=True, cache={})

        self.assertEqual(result, (2, []))
        self.assertEqual(requests, [gitlab, gitlab + ".sig", github, github + ".sig"])

    def test_signature_mismatch_discards_cached_pair(self):
        github, gitlab = announcements._urls(announcements.FILE_NAME)
        cache = {url: ("etag", b"serial = 2") for url in (github, github + ".sig")}

        with patch.object(announcements, "_get", return_value=b"serial = 2"), patch.object(
            announcements.signing, "verify_file",
            side_effect=[announcements.signing.SignatureError("bad signature"), None],
        ):
            result = announcements.fetch(cache=cache)

        self.assertEqual(result, (2, []))
        self.assertNotIn(github, cache)
        self.assertNotIn(github + ".sig", cache)

    def test_not_modified_uses_cached_bytes(self):
        url = announcements._urls(announcements.FILE_NAME)[0]
        cache = {url: ('"version-2"', b"serial = 2")}
        response = HTTPError(url, 304, "Not Modified", {}, io.BytesIO())

        with patch.object(announcements.urllib.request, "urlopen", side_effect=response) as open_url:
            result = announcements._get(url, cache)

        self.assertEqual(result, b"serial = 2")
        self.assertEqual(open_url.call_args.args[0].get_header("If-none-match"), '"version-2"')
