import json
import unittest

import httpx

from paprika_mcp.index_store import CloudflareKVIndexStore, MemoryIndexStore, _Cipher, account_id

SECRET = "s" * 40
RECIPES = {"R1": {"uid": "R1", "name": "Secret Family Stew", "_ingredients": "1 cup love"}}


class CipherTests(unittest.TestCase):
    def test_round_trip_and_isolation(self):
        cipher = _Cipher(SECRET)
        blob = cipher.encrypt("acct-a", RECIPES)
        self.assertNotIn(b"Stew", blob)
        self.assertEqual(cipher.decrypt("acct-a", blob), RECIPES)
        self.assertIsNone(cipher.decrypt("acct-b", blob))  # another account's key
        self.assertIsNone(_Cipher("t" * 40).decrypt("acct-a", blob))  # another server secret
        self.assertIsNone(cipher.decrypt("acct-a", b"garbage"))

    def test_account_id_is_stable_case_insensitive_and_secret_bound(self):
        self.assertEqual(account_id(SECRET, " Me@Example.com"), account_id(SECRET, "me@example.com"))
        self.assertNotEqual(account_id(SECRET, "me@example.com"), account_id("t" * 40, "me@example.com"))
        self.assertNotIn("example", account_id(SECRET, "me@example.com"))

    def test_workflow_format_reads_legacy_checkpoint(self):
        old = _Cipher(SECRET).encrypt("acct-a", RECIPES)
        upgraded = _Cipher("i" * 40, legacy_secret=SECRET, workflow_format=True)
        self.assertEqual(upgraded.decrypt("acct-a", old), RECIPES)
        blob = upgraded.encrypt("acct-a", RECIPES)
        self.assertTrue(blob.startswith(b"RIX2"))
        self.assertNotIn(b"Stew", blob)
        self.assertEqual(upgraded.decrypt("acct-a", blob), RECIPES)
        self.assertIsNone(upgraded.decrypt("acct-b", blob))


class MemoryStoreTests(unittest.TestCase):
    def test_save_load_delete(self):
        store = MemoryIndexStore(SECRET)
        self.assertIsNone(store.load("a"))
        store.save("a", RECIPES)
        self.assertEqual(store.load("a"), RECIPES)
        store.delete("a")
        self.assertIsNone(store.load("a"))


class CloudflareKVStoreTests(unittest.TestCase):
    def setUp(self):
        self.kv = {}
        self.requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            key = request.url.path.rsplit("/", 1)[-1]
            if request.method == "PUT":
                self.kv[key] = request.content
                return httpx.Response(200, json={"success": True})
            if request.method == "GET":
                return httpx.Response(200, content=self.kv[key]) if key in self.kv else httpx.Response(404)
            if request.method == "DELETE":
                self.kv.pop(key, None)
                return httpx.Response(200, json={"success": True})
            return httpx.Response(405)

        self.store = CloudflareKVIndexStore(
            secret=SECRET, cf_account_id="CF", namespace_id="NS", api_token="TOKEN", ttl_seconds=123,
            http=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    def test_put_get_delete_against_kv_api(self):
        account = account_id(SECRET, "me@example.com")
        self.assertIsNone(self.store.load(account))
        self.store.save(account, RECIPES)
        put = self.requests[-1]
        self.assertEqual(put.url.path, f"/client/v4/accounts/CF/storage/kv/namespaces/NS/values/recipe-index-v1-{account}")
        self.assertEqual(put.url.params["expiration_ttl"], "123")
        self.assertNotIn(b"Stew", put.content)
        self.assertNotIn(b"example", put.content)
        self.assertEqual(self.store.load(account), RECIPES)
        self.store.delete(account)
        self.assertIsNone(self.store.load(account))
        self.store.delete(account)  # deleting twice is fine

    def test_unreadable_value_is_treated_as_absent(self):
        self.kv["recipe-index-v1-acct"] = b"not encrypted"
        self.assertIsNone(self.store.load("acct"))

    def test_reads_workflow_progress(self):
        self.assertEqual(self.store.load_progress("acct"), -1)
        self.kv["recipe-index-progress-acct"] = json.dumps({"pending": 3}).encode()
        self.assertEqual(self.store.load_progress("acct"), 3)


if __name__ == "__main__":
    unittest.main()
