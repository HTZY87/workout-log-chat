"""返答の長さだけを扱う参考実装。利用者ごとに独立した状態を渡す。"""
from dataclasses import dataclass, replace
from datetime import date

LEVELS = ("初級", "標準", "簡潔")
# 実施日数、種目数、2つの割合の下限（%）、略記を使ったセッション数
LIMITS = ((10, 5, 80, 0), (30, 10, 95, 7))


@dataclass(frozen=True)
class Report:
    key: str
    exercises: tuple[str, ...]
    named: bool | None
    clear: bool | None
    short: bool | None


@dataclass(frozen=True)
class Session:
    key: str
    day: date | None
    reports: tuple[Report, ...]
    trial: bool = False
    closed: bool = True


@dataclass(frozen=True)
class State:
    level: str = "初級"
    mode: str = "確認"
    pending: bool = False
    last_session: str | None = None

    def __post_init__(self):
        if self.level not in LEVELS or self.mode not in ("確認", "固定", "自動"):
            raise ValueError("未知の設定")
        if self.pending and (self.mode != "確認" or self.level == "簡潔"):
            raise ValueError("無効な確認待ち状態")


def manual(state: State, level: str) -> State:
    return replace(state, level=level, mode="固定", pending=False)


def resume(state: State) -> State:
    return replace(state, mode="確認", pending=False)


def _advance(state: State, mode: str) -> State:
    return replace(state, level=LEVELS[LEVELS.index(state.level) + 1],
                   mode=mode, pending=False)


def answer(state: State, choice: str) -> State:
    """提示済みの選択だけを受け付ける。無回答なら呼び出さない。"""
    if not state.pending:
        raise ValueError("移行の確認待ちではありません")
    if choice == "維持":
        return manual(state, state.level)
    if choice in ("移行", "自動"):
        return _advance(state, "確認" if choice == "移行" else "自動")
    raise ValueError("維持・移行・自動から選択してください")


def on_close(state: State, history: list[Session], *, complete: bool) -> State:
    """本人の全履歴を終了順に受け取る。最後の終了イベントだけを処理。"""
    if not history or history[-1].trial or not history[-1].closed or not history[-1].reports:
        return state
    latest = history[-1].key
    if not latest or latest == state.last_session:
        return state
    state = replace(state, last_session=latest)
    if (complete is not True or state.mode == "固定" or state.pending
            or state.level == "簡潔"):
        return state
    sessions = [s for s in history if s.closed and not s.trial and s.reports]
    if len(sessions) < 10 or any(not s.key or type(s.day) is not date for s in sessions):
        return state
    if len({s.key for s in sessions}) != len(sessions):
        return state
    all_reports = [r for s in sessions for r in s.reports]
    if len({r.key for r in all_reports}) != len(all_reports):
        return state
    if any(not r.key or not r.exercises or not all(r.exercises) for r in all_reports):
        return state
    days, kinds, percent, min_short = LIMITS[LEVELS.index(state.level)]
    if len({s.day for s in sessions}) < days:
        return state
    if len({e for r in all_reports for e in r.exercises}) < kinds:
        return state
    window = sessions[-10:]
    recent = [r for s in window for r in s.reports]
    if any(type(r.named) is not bool or type(r.clear) is not bool for r in recent):
        return state
    if any(sum(getattr(r, field) for r in recent) * 100 < percent * len(recent)
           for field in ("named", "clear")):
        return state
    if min_short:
        if any(type(r.short) is not bool for r in recent):
            return state
        if sum(any(r.short for r in s.reports) for s in window) < min_short:
            return state
    return _advance(state, "自動") if state.mode == "自動" else replace(state, pending=True)
