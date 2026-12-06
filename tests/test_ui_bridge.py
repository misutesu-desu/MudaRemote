"""The page bridge (mudae_core.ui_bridge). Fakes and made-up data only."""
import copy
import datetime
import json
import os
import runpy
import tempfile
import unittest
from collections import OrderedDict

from mudae_core import logs
from mudae_core.ui_bridge import UiBridge, build_schema, LogTail

# Built from parts at run time so nothing in the file looks like a token.
def _fake_token(head, mid, tail):
    return ".".join((head, mid, "fake" * 7 + tail))


TOKEN_A = _fake_token("ZmFrZWFjY291bnRvbmVmb3J0ZXN0", "AbCdEf", "AAAA")
TOKEN_B = _fake_token("ZmFrZWFjY291bnR0d29mb3J0ZXN0", "GhIjKl", "BBBB")
TOKEN_C = _fake_token("ZmFrZWFjY291bnR0aHJlZWZvcnRl", "MnOpQr", "CCCC")

SCHEMA = {"fields": {
    "token": {"type": "text", "default": "", "section": "Connection", "label": "Token"},
    "tokens": {"type": "json", "default": [], "section": "Connection", "label": "Account tokens"},
    "channel_id": {"type": "text", "default": "", "section": "Connection", "label": "Channel"},
    "roll_command": {"type": "text", "default": "wa", "section": "Rolling", "label": "Roll command"},
    "rolling": {"type": "boolean", "default": True, "section": "Rolling", "label": "Rolling"},
    "min_kakera": {"type": "number", "default": 100, "section": "Claiming", "label": "Minimum kakera"},
    "loot_mode": {"type": "text", "default": "off", "section": "Kakera Loot", "label": "Loot",
                  "choices": {"off": "Off", "kl": "$kl", "scrap": "Scrap"}},
    "kl_amount": {"type": "number", "default": 0, "section": "Kakera Loot", "label": "$kl amount",
                  "visible_when": {"field": "loot_mode", "equals": "kl"}},
    "wishlist": {"type": "json", "default": [], "section": "Wishlist and Farming", "label": "Wishlist"},
    "fast_setup": {"type": "boolean", "default": True, "section": "Rolling", "label": "Fast setup"},
    "fast_setup_round": {"type": "number", "default": 0, "section": "Rolling", "label": "Fast Setup Round",
                         "widget": "send_again"},
    "perk10_now_round": {"type": "number", "default": 0, "section": "Spheres and Emoji", "label": "Perk10 Now Round",
                         "widget": "request_now"},
}}


class FakeStore:
    def __init__(self, profiles=None, tokens=None):
        self.profiles = profiles if profiles is not None else OrderedDict()
        self.tokens = tokens if tokens is not None else {}
        self.saves = 0
        self.broken = False

    def load(self):
        if self.broken:
            raise OSError("unreadable")
        return copy.deepcopy(self.profiles), copy.deepcopy(self.tokens)

    def save(self, profiles, tokens):
        self.saves += 1
        self.profiles = copy.deepcopy(profiles)
        self.tokens = copy.deepcopy(tokens)


class FakeRuntime:
    def __init__(self):
        self.active = {}
        self.service = "STOPPED"
        self.started = []
        self.stopped = []
        self.applied = []

    def start(self, profiles, tokens):
        self.started.append((copy.deepcopy(profiles), copy.deepcopy(tokens)))

    def stop(self, names):
        self.stopped.append(names)

    def apply_live(self, name, data, tokens):
        self.applied.append((name, data, list(tokens)))
        return True

    def snapshot(self):
        return {"service": self.service, "active": dict(self.active)}


def stored_profile(**values):
    data = OrderedDict(tokens=[], channel_id="", roll_command="wa")
    data.update(values)
    return data


MAIN, NIGHT = "Main garden", "Night shift"


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ui-bridge-test-")
        self.log_path = os.path.join(self.dir, "interface.log")
        self.store = FakeStore(OrderedDict((
            (MAIN, stored_profile(min_kakera=250, wishlist=["Rem"], loot_mode="kl", kl_amount=500, tokens=[TOKEN_B])),
            (NIGHT, stored_profile()),
        )), {MAIN: TOKEN_A})
        self.runtime = FakeRuntime()
        self.bridge = UiBridge(self.store, self.runtime, schema=SCHEMA, app_version="5.3.11-test",
                               logs_path=self.log_path, state_dir=self.dir)

    def call(self, method, **params):
        reply = json.loads(self.bridge.call(json.dumps({"v": 1, "id": 7, "method": method, "params": params})))
        self.assertEqual(reply["id"], 7)
        return reply

    def ok(self, method, **params):
        reply = self.call(method, **params)
        self.assertTrue(reply["ok"], reply)
        return reply["result"]

    def everything_the_page_saw(self):
        seen = []
        for method, params in (("profiles.list", {}), ("schema.get", {}), ("runtime.status", {}),
                               ("profile.get", {"id": MAIN}), ("profile.get", {"id": NIGHT}),
                               ("logs.query", {}), ("profile.export", {"id": MAIN})):
            seen.append(self.bridge.call(json.dumps({"id": 1, "method": method, "params": params})))
        seen.append(json.dumps(self.bridge.poll()))
        return "\n".join(seen)


class SchemaAndProfileTests(BridgeCase):
    def test_hello_lists_capabilities_and_no_token_getter(self):
        info = self.ok("hello", client="android")
        self.assertEqual(info["api"], 1)
        self.assertIn("profile.save", info["capabilities"])
        self.assertFalse([m for m in info["capabilities"] if m.startswith("secrets.get")])

    def test_schema_drops_token_keys_and_keeps_choice_order_and_visible_when(self):
        schema = self.ok("schema.get")
        self.assertNotIn("token", schema["fields"])
        self.assertNotIn("tokens", schema["fields"])
        self.assertEqual(schema["fields"]["loot_mode"]["choice_order"], ["off", "kl", "scrap"])
        self.assertEqual(schema["fields"]["kl_amount"]["visible_when"], {"field": "loot_mode", "equals": "kl"})
        self.assertEqual(schema["fields"]["min_kakera"]["min"], 0)
        self.assertNotIn("min", schema["fields"]["fast_setup_round"])
        self.assertEqual(schema["fields"]["fast_setup_round"]["label"], "Fast setup: Send again")
        self.assertEqual(schema["fields"]["perk10_now_round"]["label"], "Upgrade perk 10 now")
        self.assertEqual([s["id"] for s in schema["sections"]][:2], ["connection", "rolling"])

    def test_profiles_are_named_and_show_last4_only(self):
        listed = self.ok("profiles.list")
        main = listed[0]
        self.assertEqual((main["id"], main["name"]), (MAIN, MAIN))
        self.assertEqual(main["role"], "main_with_alts")
        self.assertEqual([a["token"] for a in main["accounts"]], [{"set": True, "last4": "AAAA"}, {"set": True, "last4": "BBBB"}])
        self.assertEqual(listed[1]["accounts"], [{"index": 1, "label": "not signed in", "token": {"set": False, "last4": ""}}])
        # no ids or roles are written into the stored profiles
        for data in self.store.profiles.values():
            self.assertNotIn("profile_id", data)
            self.assertNotIn("account_role", data)

    def test_no_reply_or_event_ever_contains_a_token(self):
        self.ok("secrets.set", profile_id=NIGHT, slot="main", token=TOKEN_C)
        text = self.everything_the_page_saw()
        for token in (TOKEN_A, TOKEN_B, TOKEN_C):
            self.assertNotIn(token, text)
            self.assertNotIn(token[:-4], text)

    def test_save_merges_and_keeps_keys_the_page_never_sent(self):
        got = self.ok("profile.get", id=MAIN)
        self.assertNotIn("tokens", got["values"])
        result = self.ok("profile.save", id=MAIN, revision=got["revision"], patch={"min_kakera": 300}, unset=[])
        self.assertEqual(result["applied"], "stored")
        stored = self.store.profiles[MAIN]
        self.assertEqual(stored["min_kakera"], 300)
        self.assertEqual(stored["wishlist"], ["Rem"])
        self.assertEqual(stored["kl_amount"], 500)
        self.assertEqual(stored["tokens"], [TOKEN_B])
        self.assertEqual(self.store.tokens[MAIN], TOKEN_A)

    def test_unset_returns_a_key_to_its_default(self):
        got = self.ok("profile.get", id=MAIN)
        self.ok("profile.save", id=MAIN, revision=got["revision"], patch={}, unset=["kl_amount"])
        self.assertNotIn("kl_amount", self.store.profiles[MAIN])

    def test_stale_revision_is_a_conflict(self):
        got = self.ok("profile.get", id=MAIN)
        self.ok("profile.save", id=MAIN, revision=got["revision"], patch={"min_kakera": 1}, unset=[])
        reply = self.call("profile.save", id=MAIN, revision=got["revision"], patch={"min_kakera": 2}, unset=[])
        self.assertEqual(reply["error"]["code"], "conflict")
        self.assertEqual(self.store.profiles[MAIN]["min_kakera"], 1)

    def test_invalid_values_and_token_keys_are_refused(self):
        rev = self.ok("profile.get", id=MAIN)["revision"]
        reply = self.call("profile.save", id=MAIN, revision=rev,
                          patch={"min_kakera": "lots", "loot_mode": "nope", "tokens": [TOKEN_C], "bogus": 1}, unset=[])
        self.assertEqual(reply["error"]["code"], "invalid")
        self.assertEqual(set(reply["error"]["fields"]), {"min_kakera", "loot_mode", "tokens", "bogus"})
        self.assertEqual(self.store.saves, 0)

    def test_running_profile_is_applied_live(self):
        self.runtime.active = {MAIN: 2}
        self.runtime.service = "RUNNING"
        rev = self.ok("profile.get", id=MAIN)["revision"]
        result = self.ok("profile.save", id=MAIN, revision=rev, patch={"rolling": False}, unset=[])
        self.assertEqual(result["applied"], "live")
        name, data, tokens = self.runtime.applied[-1]
        self.assertEqual(name, MAIN)
        self.assertNotIn("tokens", data)
        self.assertEqual(tokens, [TOKEN_A, TOKEN_B])

    def test_create_duplicate_rename_delete_by_name(self):
        made = self.ok("profile.create", name="Spare")
        self.assertEqual(made["id"], "Spare")
        self.assertEqual(self.call("profile.create", name="spare")["error"]["code"], "invalid")
        dup = self.ok("profile.duplicate", id=MAIN, name="Main copy")
        self.assertEqual(dup["id"], "Main copy")
        self.assertEqual(len(dup["accounts"]), 2)
        renamed = self.ok("profile.rename", id=MAIN, name="Main renamed")
        self.assertEqual((renamed["id"], renamed["previous_id"]), ("Main renamed", MAIN))
        self.assertEqual(list(self.store.profiles)[0], "Main renamed")   # order kept
        self.assertEqual(self.store.tokens["Main renamed"], TOKEN_A)     # tokens move with the name
        self.assertNotIn(MAIN, self.store.tokens)
        self.assertEqual(self.call("profile.get", id=MAIN)["error"]["code"], "not_found")
        self.ok("profile.delete", id="Spare")
        self.assertNotIn("Spare", self.store.profiles)
        self.runtime.active = {"Main renamed": 1}
        self.assertEqual(self.call("profile.delete", id="Main renamed")["error"]["code"], "busy")
        self.assertEqual(self.call("profile.rename", id="Main renamed", name="Other")["error"]["code"], "busy")

    def test_last_profile_cannot_be_deleted(self):
        self.ok("profile.delete", id=NIGHT)
        self.assertEqual(self.call("profile.delete", id=MAIN)["error"]["code"], "invalid")

    def test_actions_raise_the_counters_this_branch_has(self):
        result = self.ok("profile.action", id=MAIN, action="fast_setup_again")
        self.assertTrue(result["queued"])
        self.assertEqual(self.store.profiles[MAIN]["fast_setup_round"], 1)
        self.assertTrue(self.store.profiles[MAIN]["fast_setup"])
        self.ok("profile.action", id=NIGHT, action="perk10_now")
        self.assertEqual(self.store.profiles[NIGHT]["perk10_now_round"], 1)
        for unknown in ("give_kakera_now", "give_spheres_now", "nope"):
            self.assertEqual(self.call("profile.action", id=MAIN, action=unknown)["error"]["code"], "invalid")

    def test_export_has_no_tokens(self):
        exported = self.ok("profile.export", id=MAIN)
        data = json.loads(exported["json"])[MAIN]
        self.assertNotIn("tokens", data)
        self.assertNotIn(TOKEN_A, exported["json"])

    def test_unreadable_storage_changes_nothing(self):
        self.store.broken = True
        reply = self.call("profile.create", name="Never")
        self.assertEqual(reply["error"]["code"], "storage")
        self.assertEqual(self.store.saves, 0)

    def test_import_presets_moves_tokens_to_the_store(self):
        text = json.dumps({"Imported": {"roll_command": "ha", "token": TOKEN_C, "min_kakera": 50}})
        self.assertEqual(self.ok("presets.import_text", text=text)["imported"], ["Imported"])
        stored = self.store.profiles["Imported"]
        self.assertNotIn("token", stored)
        self.assertEqual(self.store.tokens["Imported"], TOKEN_C)
        self.assertEqual(stored["rolling"], True)


class SecretTests(BridgeCase):
    def test_set_main_add_alt_replace_and_remove(self):
        out = self.ok("secrets.set", profile_id=NIGHT, slot="main", token=TOKEN_C)
        self.assertEqual(out, {"index": 1, "token": {"set": True, "last4": "CCCC"}, "restart_needed": False})
        self.assertEqual(self.store.tokens[NIGHT], TOKEN_C)
        self.assertEqual(self.ok("secrets.set", profile_id=NIGHT, slot="alt", token=TOKEN_B)["index"], 2)
        self.assertEqual(self.store.profiles[NIGHT]["tokens"], [TOKEN_B])
        self.assertEqual(self.call("secrets.set", profile_id=NIGHT, slot="alt", token=TOKEN_C)["error"]["code"], "invalid")
        self.ok("secrets.remove", profile_id=NIGHT, index=1)
        self.assertEqual(self.store.tokens[NIGHT], TOKEN_B)   # the first alt becomes the main
        self.assertEqual(self.store.profiles[NIGHT]["tokens"], [])

    def test_replacing_the_main_drops_the_old_main(self):
        # The bar replaces the main; the old main must not turn into alt 1 (it came back on clear).
        self.ok("secrets.set", profile_id=MAIN, slot="main", index=1, token=TOKEN_C)
        self.assertEqual(self.store.tokens[MAIN], TOKEN_C)
        self.assertEqual(self.store.profiles[MAIN]["tokens"], [TOKEN_B])
        self.ok("secrets.remove", profile_id=MAIN, index=1)
        self.assertEqual(self.store.tokens[MAIN], TOKEN_B)
        self.assertEqual(self.store.profiles[MAIN]["tokens"], [])
        self.ok("secrets.remove", profile_id=MAIN, index=1)
        self.assertNotIn(MAIN, self.store.tokens)

    def test_not_a_token_is_refused(self):
        for bad in ("short", "has spaces in it that are long enough", "AQAAANCMnd8BFdERjHoAwE" + "x" * 30):
            reply = self.call("secrets.set", profile_id=NIGHT, slot="main", token=bad)
            self.assertEqual(reply["error"]["code"], "invalid", bad)

    def test_add_alts_appends_in_order_all_or_none(self):
        out = self.ok("secrets.add_alts", profile_id=MAIN, text="  {}\n, ".format(TOKEN_C))
        self.assertEqual((out["added"], out["accounts"]), (1, 3))
        self.assertEqual(self.store.profiles[MAIN]["tokens"], [TOKEN_B, TOKEN_C])
        fresh = "Zm" + "q" * 40 + ".abcdef.ghijklmnop"
        for tokens, wanted in (([fresh, fresh], "pasted twice"), ([TOKEN_A], "main token"),
                               ([fresh, TOKEN_B], "Entry 2 is already an alt"), (["short"], "does not look like a token"),
                               ([], "at least one")):
            reply = self.call("secrets.add_alts", profile_id=MAIN, tokens=tokens)
            self.assertIn(wanted, reply["error"]["message"])
            for secret in (TOKEN_A, TOKEN_B, fresh):
                self.assertNotIn(secret, json.dumps(reply))
        self.assertIn("main", self.call("secrets.add_alts", profile_id=NIGHT, tokens=[TOKEN_C])["error"]["message"])

    def test_reveal_returns_the_main_only(self):
        self.assertEqual(self.ok("secrets.reveal", profile_id=MAIN), {"index": 1, "token": TOKEN_A})
        self.assertEqual(self.ok("secrets.reveal", profile_id=NIGHT), {"index": 1, "token": ""})
        for pid in ("nope", "", None):
            reply = self.call("secrets.reveal", profile_id=pid)
            self.assertEqual(reply["error"]["code"], "not_found")
        seen = self.everything_the_page_saw()
        self.assertNotIn(TOKEN_A, seen)
        self.assertNotIn(TOKEN_A, self.ok("presets.export_text")["text"])

    def test_secrets_file_import_answers_counts_only(self):
        text = json.dumps({NIGHT: [TOKEN_C], MAIN: "AQAAANCMnd8BFdER" + "y" * 40})
        reply = self.call("secrets.import_text", text=text)
        self.assertEqual(reply["result"], {"imported": 1, "encrypted_skipped": 1, "invalid": 0})
        self.assertEqual(self.store.tokens[NIGHT], TOKEN_C)
        self.assertNotIn(TOKEN_C, json.dumps(reply))


class PresetsTxtTests(BridgeCase):
    def test_export_one_and_all_as_txt_without_tokens_and_import_it_back(self):
        one = self.ok("presets.export_text", id=MAIN)
        self.assertEqual((one["name"], one["count"]), ("MudaRemote-preset-Main garden.txt", 1))
        data = json.loads(one["text"])
        self.assertNotIn("tokens", data[MAIN])
        self.assertEqual(data[MAIN]["min_kakera"], 250)
        every = self.ok("presets.export_text")
        self.assertEqual(every["name"], "MudaRemote-presets.txt")
        self.assertEqual(list(json.loads(every["text"])), [MAIN, NIGHT])
        renamed = one["text"].replace('"Main garden"', '"Copy of main"', 1)
        self.assertEqual(self.ok("presets.import_text", text=renamed)["imported"], ["Copy of main"])
        self.assertEqual(self.ok("profile.get", id="Copy of main")["values"]["min_kakera"], 250)
        self.ok("presets.import_text", text=one["text"])
        main = [p for p in self.ok("profiles.list") if p["name"] == MAIN][0]
        self.assertEqual(len(main["accounts"]), 2, "re-importing never drops the tokens it does not carry")


class SettingsParityTests(unittest.TestCase):
    """Every setting of this branch's generated schema reaches a page section."""

    def test_every_generated_field_is_in_a_page_section(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = tempfile.mkdtemp(prefix="schema-parity-")
        runpy.run_path(os.path.join(root, "android", "generate_schema.py"))["main"](root, out)
        with open(os.path.join(out, "android_schema.json"), encoding="utf-8") as handle:
            raw = json.load(handle)
        page = build_schema(raw)
        self.assertEqual(set(page["fields"]), set(raw["fields"]) - {"token", "tokens", "additional_tokens"})
        titles = [s["title"] for s in page["sections"]]
        self.assertEqual(titles, ["Connection", "Rolling", "Claiming", "Character Sniping", "Kakera Reactions",
                                  "Kakera Loot", "Wishlist and Farming", "Spheres and Emoji",
                                  "Timing and Humanization", "Advanced"])
        for section in page["sections"]:
            self.assertTrue(section["description"], section["title"])
        self.assertFalse([k for k, f in page["fields"].items()
                          if f.get("description") == "This setting is also available in the desktop preset editor."])
        self.assertTrue([k for k, f in raw["fields"].items()
                         if f.get("description") == "This setting is also available in the desktop preset editor."])
        for key in ("auto_give_kakera", "auto_give_spheres", "auto_give_harem", "main_account_id",
                    "claim_best_when_nothing_qualifies", "main_claims_alt_rolls", "side_rolls_for_main",
                    "main_rolls_while_alt_can_claim", "auto_rt_enabled", "loot_mode"):
            self.assertIn(key, page["fields"], key)
        for key in ("account_role", "main_profile_id", "give_kakera_now_round", "profile_id"):
            self.assertNotIn(key, page["fields"], key)
        widgets = {k: f["widget"] for k, f in page["fields"].items() if f.get("widget")}
        self.assertEqual(widgets, {"fast_setup_round": "send_again", "perk10_now_round": "request_now"})
        for field in page["fields"].values():
            vw = field.get("visible_when")
            for cond in (vw if isinstance(vw, list) else [vw] if vw else []):
                self.assertIn(cond["field"], page["fields"])


class RuntimeTests(BridgeCase):
    def test_start_sends_clean_profiles_and_tokens_and_skips_tokenless(self):
        result = self.ok("runtime.start", ids=[MAIN, NIGHT])
        self.assertEqual(result["accepted"], [MAIN])
        self.assertEqual(result["skipped"], [{"id": NIGHT, "reason": "no_token"}])
        profiles, tokens = self.runtime.started[-1]
        self.assertNotIn("tokens", profiles[MAIN])
        self.assertEqual(json.loads(tokens[MAIN]), [TOKEN_A, TOKEN_B])
        self.runtime.service = "STARTING"
        self.assertEqual(self.ok("runtime.status")["profiles"][MAIN]["state"], "starting")
        self.runtime.service, self.runtime.active = "RUNNING", {MAIN: 2}
        status = self.ok("runtime.status")
        self.assertEqual(status["state"], "running")
        self.assertEqual([a["state"] for a in status["profiles"][MAIN]["accounts"]], ["running", "running"])
        self.assertEqual(status["profiles"][NIGHT]["accounts"][0]["state"], "no_token")
        self.assertEqual(self.ok("runtime.start", ids=[MAIN])["skipped"], [{"id": MAIN, "reason": "already_running"}])

    def test_stop_one_profile_or_all(self):
        self.runtime.service = "RUNNING"
        self.runtime.active = {MAIN: 2, NIGHT: 1}
        self.ok("runtime.stop", ids=[NIGHT])
        self.assertEqual(self.runtime.stopped[-1], [NIGHT])
        self.assertEqual(self.ok("runtime.status")["profiles"][NIGHT]["state"], "stopping")
        self.ok("runtime.stop", ids=[MAIN, NIGHT])
        self.assertIsNone(self.runtime.stopped[-1])
        self.ok("runtime.stop", all=True)
        self.assertIsNone(self.runtime.stopped[-1])

    def test_status_event_only_when_it_changes(self):
        self.assertIn("status", [e["event"] for e in self.bridge.poll()])
        self.assertNotIn("status", [e["event"] for e in self.bridge.poll()])
        self.runtime.service, self.runtime.active = "RUNNING", {MAIN: 2}
        self.assertIn("status", [e["event"] for e in self.bridge.poll()])

    def test_mutations_emit_a_profiles_event(self):
        self.bridge.poll()
        self.ok("profile.create", name="Spare")
        self.assertIn("profiles", [e["event"] for e in self.bridge.poll()])


class LogTests(BridgeCase):
    def write(self, *lines):
        with open(self.log_path, "a", encoding="utf-8") as handle:
            handle.write("".join(line + "\n" for line in lines))

    def test_line_shapes_become_records_with_feature_and_account(self):
        when = datetime.datetime(2026, 11, 28, 10, 0, 0)
        self.write(
            "\x1b[92m" + logs.build_line(when, "Main garden #2", "INFO", "Harem give: page 1 given to the main.") + "\x1b[0m",
            "[2026-11-28 10:00:05] [Main garden ] 💖 [CLAIM]   Claimed Rem",
            "[WARN] [ANDROID] Live apply skipped while runtime is starting or stopping.",
            logs.build_line(when, "Main garden", "INFO", logs.action_summary("$dk", "wait a bit", "refused")),
        )
        lines = self.ok("logs.query")["lines"]
        self.assertEqual([(r["profile"], r["account"], r["feature"], r["level"]) for r in lines], [
            (MAIN, 2, "give", "INFO"),
            (MAIN, 1, "claim", "INFO"),
            ("ANDROID", 1, "runtime", "WARN"),
            (MAIN, 1, "kakera.power", "INFO"),
        ])
        self.assertEqual(lines[3]["detail"], "bot: wait a bit")
        self.assertEqual([r["seq"] for r in lines], [1, 2, 3, 4])

    def test_filters_follow_export_and_clear(self):
        when = datetime.datetime(2026, 11, 28, 10, 0, 0)
        self.write(logs.build_line(when, MAIN, "INFO", "Rolling 12 with $wa"),
                   logs.build_line(when, "Main garden #2", "ERROR", "Gateway closed"))
        self.assertEqual(len(self.ok("logs.query", level="ERROR")["lines"]), 1)
        self.assertEqual(len(self.ok("logs.query", account=2)["lines"]), 1)
        self.assertEqual(len(self.ok("logs.query", feature="roll")["lines"]), 1)
        last = self.ok("logs.query")["last_seq"]
        self.write(logs.build_line(when, NIGHT, "INFO", "Perk 10: upgraded once"))
        events = [e for e in self.bridge.poll() if e["event"] == "log"]
        self.assertEqual([r["feature"] for r in events[0]["data"]["lines"]], ["perk10"])
        self.assertEqual(self.ok("logs.query", after_seq=last)["lines"][0]["profile"], NIGHT)
        exported = self.ok("logs.export_text", profile=MAIN)
        self.assertEqual(exported["count"], 2)
        self.assertTrue(exported["name"].startswith("MudaRemote-logs-"))
        self.assertIn(" | Main garden #2 | ERROR | connection | Gateway closed", exported["text"])
        self.ok("logs.clear")
        self.assertEqual(self.ok("logs.query")["lines"], [])
        again = UiBridge(self.store, self.runtime, schema=SCHEMA, logs_path=self.log_path, state_dir=self.dir)
        self.assertEqual(json.loads(again.call('{"id":1,"method":"logs.query","params":{}}'))["result"]["lines"], [])

    def test_partial_last_line_waits_for_its_newline(self):
        with open(self.log_path, "a", encoding="utf-8") as handle:
            handle.write("2026-11-28 10:00:00 | Main | INFO | roll | Rolling 3")
        self.assertEqual(self.ok("logs.query")["lines"], [])
        with open(self.log_path, "a", encoding="utf-8") as handle:
            handle.write(" times\n")
        self.assertEqual(self.ok("logs.query")["lines"][0]["msg"], "Rolling 3 times")

    def test_tail_reads_incrementally(self):
        tail = LogTail(self.log_path)
        self.write(*["2026-11-28 10:00:00 | Main | INFO | roll | line {}".format(i) for i in range(50)])
        self.assertEqual(len(tail.read_new()), 50)
        self.assertEqual(tail.read_new(), [])


class FirstRunTests(unittest.TestCase):
    def test_empty_store_gets_one_named_profile(self):
        store = FakeStore()
        bridge = UiBridge(store, FakeRuntime(), schema=SCHEMA)
        first = json.loads(bridge.call('{"id":1,"method":"profiles.list","params":{}}'))["result"]
        second = json.loads(bridge.call('{"id":2,"method":"profiles.list","params":{}}'))["result"]
        self.assertEqual([p["id"] for p in first], ["MAIN"])
        self.assertEqual(first, second)
        self.assertEqual(store.saves, 1)


if __name__ == "__main__":
    unittest.main()
