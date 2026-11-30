"""Shema Pro on the PC (server/plan.py): trial, a paired phone's Pro, the website licence key (Polar mocked)."""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import plan  # noqa: E402


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self._org, self._val = plan.POLAR_ORG_ID, plan._validate
        plan.init(self.d, registry=False)
        self.answers = {"GOOD": ("granted", None, None), "BAD": ("unknown", None, "key not found")}
        self.net = True
        plan._validate = lambda k: self.answers[k] if self.net else ("offline", None, "no net")

    def tearDown(self):
        plan.POLAR_ORG_ID, plan._validate = self._org, self._val

    def _edit(self, **kv):
        st = json.loads((self.d / "plan.json").read_text())
        st.update(kv)
        (self.d / "plan.json").write_text(json.dumps(st))
        plan._forget_cache()

    def _age(self, days):
        self._edit(first_run=(datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S"))

    def test_trial_then_locked(self):
        i = plan.info()
        self.assertEqual((i["state"], i["days_left"]), ("trial", 14))
        self._age(15)
        self.assertEqual(plan.info()["state"], "locked")
        self.assertFalse(plan.allowed())

    def test_phone_pro_opens_the_pc_but_is_not_sent_back(self):
        self._age(15)
        plan.phone_pro("pixel", "1")
        i = plan.info()
        self.assertEqual((i["state"], i["source"], i["home_pro"]), ("pro", "phone", False))
        plan.phone_pro("pixel", "0")
        self.assertEqual(plan.info()["state"], "locked")

    def test_old_phone_report_expires(self):
        self._age(15)
        self._edit(phones={"pixel": (datetime.now() - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%S")})
        self.assertEqual(plan.info()["state"], "locked")

    def test_licence_key(self):
        self._age(15)
        plan.POLAR_ORG_ID = "org"
        self.assertFalse(plan.check_key("BAD", force=True)["ok"])
        self.assertFalse(plan.info()["key_set"])
        self.assertTrue(plan.check_key("GOOD", force=True)["ok"])
        i = plan.info()
        self.assertEqual((i["state"], i["source"], i["home_pro"]), ("pro", "licence", True))
        self.net = False                                   # offline: a good key stays good for a week
        plan.check_key(force=True)
        self.assertEqual(plan.info()["state"], "pro")
        self._edit(key_ok_at=time.time() - 8 * 86400)
        self.assertEqual(plan.info()["state"], "locked")
        self.net = True                                    # the subscription was cancelled
        self.answers["GOOD"] = ("revoked", None, None)
        plan.check_key(force=True)
        self.assertEqual(plan.info()["state"], "locked")
        plan.remove_key()
        self.assertFalse(plan.info()["key_set"])

    def test_no_store_configured(self):
        plan.POLAR_ORG_ID = ""
        plan._validate = self._val
        self.assertFalse(plan.check_key("ANY", force=True)["ok"])


if __name__ == "__main__":
    unittest.main()
