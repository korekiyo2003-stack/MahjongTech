"""Conservative menu landmarks in normalized content-frame coordinates."""
import re
import unicodedata

import numpy as np


def _label(line):
    text = unicodedata.normalize("NFKC", str(line.get("norm") or line.get("text") or ""))
    return re.sub(r"\s+", "", text.casefold()).strip("·:|•")


_RANK = {"段位", "段位场", "段位場", "段位戦", "段位战", "ranked", "rankedmatch", "rankedgame"}
_PLAY = {"友人场", "友人場", "友人戦", "友人战", "比赛场", "比賽場", "大会戦", "大会战",
         "friendlymatch", "friendlygame", "tournament", "tournamentmatch", "casualmatch", "修罗", "交流赛"}
_TOP = {"邮件", "活動", "活动", "郵件", "公告", "排行", "排名", "event", "events", "mail",
        "ranking", "announcements", "イベント", "お知らせ", "メール"}
_DOCK = {"商店", "寻觅", "宿舍", "仓库", "牌谱", "图鉴", "好友", "shop", "summon", "dorm",
         "items", "storage", "log", "friends", "牌譜", "倉庫", "寮舎", "契約", "友人"}
_MENUS = _DOCK | _TOP | _PLAY | {"角色", "设置", "设置中心", "社交", "观战", "成就", "雀士",
         "装扮", "背包", "个人信息", "settings", "profile", "spectate", "replay", "設定", "観戦"}
_BACK = {"返回", "返回大厅", "回到大厅", "返回大廳", "back", "return", "戻る", "ロビーへ戻る"}
_BLOCK = re.compile(r"[三四34](?:人|麻)[东東南人]?|之[间間]|[東东南][一二三四1234]局|立直|自摸|跳过|匹配中|正在匹配|cancelmatchmaking|终局|再来一局")


def lobby_landmarks(lines):
    """Accept distinct controls, not duplicated glyphs, a room badge or a title."""
    play, top, dock = set(), set(), set()
    ranks = []
    empty = dict(lobby=False, ranked=None)
    top_keys = ("邮件", "活動", "活动", "郵件", "公告", "告知", "排行", "排名", "順位", "顺位",
                "event", "events", "mail", "ranking", "announcements", "イベント", "お知らせ", "メール")
    dock_keys = ("商店", "寻觅", "宿舍", "仓库", "牌谱", "图鉴", "好友", "杂货屋", "雑貨屋",
                 "shop", "summon", "dorm", "items", "storage", "log", "friends",
                 "牌譜", "倉庫", "寮舎", "寮舍", "契約", "友人", "観戦", "祈願")
    play_keys = ("友人场", "友人場", "友人戦", "友人战", "比赛场", "比賽場", "大会戦", "大会战",
                 "friendlymatch", "friendlygame", "tournament", "casualmatch", "修罗", "交流赛")
    for line in lines:
        name, u, v = _label(line), line["u"], line["v"]
        if _BLOCK.search(name):
            return empty
        if .40 <= u <= .99 and .10 <= v <= .78:
            if name in _RANK and v < .56:
                ranks.append(line)
            elif name in _PLAY or any(k in name for k in play_keys):
                play.add(name)
        if u >= .28 and v < .22:
            if name in _TOP:
                top.add(name)
            else:
                for k in top_keys:
                    if k in name:
                        top.add(k)
        if v > .72:
            if name in _DOCK:
                dock.add(name)
            else:
                for k in dock_keys:
                    if k in name:
                        dock.add(k)
                # JP WinRT OCR sometimes drops glyphs on snowy bottom dock icons, producing fragments like '戰“牌·'
                if ("牌" in name or "譜" in name or "谱" in name) and ("戦" in name or "戰" in name or "战" in name or "観" in name or "观" in name):
                    dock.add("観戦")
                    dock.add("牌譜")
    ranked = ranks[0] if len(ranks) == 1 and (play or top or dock) else None
    lobby = bool(ranked or len(play) >= 2 or (play and (top or dock))
                 or (top and dock) or len(top) >= 2 or len(dock) >= 3)
    return dict(lobby=lobby, ranked=ranked)


def _arrows(rgb):
    """Find isolated bright left chevrons, allowing a horizontal shaft."""
    h, w = rgb.shape[:2]
    # Bound work on UHD screens and crop away from the side tabs.
    step = max(1, round(h / 720))
    crop = rgb[:int(.155*h):step, :int(.16*w):step, :3]
    bright = (crop.min(axis=2) >= 147) & (crop.max(axis=2) >= 188)
    if bright.mean() > .28:
        return
    for y, x in zip(*np.nonzero(bright)):
        if not bright[y, x]:
            continue
        todo, points = [(int(y), int(x))], []
        bright[y, x] = False
        while todo:
            i, j = todo.pop()
            points.append((i, j))
            for a in range(max(0, i-1), min(i+2, bright.shape[0])):
                for b in range(max(0, j-1), min(j+2, bright.shape[1])):
                    if bright[a, b]:
                        bright[a, b] = False
                        todo.append((a, b))
        if len(points) < 14:
            continue
        ys, xs = np.array(points).T
        height, width = np.ptp(ys)+1, np.ptp(xs)+1
        if not (.022 <= height*step/h <= .088 and .38 <= width/height <= 1.9):
            continue
        if not .09 <= len(points)/(height*width) <= .62:
            continue
        rows = (ys-ys.min())/(height-1)
        # Symmetric diagonal edges must meet on the left at mid-height.
        left = np.full(height, width)
        np.minimum.at(left, ys-ys.min(), xs-xs.min())
        ideal = np.abs(np.linspace(-1, 1, height))
        slope, bias = np.polyfit(ideal, left, 1)
        if not .25 < slope/height < .85 or np.mean(abs(left-(slope*ideal+bias))) > .055*height:
            continue
        wings = np.abs(rows-.5) > .18
        if np.percentile((xs-xs.min()-left[ys-ys.min()])[wings], 90) > .33*height:
            continue
        yield ((xs.min()+xs.max()+1)*step/(2*w), (ys.min()+ys.max()+1)*step/(2*h))


def _curved_back(frame):
    """Gold bent arrow inside the 16:9 top-left menu control."""
    from PIL import Image
    h, w = frame.shape[:2]
    if w < 480 or h < 270:
        return False
    roi = frame[round(h*26/720):round(h*86/720), round(w*20/1280):round(w*80/1280), :3]
    gray = np.array(Image.fromarray(roi).convert("L").resize((24,24)))
    mask = gray > 133
    ref = np.unpackbits(np.frombuffer(bytes.fromhex("10001020000840000480000200000100600000c00001c00003e00007ffc00fffe00000700000300000300000380000300000700000e00007c0003f00000001000001800002400004"),dtype=np.uint8)).reshape(mask.shape)
    return 2*(mask*ref).sum()/(mask.sum()+ref.sum()) > .80


def submenu_back(frame_rgb, lines, wrong_sub_name=None):
    """Require a submenu and a uniquely located control, with no room/modal cues."""
    # Spectate lists contain real room names. Require both the header and
    # the curved arrow before exempting these rows from the in-game guard.
    if (frame_rgb is not None and any(
            .075 <= l["u"] <= .24 and .02 <= l["v"] <= .13 and
            _label(l) in {"观战","觀戰","観戦","spectate"} for l in lines)
            and _curved_back(frame_rgb)):
        return dict(menu="观战", u=50/1280, v=56/720, method="spectate_back")
    menu = wrong_sub_name
    buttons = []
    for line in lines:
        name, u, v = _label(line), line["u"], line["v"]
        if _BLOCK.search(name):
            return None
        if .07 <= u <= .38 and .01 <= v <= .16 and name in _MENUS:
            menu = menu or name
        if .01 <= u <= .18 and .01 <= v <= .15 and name.lstrip("<《‹〈←") in _BACK:
            buttons.append((u, v))
    if not menu or lobby_landmarks(lines)["lobby"]:
        return None
    method = "ocr_submenu_back"
    if not buttons and frame_rgb is not None:
        rgb = np.asarray(frame_rgb)
        if rgb.ndim != 3 or rgb.shape[2] < 3 or min(rgb.shape[:2]) < 240:
            return None
        buttons = list(_arrows(rgb))
        method = "cv_submenu_chevron"
    if len(buttons) != 1:
        return None
    u, v = buttons[0]
    return dict(menu=menu, u=float(u), v=float(v), method=method)
