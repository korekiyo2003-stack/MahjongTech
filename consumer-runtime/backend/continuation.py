"""Offline decisions for continuation, queue observations and dialog recovery."""

import re
import unicodedata


def dialog_kind(details):
    text = unicodedata.normalize("NFKC", details.get("dialog_text") or "").casefold()
    text = "".join(text.split()).replace("|", "")
    def has(*words):
        return any(word in text for word in words)

    if (has("ゲームを終了", "終了しますか", "退出游戏", "退出遊戲", "quitgame", "exitgame", "areyousureyouwanttoquit")
            and not has("匹配", "对局", "対局", "登出", "注销", "註銷", "购买", "購買", "支付", "課金", "購入", "決済", "logout", "purchase", "cancelmatch")):
        return "exit_prompt"
    if has("退出", "登出", "注销", "註銷", "购买", "購買", "支付", "放弃", "放棄", "取消匹配",
           "取消配對", "取消排队", "離開", "离开", "ログアウト", "終了", "購入", "課金",
           "決済", "キャンセル", "退室", "解散", "logout", "quit", "purchase", "cancelmatch"):
        return "unknown"
    if has("维护", "維護", "メンテナンス", "保守", "点検", "maintenance") or re.search(r"(?:错误码|錯誤碼|code)[:=]?103(?![0-9])", text):
        return "maintenance"
    if has("断开连接", "斷開連接", "连接已断", "連接已斷", "无法正常连", "掉线", "掉線",
           "重连", "重連", "重新连接", "重新連接", "重新登", "再接続", "切断", "接続が切", "無操作", "无操作",
           "ネットワーク", "通信エラー", "タイムアウト", "ログインし直", "disconnected",
           "connectionlost", "reconnect", "networkerror", "timeout", "relogin") or re.search(
               "(连接|連接|请求|請求|通信|网络|網絡)(异常|異常|错误|錯誤|超时|超時|失败|失敗|中断|中斷)", text):
        return "disconnect"
    if rejection_message(text):
        return "rejection"
    if has("晋升", "晉升", "升段", "昇段", "昇格", "ランクアップ", "段位提升", "promotion", "rankup"):
        return "promotion"
    if (
        has("再来一场", "再來一場", "再来一局", "再來一局", "继续匹配", "繼續匹配", "匹配对局",
            "要再进行", "もう一局", "もう一回", "もう一度", "playagain", "rematch", "continuematching")
        or (has("一局") and has("段位", "参加", "対局", "对局", "银", "銀", "铜", "銅", "金", "玉", "王座", "四人", "三人"))
        or (has("参加") and has("対局", "对局", "段位"))
    ):
        return "rematch"
    if has("获得奖励", "獲得獎勵", "领取成功", "領取成功", "获得", "獲得", "報酬", "羁绊", "絆",
           "奖励", "獎勵", "宝箱", "宝匣", "礼物", "ギフト", "obtained", "reward", "gift", "claim"):
        return "reward"
    return "unknown"


def window_key(win):
    win = win or {}
    return (win.get("pid"), win.get("hwnd"), tuple(win.get("client_rect") or ()),
            tuple(win.get("client_size") or ()))


def same_window(captured, current):
    if not current or not current.get("detected") or current.get("minimized"):
        return False
    return bool(captured and captured.get("hwnd") and captured.get("client_rect")
                and window_key(captured)[:3] == window_key(current)[:3])


def reconnect_delay(attempt):
    """Retry transport and round refresh separately, with bounded intervals."""
    return min(30, 3 * 2 ** min(4, max(0, attempt)))


def retry_delay(failures):
    return min(60, 6 * (2 ** min(4, max(0, failures - 1))))


class QueueEvidence:
    """Only adjacent observations from one window can confirm a visual queue."""
    def __init__(self):
        self.window = None
        self.seconds = None
        self.labels = 0

    def observe(self, analysis, win):
        window = window_key(win)
        if not analysis or analysis.screen != "matching" or self.window != window:
            self.seconds = None
            self.labels = 0
        self.window = window
        if not analysis or analysis.screen != "matching":
            return None
        details = analysis.details or {}
        value = details.get("bottom_left_timer_sec")
        previous = self.seconds
        self.seconds = value if type(value) is int and value >= 0 else None
        if self.seconds is not None:
            self.labels = 0
            if previous is not None and 0 < value - previous <= 5:
                return "bottom_left_timer_tick"
        elif details.get("queue_label_visible"):
            self.labels += 1
            if self.labels >= 3:
                return "matching_overlay"
        else:
            self.labels = 0
        return None



def parse_limit(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 0:
        raise ValueError("局数上限必须是非负整数，0 表示永续")
    return value


def reached(limit, started):
    return limit > 0 and started >= limit


def update_limit(state, limit):
    if state.get("phase") == "max_games_reached" and not reached(limit, state.get("games_started", 0)):
        state.update(phase="idle", abort_reason="")


def retry_enabled(config, trigger):
    return config.auto_next_enabled and config.auto_next_max_games == 0 and trigger != "vision_probe"


TIERS = ("copper", "silver", "gold", "jade", "king")


# Coordinates are normalized to the game viewport, never desktop pixels.
# Scrolling can move any tier or player-count row vertically within its drawer.
_CONTROLS = {
    "cancel_match": ("matching", (8, 350, 960, 718)),
    "back_btn": ("wrong_submenu", (8, 8, 310, 145)),
    "ranked_entry": ("lobby", (620, 90, 1220, 360)),
    "confirm": ("settlement", (825, 510, 1275, 718)),
    "settlement_again": ("settlement", (705, 535, 1095, 715)),
    "gift_box": ("settlement", (380, 420, 700, 650)),
    "dialog_confirm": ("dialog", (400, 340, 860, 590)),
    "dialog_dismiss": ("dialog", (620, 400, 880, 560)),
    **{"tier_" + name: ("tier_list", (640, 135, 1210, 670)) for name in TIERS},
    **{f"round_{wind}_{n}p": ("mode_select", (660, 155, 1200, 645))
       for wind in ("east", "south") for n in (3, 4)},
}


def _in_range(value, lo, hi):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi


def located(target):
    return bool(target and (getattr(target, "grounded", False) or getattr(target, "used_template", False))
                and _in_range(getattr(target, "x_1280", None), 0, 1280)
                and _in_range(getattr(target, "y_720", None), 0, 720)
                and 0 < target.x_1280 < 1280 and 0 < target.y_720 < 720)


def _control(analysis, key, target):
    if key not in _CONTROLS or not located(target) or getattr(target, "name", None) != key:
        return False
    screen, bounds = _CONTROLS[key]
    if getattr(analysis, "screen", None) != screen:
        return False
    threshold = .66 if key == "ranked_entry" else .70
    if not all(_in_range(value, threshold, 1) for value in
               (getattr(analysis, "confidence", getattr(target, "score", None)), getattr(target, "score", None))):
        return False
    if key == "dialog_confirm" and getattr(target, "cv_method", "") == "reward_overlay":
        if dialog_kind(getattr(analysis, "details", None) or {}) != "reward":
            return False
        bounds = (550, 495, 730, 610)
    left, top, right, bottom = bounds
    return left <= target.x_1280 <= right and top <= target.y_720 <= bottom


def usable(analysis, key):
    target = (getattr(analysis, "targets", None) or {}).get(key)
    return bool(_control(analysis, key, target) and not getattr(target, "locked", True)
                and not (key.startswith("tier_") and key[5:] in (getattr(analysis, "locked_tiers", None) or ())))


def dialog_ready(analysis):
    kind = dialog_kind(getattr(analysis, "details", None) or {})
    if kind == "exit_prompt":
        return usable(analysis, "dialog_dismiss")
    return usable(analysis, "dialog_confirm") and kind != "unknown"


def scroll_plan(analysis, selected):
    """Only scroll toward a missing card outside an ordered visible range."""
    visible = [(i, analysis.targets.get("tier_" + name)) for i, name in enumerate(TIERS)]
    visible = [(i, t) for i, t in visible if _control(analysis, "tier_" + TIERS[i], t)]
    if not visible or selected not in TIERS:
        return None
    if any(b.y_720 - a.y_720 < 30 or abs(a.x_1280 - b.x_1280) > 160
           for (_, a), (_, b) in zip(visible, visible[1:])):
        return None
    index = TIERS.index(selected)
    if visible[0][0] <= index <= visible[-1][0]:
        return None
    direction = 1 if index < visible[0][0] else -1
    points = [(t.x_1280, t.y_720) for _, t in visible]
    return direction, points


def stable_button(previous, current):
    return bool(previous and current and previous.name == current.name
                and abs(previous.x_1280 - current.x_1280) <= 18
                and abs(previous.y_720 - current.y_720) <= 12)


def rejection_message(text):
    text = "".join(text.split())
    return any(word in text for word in (
        "段位不符", "段位不足", "銅幣不足", "铜币不足", "未解鎖", "未解锁",
        "無法進入", "无法进入", "不符合条件", "不符合條件", "尚未获得", "尚未獲得",
        "段位が", "足りません", "入場できません", "参加できません", "未解放",
        "条件を満た", "コイン不足", "insufficient",
    ))
