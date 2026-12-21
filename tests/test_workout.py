"""Synthetic fixtures only. A local Git repository stands in for GitHub."""
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from workout import BOARD, GitHub, MARKER, SNAP, Stop, event_path, journal, plan

DEMO = json.loads((Path(__file__).resolve().parents[1] / "examples/demo.json").read_text())
INIT, PROFILE, START, ADD, CORRECT, FINISH, NEXT, DONE, DASH, _ = DEMO
KEY = "bench_press/free/total"
WHERE = {"session": ADD["session"], "day": ADD["day"]}
REPO = "tester/diary"


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.files = {}
        self.run_op(INIT)

    def run_op(self, q):
        writes, out = journal(self.files.get, q)
        self.files.update(writes)
        return writes, out

    def test_end_to_end(self):
        writes, _ = self.run_op(ADD)
        self.assertEqual(len(writes), 1)
        before = deepcopy(writes)
        self.run_op(CORRECT)
        self.assertEqual(self.run_op(START)[1]["exercises"], {})
        self.assertEqual(len(self.run_op(FINISH)[0]), 3)
        self.assertEqual(self.run_op(FINISH)[0], {})
        for path in before:
            self.assertEqual(self.files[path], before[path])
        restart = json.loads(json.dumps(self.files))
        snap = journal(restart.get, START)[1]
        self.assertEqual([s["reps"] for s in snap["exercises"][KEY]["sets"]], [8, 7])
        self.assertEqual(self.run_op(dict(WHERE, op="show"))[1]["event_count"], 2)

    def test_identical_and_retry(self):
        self.run_op(ADD)
        self.assertEqual(self.run_op(ADD)[0], {})
        self.run_op(dict(ADD, seq=2))
        self.assertEqual(len(self.run_op(FINISH)[1]["exercises"][KEY]), 4)

    def test_conflicts(self):
        self.run_op(ADD)
        for q in [dict(ADD, report=CORRECT["report"]), dict(ADD, seq=3),
                  dict(CORRECT, target=2), FINISH]:
            with self.assertRaises(Stop):
                self.run_op(q)
        self.run_op(CORRECT)
        with self.assertRaises(Stop):
            self.run_op(dict(FINISH, seq=1))
        self.run_op(FINISH)
        with self.assertRaises(Stop):
            self.run_op(dict(ADD, seq=3))

    def test_partial_finish_resume(self):
        self.run_op(ADD)
        self.run_op(CORRECT)
        writes, _ = journal(self.files.get, FINISH)
        first = next(iter(writes))
        self.files[first] = writes[first]
        self.assertEqual(list(self.run_op(FINISH)[0]), [SNAP, BOARD])

    def test_void_resume(self):
        self.run_op(ADD)
        self.run_op(dict(WHERE, op="void", target=1, seq=2))
        _, res = self.run_op(dict(WHERE, op="resume"))
        self.assertEqual(res["current"]["exercises"], {})
        self.assertEqual(len(res["events"]), 2)
        with self.assertRaises(Stop):
            self.run_op(dict(CORRECT, seq=3))

    def test_unknown_values_and_free_text(self):
        for r in [dict(ADD["report"], notes="text"), dict(ADD["report"], equipment="../x"),
                  dict(ADD["report"], basis="bodyweight"), dict(ADD["report"], sets=[])]:
            with self.assertRaises(Stop):
                self.run_op(dict(ADD, report=r))
        with self.assertRaises(Stop):
            self.run_op(dict(ADD, trial=True))
        with self.assertRaises(Stop):
            self.run_op(dict(ADD, session="20260302-01"))

    def test_separate_equipment_and_backfill(self):
        self.run_op(ADD)
        self.run_op(dict(ADD, seq=2, report=dict(ADD["report"], equipment="smith")))
        self.run_op(FINISH)
        old = dict(session="20260101-01", day="2026-01-01")
        self.run_op(dict(ADD, **old))
        self.run_op(dict(FINISH, seq=1, **old))
        self.assertEqual(len(self.files[SNAP]["exercises"]), 2)
        self.assertEqual(self.files[SNAP]["exercises"][KEY]["session_id"], ADD["session"])

    def test_defaults_and_profile(self):
        short = dict(ADD, report={"exercise_id": "bench_press", "sets": ADD["report"]["sets"]})
        with self.assertRaises(Stop):
            self.run_op(short)
        self.run_op(PROFILE)
        self.assertEqual(self.run_op(PROFILE)[0], {})
        self.run_op(short)
        self.run_op(dict(PROFILE, patch={"defaults": {"bench_press": "smith/total"}}))
        self.run_op(dict(short, seq=2))
        self.run_op(FINISH)
        start = self.run_op(START)[1]
        self.assertIn(KEY, start["exercises"])
        self.assertIn("bench_press/smith/total", start["exercises"])
        self.assertEqual(start["metrics"][KEY]["percent"], 90)
        self.assertEqual(start["profile"]["reply"], "standard")
        self.run_op(dict(PROFILE, patch={"targets": {KEY: None}, "experience": None}))
        self.assertIsNone(self.run_op(START)[1]["metrics"][KEY]["percent"])
        self.assertNotIn("experience", self.files[SNAP]["profile"])

    def test_bad_profile(self):
        for patch in [{"name": "text"}, {"targets": {KEY: True}}, {"targets": {KEY: 0}},
                      {"targets": {"squat/free/bodyweight": 2}}, {"defaults": {"x": "../bad"}},
                      {"reply": "auto"}, {"goals": ["other"]}, {"focus": ["a/b"]}]:
            with self.assertRaises(Stop):
                self.run_op(dict(PROFILE, patch=patch))

    def test_dashboard_recovery(self):
        for q in [PROFILE, ADD, CORRECT]:
            self.run_op(q)
        writes, _ = journal(self.files.get, FINISH)
        for path in writes:
            if path != BOARD:
                self.files[path] = writes[path]
        self.assertEqual(list(self.run_op(FINISH)[0]), [BOARD])
        self.assertEqual(self.files[BOARD], self.run_op(DASH)[1]["markdown"])
        self.assertIn("45 × 7", self.files[BOARD])
        self.files[BOARD] = "user content"
        with self.assertRaises(Stop):
            self.run_op(PROFILE)

    def session(self, day, kg, reps=4, assisted=False):
        where = dict(day=f"2026-05-{day:02}", session=f"202605{day:02}-01")
        report = dict(ADD["report"], sets=[dict(kg=kg, reps=reps, assisted=assisted, rir=None)])
        self.run_op(dict(ADD, **where, report=report))
        return self.run_op(dict(FINISH, **where, seq=1))[1]["metrics"]

    def test_pr_and_backfill(self):
        self.run_op(PROFILE)
        self.assertEqual(self.session(1, 40)[KEY]["status"], "baseline")
        stats = self.session(4, 50)[KEY]
        self.assertEqual((stats["status"], stats["delta_kg"], stats["percent"]), ("pr", 10, 100))
        self.assertEqual(self.session(3, 45), {})
        self.assertEqual(self.session(2, 55), {})
        stats = self.run_op(START)[1]["metrics"][KEY]
        self.assertEqual((stats["status"], stats["delta_kg"], stats["percent"]), ("below", 5, 110))
        self.assertEqual(self.session(5, 55)[KEY]["status"], "tie")
        self.assertEqual(self.session(6, 55.5)[KEY]["delta_kg"], 0.5)

    def test_skip_noncomparable(self):
        self.session(1, 40)
        for i, args in enumerate([(60, 0), (65, 2, True), (70, 2, None), (None, 1)], 2):
            stats = self.session(i, *args)[KEY]
            self.assertEqual(stats["status"], "unverified")
            self.assertEqual(stats["best"]["kg"], 40)
        self.assertIsNone(self.session(6, 45)[KEY]["delta_kg"])

    def test_correct_and_void_before_pr(self):
        old = dict(session="20260401-01", day="2026-04-01")
        report = dict(ADD["report"], sets=[dict(kg=40, reps=4, assisted=False, rir=None)])
        self.run_op(dict(ADD, **old, report=report))
        self.run_op(dict(FINISH, seq=1, **old))
        self.run_op(ADD)
        self.run_op(dict(CORRECT, report=dict(ADD["report"], sets=[
            dict(kg=35, reps=4, assisted=False, rir=None)])))
        self.run_op(dict(ADD, seq=3))
        self.run_op(dict(WHERE, op="void", target=3, seq=4))
        self.run_op(dict(FINISH, seq=4))
        self.assertEqual(self.run_op(START)[1]["metrics"][KEY]["best"]["kg"], 40)

    def test_bodyweight_and_focus(self):
        body = dict(exercise_id="push_up", equipment="floor", basis="bodyweight",
                    sets=[dict(reps=12, kg=None, assisted=False, rir=None)])
        self.run_op(ADD)
        self.run_op(dict(ADD, seq=2, report=body))
        self.run_op(FINISH)
        self.run_op(dict(PROFILE, patch={"focus": ["push_up"]}))
        self.assertLess(self.files[BOARD].index("push_up"), self.files[BOARD].index("bench_press"))
        self.assertIn("12回", self.files[BOARD])
        self.assertIsNone(self.run_op(START)[1]["metrics"]["push_up/floor/bodyweight"]["best"])

    def test_legacy_snapshot(self):
        self.files[SNAP] = {"last_session": ADD["session"], "exercises": {
            KEY: {"session_id": ADD["session"], "sets": ADD["report"]["sets"]}}}
        self.assertEqual(self.run_op(START)[1]["profile"], {})
        self.assertEqual(self.session(1, 50)[KEY]["delta_kg"], 5)

    def test_planner(self):
        meta = {"repository_full_name": REPO, "owner": {"id": 42, "type": "User"},
                "visibility": "private", "default_branch": "main", "archived": False,
                "permissions": {"push": True}}
        payload = dict(repo=REPO, viewer_id=42, metadata=meta, files={},
                       fresh=True, request=INIT)
        with self.assertRaises(Stop):
            plan(dict(payload, viewer_id=43))
        with self.assertRaises(Stop):
            plan(dict(payload, metadata=dict(meta, visibility="public")))
        with self.assertRaises(Stop):
            plan(dict(payload, metadata=dict(meta, fork=True)))
        disk = {}
        for q in DEMO:
            payload.update(request=q, files={})
            for _ in range(20):
                result = plan(payload)
                if result["status"] != "need_file":
                    break
                path = result["path"]
                payload["files"][path] = disk.get(path)
            self.assertIn(result["status"], ("plan", "read"))
            for change in result["writes"]:
                if change["action"] == "update":
                    self.assertIn(change["path"], (SNAP, BOARD))
                else:
                    self.assertNotIn(change["path"], disk)
                disk[change["path"]] = change["value"]
        self.assertEqual(result["result"]["metrics"][KEY]["delta_kg"], 2.5)
        self.assertIn("95.0%", disk[BOARD])


class FakeAPI:
    """Exercise the adapter against real Git trees without credentials or network."""
    def __init__(self, cwd):
        self.cwd = cwd
        self.meta = dict(full_name=REPO, id=1, private=True, visibility="private",
                         owner={"id": 42, "type": "User"}, permissions={"push": True},
                         default_branch="main", fork=False, archived=False)
        self.git("init", "-q", "-b", "main", "--template=")
        self.git("commit", "-q", "--allow-empty", "-m", "init")
        self.calls = []

    def git(self, *args, stdin=None, raw=False):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        output = subprocess.check_output(["git", "-c", "user.name=Test",
                                        "-c", "user.email=test@example.invalid", *args],
                                       cwd=self.cwd, text=True, input=stdin, env=env)
        return output if raw else output.strip()

    def __call__(self, method, path, body=None):
        self.calls.append(method)
        base = "repos/" + REPO
        if path == "user":
            return {"id": 42}
        if path == base:
            return self.meta
        name = path.removeprefix(base + "/")
        oid = name.split("/")[-1]
        if method == "GET":
            if name == "git/ref/heads/main":
                return {"object": {"sha": self.git("rev-parse", "HEAD")}}
            if name.startswith("git/commits/"):
                return {"tree": {"sha": self.git("rev-parse", oid + "^{tree}")}}
            if name.startswith("git/trees/"):
                items = []
                for line in self.git("ls-tree", oid).splitlines():
                    mode, kind, sha, file = line.split(maxsplit=3)
                    items.append(dict(mode=mode, type=kind, sha=sha, path=file))
                return {"tree": items, "truncated": False}
            if name.startswith("git/blobs/"):
                value = self.git("cat-file", "blob", oid, raw=True)
                return {"encoding": "base64", "content": base64.b64encode(value.encode()).decode()}
        if method == "POST" and name == "git/trees":
            self.git("read-tree", body["base_tree"])
            for entry in body["tree"]:
                blob = self.git("hash-object", "-w", "--stdin", stdin=entry["content"])
                self.git("update-index", "--add", "--cacheinfo", entry["mode"], blob, entry["path"])
            return {"sha": self.git("write-tree")}
        if method == "POST" and name == "git/commits":
            return {"sha": self.git("commit-tree", body["tree"], "-p", body["parents"][0],
                                    "-m", body["message"])}
        if method == "PATCH" and name == "git/refs/heads/main":
            if body["force"] or self.git("rev-parse", body["sha"] + "^") != self.git("rev-parse", "HEAD"):
                raise Stop("conflict")
            self.git("update-ref", "refs/heads/main", body["sha"])
            return {"object": {"sha": body["sha"]}}
        raise AssertionError((method, name))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.api = FakeAPI(folder.name)

    def test_real_git(self):
        for q in DEMO:
            receipt = GitHub(REPO, self.api).apply(q)
        self.assertEqual(receipt["result"]["metrics"][KEY]["status"], "pr")
        self.assertIn("95.0%", GitHub(REPO, self.api).read(BOARD))
        self.assertEqual(self.api.git("rev-list", "--count", "main"), "8")
        self.assertEqual(GitHub(REPO, self.api).apply(ADD)["status"], "existing")
        self.assertEqual(GitHub(REPO, self.api).apply(FINISH)["status"], "existing")

    def test_no_private_no_write(self):
        for prop in [dict(visibility="public"), dict(private=False), dict(fork=True),
                     dict(archived=True), dict(permissions={"push": False}),
                     dict(owner={"type": "User", "id": 99})]:
            original = self.api.meta
            self.api.meta = dict(original, **prop)
            with self.assertRaises(Stop):
                GitHub(REPO, self.api).apply(INIT)
            self.api.meta = original
        self.assertEqual(set(self.api.calls), {"GET"})

    def test_protect_existing_repo(self):
        self.api.git("update-index", "--add", "--cacheinfo", "100644",
                     self.api.git("hash-object", "-w", "--stdin", stdin="x"), "existing.txt")
        self.api.git("commit", "-qm", "preexisting")
        with self.assertRaises(Stop):
            GitHub(REPO, self.api).apply(INIT)
        self.assertNotIn("POST", self.api.calls)

    def test_race(self):
        GitHub(REPO, self.api).apply(INIT)
        old = GitHub(REPO, self.api)
        GitHub(REPO, self.api).apply(ADD)
        with self.assertRaises(Stop):
            old.apply(dict(ADD, report=CORRECT["report"]))
        stored = GitHub(REPO, self.api).read(event_path(ADD["day"], ADD["session"], 1))
        self.assertEqual(stored["report"], ADD["report"])
