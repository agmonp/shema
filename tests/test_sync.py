"""2026-12-02: phone <-> PC sync on the home network.
- discovery: the PC answers "SHEMA? <pair id>" only for its own pair id (a real UDP round trip)
- the phone's heartbeat answers fast: slow parts (digest, audio folder size) come from a background cache
- only a heartbeat with the access code lists a phone as connected (not the app's code-less "ping")"""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

_TMP = tempfile.mkdtemp(prefix="shema_sync_")
os.environ["SHEMA_DATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import discovery as D          # noqa: E402
import home_listener as H      # noqa: E402


class DiscoveryTests(unittest.TestCase):
    def test_answer_only_for_own_pair_id(self):
        tok = "abc123"
        self.assertEqual(D.answer(f"SHEMA? {D.pair_id(tok)}".encode(), tok, 8770), f"SHEMA! {D.pair_id(tok)} 8770".encode())
        self.assertIsNone(D.answer(f"SHEMA? {D.pair_id('other')}".encode(), tok, 8770))
        self.assertIsNone(D.answer(b"SHEMA?", tok, 8770))
        self.assertIsNone(D.answer(b"\xff\xfe garbage", tok, 8770))

    def test_pair_id_matches_the_phone(self):
        # Finder.pairId on the phone: sha256("shema-pair:" + token) hex, first 16 chars
        import hashlib
        self.assertEqual(D.pair_id("t0k"), hashlib.sha256(b"shema-pair:t0k").hexdigest()[:16])

    def test_udp_round_trip(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        threading.Thread(target=D._responder, args=(port, lambda: "tok9", lambda m: None), daemon=True).start()
        time.sleep(0.3)
        c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        c.settimeout(2)
        try:
            c.sendto(f"SHEMA? {D.pair_id('wrong')}".encode(), ("127.0.0.1", port))
            with self.assertRaises(socket.timeout):
                c.recvfrom(256)                                  # another home's phone: no answer at all
            c.sendto(f"SHEMA? {D.pair_id('tok9')}".encode(), ("127.0.0.1", port))
            data, _ = c.recvfrom(256)
            self.assertEqual(data.decode(), f"SHEMA! {D.pair_id('tok9')} {port}")
        finally:
            c.close()


class SlowCacheTests(unittest.TestCase):
    def test_first_waits_then_cached_then_stale_while_refreshing(self):
        calls = []

        def slow():
            calls.append(1)
            time.sleep(0.4)
            return len(calls)
        name = f"t{time.time()}"
        self.assertEqual(H.slow_cached(name, slow, 0.5), 1)
        t = time.time()
        self.assertEqual(H.slow_cached(name, slow, 0.5), 1)     # fresh: no call
        self.assertLess(time.time() - t, 0.1)
        time.sleep(0.6)
        t = time.time()
        self.assertEqual(H.slow_cached(name, slow, 0.5), 1)     # stale: last value at once, refresh in background
        self.assertLess(time.time() - t, 0.1)
        time.sleep(0.6)
        self.assertEqual(H.slow_cached(name, slow, 10), 2)
        self.assertEqual(len(calls), 2)


class HeartbeatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        H.config()
        H.migrate()
        cls.token = H.config().get("token") or "t0k"
        cfg = H.config(); cfg["token"] = cls.token; H._write_config(cfg)
        from http.server import ThreadingHTTPServer

        class Remote(H.Handler):
            def _local(self):
                return False
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Remote)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def _get(self, path, token=True):
        rq = urllib.request.Request(self.base + path, headers={"X-Home-Token": self.token} if token else {})
        with urllib.request.urlopen(rq) as r:
            return json.loads(r.read())

    def test_only_a_phone_with_the_code_is_listed(self):
        st = self._get("/home/api/status?device=ping", token=False)
        self.assertIn("now_ms", st)                              # the clock still answers (reachability)
        self._get("/home/api/status?device=stranger", token=False)
        self._get("/home/api/status?device=ping")                # the app's reachability check, even with the code
        listed = lambda: {p["code"]: p["online"] for p in H.phones()}  # noqa: E731
        self.assertFalse({"ping", "stranger"} & set(listed()))
        self._get("/home/api/status?device=ph1&queued=0")
        self.assertTrue(listed().get("ph1"))
        self.assertFalse({"ping", "stranger"} & set(listed()))

    def test_remote_address_only_with_the_code(self):
        cfg = H.config(); cfg["remote"] = "100.64.1.2"; H._write_config(cfg)
        H._SLOW.pop("tailscale_ip", None)
        try:
            self.assertEqual(self._get("/home/api/status?device=ph3")["remote"], f"http://100.64.1.2:{H.PORT}")
            self.assertNotIn("remote", self._get("/home/api/status?device=ph3", token=False))
        finally:
            cfg = H.config(); cfg.pop("remote", None); H._write_config(cfg)
            H._SLOW.pop("tailscale_ip", None)

    def test_heartbeat_is_fast_after_the_first(self):
        self._get("/home/api/status?device=ph2")
        t = time.time()
        for _ in range(5):
            self._get("/home/api/status?device=ph2")
        self.assertLess((time.time() - t) / 5, 1.0)


if __name__ == "__main__":
    unittest.main()
