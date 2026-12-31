"""Binary glyph descriptors only, in normalized viewport coordinates."""
import numpy as np
from PIL import Image

RANK = "fe7fbff004e03f430170ea38c800409000880c0421810c083e24033838cc0403781b980107c812982e071030b0220020013043026e007041e2fe00e009c0c00000008000001f"
FRIEND = "0100b3ffff01000003ff03800c00000e0018000007803009e004803008c00d006018000a00f0107c1a03d8139819838c321011f30f203001e307017000e006026000000000e0"
REWARD = "000000000004038100003c0a81706038038370000e0381e0a464130320ee661383404a6c33e181622c0381f15a2c0f03c13a0c020101b2220001204401010000000000000000"

AGAIN = "00000000001e030000001c070000bc0c070000b81e038000d01e0781f1941e0fc7f8be1f0f0600de3f8780019c720fc00114320ae00004120200000c00000000000000000000"
OK = "0000000000000c00000000cf806380079b0023800607c00180061ec0c38007d7c3c3000edec043800f9fc043c00316c067e00036c0cc700003c0003800000000000000000000"


def overlay(frame, text):
    """Match foreground labels before taking any action on the underlying screen."""
    h,w = frame.shape[:2]
    if w < 480 or h < 270:
        return None
    def roi(x,y,r,b):
        return frame[round(h*y/720):round(h*b/720),round(w*x/1280):round(w*r/1280),:3]
    def score(box, code, dark=False):
        a = np.asarray(Image.fromarray(roi(*box)).resize((40,14)), dtype=float)
        mask = a.mean(2)<93 if dark else (a[:,:,0]>213)&(a[:,:,1]>170)&(a[:,:,2]<183)
        ref = np.unpackbits(np.frombuffer(bytes.fromhex(code),dtype=np.uint8)).reshape(mask.shape)
        return 2*(ref*mask).sum() / (mask.sum()+ref.sum())
    # A dual-button rematch question is independent of the settlement buttons behind it.
    _destructive = (
        "购买", "購買", "支付", "退出", "放弃", "放棄", "注销", "註銷",
        "取消匹配", "取消配對", "取消排队", "課金", "購入", "決済", "退室", "解散",
        "ログアウト", "logout", "quit", "purchase",
    )
    _rematch_cues = (
        "再来一场", "再来一局", "再來一場", "再來一局", "匹配对局", "要再进行", "继续匹配",
        "もう一局", "もう一回", "もう一度", "一局", "参加", "対局", "对局",
        "playagain", "rematch", "anothergame", "anothermatch", "anotherround", "nextmatch",
    )
    compact = "".join(str(text or "").casefold().split())
    if any(t in compact for t in _rematch_cues) and not any(d in compact for d in _destructive):
        l = roi(437,508,616,549).astype(float)
        r = roi(663,508,843,549).astype(float)
        yellow = (l[:,:,0]>195)&(l[:,:,1]>130)&(l[:,:,0]-l[:,:,2]>58)
        blue = (r[:,:,2]-r[:,:,0]>37)&(r[:,:,2]>105)
        if yellow.mean()>.62 and blue.mean()>.62 and roi(421,415,853,485).mean()<95:
            return "rematch"
    if score((544,140,752,193),REWARD)>.74:
        return "reward"
    if (
        not any(d in compact for d in _destructive)
        and any(k in compact for k in (
            "获得奖励", "获得奖", "獲得獎勵", "獲得獎", "奖励获得", "獎勵獲得",
            "领取成功", "领取成", "領取成功", "領取成",
            "报酬获得", "报酬获", "報酬獲得", "報酬獲",
            "获得しました", "獲得しました", "ギフト獲得", "ギフト获",
            "rewardobtained", "rewardsclaimed",
        ))
    ):
        return "reward"
    if (score((788,176,1004,244),RANK,True)>.78 and
            score((788,462,1004,530),FRIEND,True)>.74):
        return "lobby"
    # Relative letter contrast is stable across background art. Require
    # foreground brightness as well, so dimmed controls under a modal never fire.
    if roi(1058,640,1200,680)[:,:,0].mean()>165:
        def lettering(box, code, light):
            a = np.array(Image.fromarray(roi(*box)).convert("L").resize((40,14)),float)
            if a.max()-a.min()<45:
                return False
            mid = (a.max()+a.min())/2
            mask = a>mid if light else a<mid
            ref = np.unpackbits(np.frombuffer(bytes.fromhex(code),dtype=np.uint8)).reshape(mask.shape)
            return 2*(ref*mask).sum()/(mask.sum()+ref.sum()) > .68
        if lettering((902,645,1008,675),AGAIN,True) and lettering((1103,645,1161,675),OK,False):
            return "again"
    return None
