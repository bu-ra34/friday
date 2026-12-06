"""spotify.py liste düzenleme araçları: gerçek Spotify'a hiç gidilmez (_api sahte)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import spotify  # noqa: E402

LISTS = [{"id": "L1", "name": "FRIDAY", "owner": {"id": "me"}},
         {"id": "L2", "name": "Gece gereksiz dertlere girmelik", "owner": {"id": "me"}},
         {"id": "L9", "name": "SAVAŞ", "owner": {"id": "aslan"}}]


class FakeApi:
    def __init__(self, items_404=False, deny=False):
        self.calls, self.items_404, self.deny = [], items_404, deny

    def __call__(self, method, path, body=None, **params):
        self.calls.append((method, path, body))
        if path == "/me":
            return {"id": "me"}
        if path == "/me/playlists" and method == "GET":
            return {"items": LISTS}
        if path == "/me/playlists" and method == "POST":
            return {"id": "NEW", "name": body["name"]}
        if path == "/search":
            q = params["q"]
            if "yok" in q:
                return {"tracks": {"items": []}}
            artist, _, name = q.partition(" - ")
            return {"tracks": {"items": [{"uri": f"spotify:track:{name}", "name": name, "artists": [{"name": artist}]}]}}
        if path.endswith("/items"):
            if self.deny:
                raise RuntimeError("Spotify 403: Insufficient client scope")
            if self.items_404:
                raise RuntimeError("Spotify 404: not found")
            return {}
        if path.endswith("/tracks"):
            return {}
        raise AssertionError(path)


class TestPlaylists(unittest.TestCase):
    def setUp(self):
        self.real = spotify._api
        self.addCleanup(setattr, spotify, "_api", self.real)

    def use(self, **kw):
        spotify._api = FakeApi(**kw)
        return spotify._api

    def test_add_with_misspelled_name(self):
        api = self.use()
        out = spotify.spotify_add_to_playlist("FRIDAD", "Amo988 - Anlat Anlat; KAVAK - 58; Biri - yok")
        self.assertIn("'FRIDAY' listesine 2 şarkı eklendi", out)
        self.assertIn("Bulunamayanlar: Biri - yok", out)
        post = [c for c in api.calls if c[0] == "POST"]
        self.assertEqual(post, [("POST", "/playlists/L1/items",
                                 {"uris": ["spotify:track:Anlat Anlat", "spotify:track:58"]})])

    def test_others_playlist_not_used(self):
        self.use()
        self.assertIn("bulunamadı", spotify.spotify_add_to_playlist("SAVAŞ", "A - B"))

    def test_old_tracks_endpoint_fallback(self):
        api = self.use(items_404=True)
        self.assertIn("eklendi", spotify.spotify_add_to_playlist("friday", "A - B"))
        self.assertIn(("POST", "/playlists/L1/tracks", {"uris": ["spotify:track:B"]}), api.calls)

    def test_missing_scope_explains_relogin(self):
        self.use(deny=True)
        self.assertIn("python spotify.py", spotify.spotify_add_to_playlist("FRIDAY", "A - B"))

    def test_create_private_with_songs(self):
        api = self.use()
        out = spotify.spotify_create_playlist("Spor", "A - B; C - D")
        self.assertIn("'Spor' listesi oluşturuldu, 2 şarkı eklendi", out)
        self.assertIn(("POST", "/me/playlists", {"name": "Spor", "public": False, "description": "FRIDAY oluşturdu"}),
                      api.calls)

    def test_scope_requested(self):
        self.assertIn("playlist-modify-private", spotify.SCOPES)

    def test_quiet_login_and_empty_artists(self):
        spotify.QUIET.on = True
        try:
            with self.assertRaises(RuntimeError):
                spotify.login()
        finally:
            spotify.QUIET.on = False
        self.assertEqual(spotify._artist_names({"artists": []}), "Bilinmeyen")
        self.assertEqual(spotify._artist_names({}), "Bilinmeyen")


if __name__ == "__main__":
    unittest.main()
