"""Private workout journal. Python 3.10+, standard library. No chat/API keys."""
from __future__ import annotations

import argparse
import base64
from datetime import date
import json
from pathlib import Path
import re
import subprocess
import sys

SNAP = "state/strength_snapshot.json"
MARKER = "state/workout_log.json"
TAG = {"format": "workout-log-chat/1"}


BASES = ("total", "per_hand", "stack", "bodyweight")
BOARD = "DASHBOARD.md"
HEADER = "<!-- workout-log-chat:generated/1 -->\n"
OPTIONS = {
    "experience": ("beginner", "intermediate", "advanced"),
    "environment": ("gym", "home", "both"),
    "reply": ("guided", "standard", "short"),
}


class Stop(Exception):
    pass


def check(ok, why="入力または記録形式を確認してください"):
    if not ok:
        raise Stop(why)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"


def parse_day(value):
    check(isinstance(value, str) and date.fromisoformat(value).isoformat() == value)
    return value


def number(value, optional=False):
    if optional and value is None:
        return
    check(type(value) in (int, float) and 0 <= value <= 10000)


def valid_set(s):
    check(type(s) is dict and set(s) == {"kg", "reps", "assisted", "rir"})
    number(s["kg"], True)
    number(s["rir"], True)
    check(type(s["reps"]) is int and 0 <= s["reps"] <= 10000)
    check(s["assisted"] is None or type(s["assisted"]) is bool)


def safe_id(string):
    check(isinstance(string, str) and re.fullmatch("[a-z][a-z0-9_]{0,47}", string))
    return string


def validate_report(r):
    check(type(r) is dict and set(r) == {"exercise_id", "equipment", "basis", "sets"})
    safe_id(r["exercise_id"])
    safe_id(r["equipment"])
    check(r["basis"] in BASES)
    check(type(r["sets"]) is list and 1 <= len(r["sets"]) <= 100)
    for s in r["sets"]:
        valid_set(s)
        if r["basis"] == "bodyweight":
            check(s["kg"] is None)


def event_path(day, session, seq):
    return f"events/workouts/{day.replace('-', '/')}/{session}-{seq:04d}.json"


def summarize(session, day, rows):
    """Replay one session only. A correction replaces an entire report by its number."""
    active = {}
    for seq, event in enumerate(rows, 1):
        check(event["seq"] == seq and event["session_id"] == session)
        check(event["occurred_on"] == day)
        target = event.get("target")
        if event["op"] == "add":
            check(target is None)
            target = seq
        else:
            check(type(target) is int and target in active, "訂正対象がありません")
            if event["op"] == "void":
                del active[target]
                continue
            check(event["op"] == "correct")
        validate_report(event["report"])
        active[target] = event["report"]
    groups = {}
    for r in active.values():
        key = "/".join((r["exercise_id"], r["equipment"], r["basis"]))
        groups.setdefault(key, []).extend(r["sets"])
    return {"session_id": session, "occurred_on": day,
            "event_count": len(rows), "exercises": groups}


def check_key(key):
    parts = key.split("/")
    check(len(parts) == 3)
    exercise, equipment, basis = parts
    safe_id(exercise)
    safe_id(equipment)
    check(basis in BASES)
    return parts


def patch_profile(current, patch):
    """Merge only explicit fields. A null clears a field or one keyed preference."""
    check(type(patch) is dict and patch)
    new = current.copy()
    for field, value in patch.items():
        check(field in OPTIONS or field in ("goals", "focus", "defaults", "targets"))
        if value is None:
            new.pop(field, None)
            continue
        if field in OPTIONS:
            check(value in OPTIONS[field])
        elif field in ("goals", "focus"):
            check(type(value) is list and len(value) <= 100)
            for item in value:
                safe_id(item)
                if field == "goals":
                    check(item in ("strength", "hypertrophy", "weight_loss", "health"))
            value = list(dict.fromkeys(value))
        else:
            check(type(value) is dict)
            merged = new.get(field, {}).copy()
            for key, item in value.items():
                if field == "defaults":
                    safe_id(key)
                    if item is not None:
                        check(isinstance(item, str))
                        check_key(key + "/" + item)
                else:
                    check(check_key(key)[2] != "bodyweight")
                    if item is not None:
                        number(item)
                        check(item >= 0.01)
                if item is None:
                    merged.pop(key, None)
                else:
                    merged[key] = item
            value = merged
        new[field] = value
    return new


def top(sets):
    valid = [s for s in sets if s["assisted"] is False and s["reps"] > 0
             and s["kg"] is not None and s["kg"] > 0]
    if valid:
        s = max(valid, key=lambda x: (x["kg"], x["reps"]))
        return {"kg": s["kg"], "reps": s["reps"]}


def advance(entry, session, sets):
    """Keep the latest sets, preceding peak and best before the latest session."""
    if not entry:
        return {"session_id": session, "sets": sets}
    latest = entry["session_id"]
    if latest == session:
        check(sets == entry["sets"])
        return entry
    if session > latest:
        new = {"session_id": session, "sets": sets}
        candidate = {"session_id": latest, "top": top(entry["sets"])}
    else:
        new = entry.copy()
        candidate = {"session_id": session, "top": top(sets)}
    previous = entry.get("previous")
    new["previous"] = max(filter(None, [previous, candidate]), key=lambda r: r["session_id"])
    best = entry.get("prior_best")
    if candidate["top"] and (not best or candidate["top"]["kg"] > best["kg"] or
            (candidate["top"]["kg"] == best["kg"] and candidate["session_id"] < best["session_id"])):
        best = dict(candidate["top"], session_id=candidate["session_id"])
    if best:
        new["prior_best"] = best
    return new


def metrics(entry, target):
    latest = top(entry.get("sets", []))
    before = entry.get("previous", {}).get("top")
    best = entry.get("prior_best")
    status = "unverified"
    if latest:
        if not best or latest["kg"] > best["kg"]:
            status = "baseline" if not best else "pr"
            best = dict(latest, session_id=entry["session_id"])
        else:
            status = "tie" if latest["kg"] == best["kg"] else "below"
    delta = round(latest["kg"] - before["kg"], 6) if latest and before else None
    progress = round(100 * best["kg"] / target, 1) if target and best else None
    return dict(latest=latest, previous=before, delta_kg=delta, best=best,
                status=status, target_kg=target, percent=progress)


def overview(snap):
    profile = snap.get("profile", {})
    targets = profile.get("targets", {})
    entries = snap["exercises"]
    focus = profile.get("focus", [])
    keys = sorted(entries.keys() | targets.keys(),
                  key=lambda k: (k.split("/")[0] not in focus, k))
    return {k: metrics(entries.get(k, {}), targets.get(k)) for k in keys}


def dashboard(snap):
    def display(s):
        return f'{s["kg"]} × {s["reps"]}' if s else "—"

    def all_sets(sets):
        values = []
        for s in sets:
            valid_set(s)
            load = f'{s["kg"]} × ' if s["kg"] is not None else ""
            flag = {False: "", True: " (補助)", None: " (?)"}[s["assisted"]]
            values.append(f'{load}{s["reps"]}回{flag}')
        return "、".join(values) or "—"

    labels = {"unverified": "—", "baseline": "初回基準", "pr": "更新",
              "tie": "タイ", "below": "更新なし"}
    lines = [HEADER.rstrip(), "# トレーニング記録", "",
             "種目ごとの直近2回と、集計範囲内の最高重量。単位は kg × 回。", ""]
    rows = overview(snap)
    if not rows:
        lines.append("終了済みの種目と目標はまだありません。")
    for key, row in rows.items():
        exercise, equipment, basis = check_key(key)
        entry = snap["exercises"].get(key, {})
        sid = entry.get("session_id", "")
        check(not sid or re.fullmatch(r"[0-9]{8}-[0-9]{2}", sid))
        when = f"{sid[:4]}-{sid[4:6]}-{sid[6:8]} #{sid[-2:]}" if sid else "記録待ち"
        delta, pct = row["delta_kg"], row["percent"]
        diff = f"{delta:+} kg" if delta is not None else "—"
        lines.extend([f"## {exercise} · {equipment} / {basis}", "",
                      f"**{when}**　{all_sets(entry.get('sets', []))}", "",
                      "| 前回最高 | 直近最高 | 前回比 |", "| ---: | ---: | ---: |",
                      f"| {display(row['previous'])} | {display(row['latest'])} | {diff} |", "",
                      f"最高重量 **{display(row['best'])}**　判定 {labels[row['status']]}", ""])
        if row["target_kg"]:
            progress = f"{pct}%" if pct is not None else "—"
            lines.extend([f"目標 **{row['target_kg']} kg**　達成率 **{progress}**", ""])
    lines.append("---")
    lines.extend(["", "(?) は補助の有無が不明。自力成功が確認できるセットの最高重量で比較。初回は更新に含めません。",
                  "達成率は最高重量 ÷ 目標重量。— は未設定または比較対象なし。",
                  "旧版からの移行時は種目別の最終実績から集計します。", ""])
    if snap.get("last_session"):
        sid = snap["last_session"]
        check(re.fullmatch(r"[0-9]{8}-[0-9]{2}", sid))
        lines.append(f"[最後のセッションの全セット](sessions/{sid[:4]}/{sid[4:6]}/{sid}.json)\n")
    return "\n".join(lines)


def refresh(read, changes, snap):
    existing = read(BOARD)
    check(existing is None or (isinstance(existing, str) and existing.startswith(HEADER)),
          "同名のダッシュボードがあるため更新を中止しました")
    rendered = dashboard(snap)
    if existing != rendered:
        changes[BOARD] = rendered


def journal(read, q):
    """Return changed documents and a receipt. None means absent."""
    check(type(q) is dict)
    op = q.get("op")
    if op == "init":
        check(set(q) == {"op"})
        marker = read(MARKER)
        snap = read(SNAP)
        if marker == TAG:
            check(snap is None or (isinstance(snap, dict) and "exercises" in snap))
            return ({} if snap else {SNAP: {"exercises": {}, "last_session": None}}), {"init": True}
        check(marker is None and snap is None, "既存の設定があります")
        return {MARKER: TAG, SNAP: {"exercises": {}, "last_session": None}}, {"init": True}
    check(read(MARKER) == TAG, "専用の保存先を先に初期化してください")
    if op in ("start", "profile", "dashboard"):
        snap = read(SNAP)
        check(type(snap) is dict and "exercises" in snap)
        if op == "profile":
            check(set(q) == {"op", "patch"})
            profile = patch_profile(snap.get("profile", {}), q["patch"])
            new = dict(snap, profile=profile)
            changes = {SNAP: new} if new != snap else {}
            refresh(read, changes, new)
            return changes, {"profile": profile, "metrics": overview(new)}
        check(set(q) == {"op"})
        if op == "dashboard":
            return {}, {"markdown": dashboard(snap)}
        return {}, dict(snap, profile=snap.get("profile", {}), metrics=overview(snap))
    day = parse_day(q["day"])
    session = q["session"]
    check(isinstance(session, str) and re.fullmatch(r"[0-9]{8}-[0-9]{2}", session))
    check(session[:8] == day.replace("-", ""))
    summary = f"sessions/{day[:4]}/{day[5:7]}/{session}.json"
    base = {"op", "day", "session"}
    if op == "resume":
        check(set(q) == base)
        rows = []
        for i in range(1, 10000):
            row = read(event_path(day, session, i))
            if row is None:
                break
            rows.append(row)
        return {}, {"closed": read(summary) is not None, "events": rows,
                    "current": summarize(session, day, rows)}
    if op == "show":
        check(set(q) == base)
        saved = read(summary)
        check(saved is not None, "終了済みの記録が見つかりません")
        return {}, saved
    seq = q["seq"]
    check(type(seq) is int and 1 <= seq <= 9999)
    base.add("seq")
    if op == "finish":
        check(set(q) == base)
        check(read(event_path(day, session, seq + 1)) is None, "未集計の後続報告があります")
        events = [read(event_path(day, session, i)) for i in range(1, seq + 1)]
        check(all(events), "報告が不足しています")
        result = summarize(session, day, events)
        saved = read(summary)
        if saved is not None:
            check(saved == result, "既存要約が一致しません")
        snap = read(SNAP)
        check(type(snap) is dict and "exercises" in snap)
        latest = snap["exercises"].copy()
        for key, sets in result["exercises"].items():
            latest[key] = advance(latest.get(key), session, sets)
        new = dict(snap, exercises=latest, last_session=max(session, snap["last_session"] or ""))
        changes = {} if saved is not None else {summary: result}
        if snap != new:
            changes[SNAP] = new
        refresh(read, changes, new)
        stats = overview(new)
        current = {k: stats[k] for k in result["exercises"] if latest[k]["session_id"] == session}
        return changes, dict(result, metrics=current)

    check(op in ("add", "correct", "void"))
    event = {"op": op, "occurred_on": day, "session_id": session, "seq": seq}
    if op != "void":
        base.add("report")
        report = q["report"]
        check(type(report) is dict)
        if op == "add" and set(report) == {"exercise_id", "sets"}:
            defaults = read(SNAP).get("profile", {}).get("defaults", {})
            condition = defaults.get(safe_id(report["exercise_id"]))
            check(condition, "器具と重量表記を確認してください")
            equipment, basis = condition.split("/")
            report = dict(report, equipment=equipment, basis=basis)
        validate_report(report)
        event["report"] = report
    if op != "add":
        base.add("target")
        check(type(q["target"]) is int and 1 <= q["target"] < seq)
        event["target"] = q["target"]
    check(set(q) == base)
    path = event_path(day, session, seq)
    old = read(path)
    receipt = {"session": session, "seq": seq}
    if old is not None:
        check(old == event, "同じ番号に異なる内容があります。上書きしません")
        return {}, receipt
    check(read(summary) is None, "終了済みです。追記できません")
    if seq > 1:
        check(read(event_path(day, session, seq - 1)) is not None, "直前の番号がありません")
    if op != "add":
        prior = [read(event_path(day, session, i)) for i in range(1, seq)]
        check(all(prior))
        summarize(session, day, prior + [event])
    return {path: event}, receipt


def gh(method, path, body=None):
    cmd = ["gh", "api", "--hostname", "github.com", "--method", method, path]
    if body is not None:
        cmd.extend(["--input", "-"])
    # Do not forward the API response or local credential diagnostics on errors.
    p = subprocess.run(cmd, input=encode(body) if body is not None else "",
                       text=True, capture_output=True, timeout=30)
    if p.returncode:
        raise Stop("GitHubとの通信結果が不明です。保存先と同じ操作番号を照合してください")
    return json.loads(p.stdout)


class GitHub:
    """Personal private GitHub repository. Stage a tree and fast-forward only."""
    def __init__(self, repo, api=gh):
        check(re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-]+", repo))
        self.api, self.base, self.repo = api, "repos/" + repo, repo
        self.user = api("GET", "user")["id"]
        check(type(self.user) is int and self.user > 0)
        self.repo_id = self.guard()
        self.head = self.get("git/ref/heads/main")["object"]["sha"]
        self.tree = self.get("git/commits/" + self.head)["tree"]["sha"]
        self.dirs = {}

    def get(self, path):
        return self.api("GET", self.base + "/" + path)

    def guard(self):
        meta = self.api("GET", self.base)
        check(meta["full_name"] == self.repo and meta["visibility"] == "private"
              and meta["private"] is True and not meta["fork"] and not meta["archived"]
              and meta["owner"]["id"] == self.user and meta["owner"]["type"] == "User"
              and meta["permissions"]["push"] is True and meta["default_branch"] == "main",
              "本人所有の書き込み可能な専用の非公開リポジトリだけを使用できます")
        return meta["id"]

    def entries(self, tree):
        if tree not in self.dirs:
            data = self.get("git/trees/" + tree)
            check(data["truncated"] is False)
            self.dirs[tree] = {f["path"]: f for f in data["tree"]}
        return self.dirs[tree]

    def read(self, path):
        tree = self.tree
        parts = path.split("/")
        for i, part in enumerate(parts):
            node = self.entries(tree).get(part)
            if node is None:
                return None
            if i < len(parts) - 1:
                check(node["type"] == "tree")
                tree = node["sha"]
            else:
                check(node["mode"] == "100644" and node["type"] == "blob")
                blob = self.get("git/blobs/" + node["sha"])
                check(blob["encoding"] == "base64")
                raw = base64.b64decode(blob["content"])
                if path == BOARD:
                    return raw.decode("utf-8")
                value = json.loads(raw)
                check(type(value) is dict)
                return value

    def apply(self, request):
        if request.get("op") == "init" and self.read(MARKER) is None:
            check(set(self.entries(self.tree)) <= {"README.md", ".gitignore"},
                  "初期化には新規の専用リポジトリを使用してください")
        changes, receipt = journal(self.read, request)
        if not changes:
            return {"status": "read" if request["op"] in ("start", "show", "resume", "dashboard") else "existing",
                    "result": receipt}
        check(self.guard() == self.repo_id)
        entries = [{"path": path, "type": "blob", "mode": "100644", "content": value if path == BOARD else encode(value)}
                   for path, value in changes.items()]
        tree = self.api("POST", self.base + "/git/trees",
                        {"base_tree": self.tree, "tree": entries})["sha"]
        commit = self.api("POST", self.base + "/git/commits",
                          {"message": "Update private journal", "tree": tree,
                           "parents": [self.head]})["sha"]
        check(self.guard() == self.repo_id)
        ref = self.api("PATCH", self.base + "/git/refs/heads/main",
                       {"sha": commit, "force": False})
        check(ref["object"]["sha"] == commit, "保存結果が不明です")
        self.head, self.tree = commit, tree
        check(all(self.read(p) == value for p, value in changes.items()),
              "書き込み後の照合に失敗しました")
        return {"status": "saved", "commit": commit, "result": receipt}


class Missing(Exception):
    pass


def plan(payload):
    """No I/O. The host, not this planner, authenticates and applies each write."""
    repo = payload["repo"]
    meta = payload["metadata"]
    check(type(payload["viewer_id"]) is int and payload["viewer_id"] > 0)
    check(meta["repository_full_name"] == repo and meta["visibility"] == "private"
          and meta["owner"]["id"] == payload["viewer_id"] and meta["owner"]["type"] == "User"
          and meta["permissions"]["push"] is True and meta["archived"] is False
          and meta.get("fork", False) is False and meta["default_branch"] == "main", "非公開・本人所有・権限を確認してください")
    files = payload["files"]
    check(type(files) is dict)
    def lookup(path):
        if path not in files:
            raise Missing(path)
        value = files[path]
        expected = str if path == BOARD else dict
        check(value is None or type(value) is expected)
        return value
    try:
        if payload["request"].get("op") == "init" and lookup(MARKER) is None:
            check(payload.get("fresh") is True, "初回は空の専用リポジトリを確認してください")
        changes, receipt = journal(lookup, payload["request"])
    except Missing as error:
        return {"status": "need_file", "path": str(error)}
    writes = [{"path": path, "action": "update" if files.get(path) is not None else "create",
               "value": value} for path, value in changes.items()]
    return {"status": "plan" if writes else "read", "writes": writes, "result": receipt}


def demo(board_only=False):
    # Fictional built-in fixture only. No file writes and no network.
    data = {}
    steps = json.loads(Path(__file__).with_name("examples").joinpath("demo.json").read_text())
    for q in steps:
        changes, receipt = journal(data.get, q)
        data.update(changes)
        if board_only:
            if q["op"] == "dashboard":
                print(receipt["markdown"], end="")
            continue
        print(encode({"mode": "demo", "op": q["op"], "paths": list(changes),
                      "result": receipt}), end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--repo", help="Owner/private-repository")
    group.add_argument("--demo", action="store_true")
    group.add_argument("--demo-dashboard", action="store_true")
    group.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    try:
        if args.demo or args.demo_dashboard:
            demo(args.demo_dashboard)
        elif args.plan:
            print(encode(plan(json.load(sys.stdin))), end="")
        else:
            request = json.load(sys.stdin)
            check(type(request) is dict)
            print(encode(GitHub(args.repo).apply(request)), end="")
    except Stop as err:
        sys.exit(str(err))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        sys.exit("処理を確認できません。保存完了とは扱わず、同じ操作番号で照合してください")
