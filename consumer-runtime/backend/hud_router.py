"""HUD telemetry ingestion, SSE state stream, and script handback routes for /hud/."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from core.rules.shanten import analyze_discards, calculate_shanten_34, compute_ukeire_for_13_hand
from core.rules.tiles import tile34_to_mjai, tiles_mjai_to_counts34


class HudIngestReq(BaseModel):
    hwnd: Optional[int] = None
    pid: Optional[int] = None
    generation: Optional[int] = None
    decision_epoch: Optional[int] = None
    event: str = "state"
    mjai_event: Optional[Dict[str, Any]] = None
    table: Optional[Dict[str, Any]] = None
    decision_analysis: Optional[Dict[str, Any]] = None
    risk_analysis: Optional[Dict[str, Any]] = None
    ts_ms: Optional[int] = None


class HudHandbackReq(BaseModel):
    client_id: Optional[str] = None
    ttl_sec: Optional[float] = None


def build_consumer_hud_analysis(
    obs: Any,
    dec: Any,
    eff_list: Optional[List[Dict[str, Any]]] = None,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Convert Consumer UnifiedObservation + DecisionResponse into unified HUD analysis payloads."""
    shanten = int(obs.own_hand.shanten) if obs is not None else 8
    ukeire_count = 0
    eff_tiles: List[str] = []
    by_discard: Dict[str, Dict[str, Any]] = {}
    eff_cands: List[Dict[str, Any]] = []

    if obs is not None:
        h34 = tiles_mjai_to_counts34(obs.own_hand.tiles)
        vis34 = list(obs.visible_counts34)
        for i in range(34):
            if h34[i] > vis34[i]:
                vis34[i] = h34[i]
        total_t = sum(h34)
        melds_cnt = len(obs.own_hand.melds)
        shanten = int(calculate_shanten_34(h34, melds_count=melds_cnt)) if total_t > 0 else shanten
        if total_t % 3 == 2:
            em = analyze_discards(h34, vis34, melds_count=melds_cnt)
            sorted_eff = sorted(em.values(), key=lambda x: (x.shanten, -x.ukeire_count, x.discard_tile34))
            for item in sorted_eff:
                entry = {
                    "tile": item.discard_mjai,
                    "shanten_after": int(item.shanten),
                    "ukeire": int(item.ukeire_count),
                    "effective_tiles": list(item.effective_tiles),
                    "efficiency_score": float(item.normalized_efficiency),
                }
                by_discard[item.discard_mjai] = entry
                eff_cands.append(entry)
            if sorted_eff:
                ukeire_count = int(sorted_eff[0].ukeire_count)
                eff_tiles = list(sorted_eff[0].effective_tiles)
        elif total_t % 3 == 1:
            cnt, imp = compute_ukeire_for_13_hand(h34, vis34, melds_count=melds_cnt, base_shanten=shanten)
            ukeire_count = int(cnt)
            eff_tiles = [tile34_to_mjai(i) for i in imp if 0 <= i < 34]

    action_scores: Dict[str, Dict[str, Any]] = {}
    ranked_options: List[Dict[str, Any]] = []
    defense_ranking: List[Dict[str, Any]] = []
    cand_by_tile: Dict[str, Any] = {}

    if dec is not None and getattr(dec, "candidates", None):
        for idx, c in enumerate(dec.candidates):
            k = c.action.key()
            t = c.action.tile
            q_raw = float((c.metrics.score or {}).get("model_q_raw", c.model_score))
            q_norm = float(c.model_score)
            prob = float((c.metrics.probability or {}).get("policy_probability", c.model_score))
            deal_in = float((c.metrics.probability or {}).get("deal_in_probability", max(0.0, 1.0 - c.safety_score)))
            ev_val = round(float(c.final_score), 2)
            action_scores[k] = {
                "q_raw": round(q_raw, 5),
                "q_norm": round(q_norm, 4),
                "probability": round(prob, 5),
                "adjusted_score": round(float(c.final_score), 4),
                "expected_value": ev_val,
                "deal_in_risk": round(deal_in, 4),
            }
            if t and c.action.type == "discard" and t not in cand_by_tile:
                cand_by_tile[t] = (c, q_raw, q_norm, prob, deal_in)
            d_eff = by_discard.get(t) if (t and c.action.type == "discard") else None
            if idx < 12:
                ranked_options.append({
                    "rank": idx + 1,
                    "action": k,
                    "tile": t,
                    "q_raw": round(q_raw, 5),
                    "q_norm": round(q_norm, 4),
                    "probability": round(prob, 5),
                    "adjusted_score": round(float(c.final_score), 4),
                    "expected_value": ev_val,
                    "tile_efficiency": float(c.tile_efficiency),
                    "shanten_after": c.shanten_after if c.shanten_after is not None else (d_eff["shanten_after"] if d_eff else shanten),
                    "ukeire_after": c.ukeire_after if c.ukeire_after is not None else (d_eff["ukeire"] if d_eff else None),
                    "deal_in_risk": round(deal_in, 4),
                })

        def_discards = [c for c in dec.candidates if c.action.type == "discard"]
        def_pool = def_discards if def_discards else [c for c in dec.candidates if c.action.type == "pass"]
        def_sorted = sorted(
            def_pool,
            key=lambda c: (
                float((c.metrics.probability or {}).get("deal_in_probability", 1.0 - c.safety_score)),
                -float(c.safety_score),
                -float(c.final_score),
            ),
        )
        for idx, c in enumerate(def_sorted[:10]):
            deal_in = round(
                float((c.metrics.probability or {}).get("deal_in_probability", max(0.0, 1.0 - c.safety_score))),
                4,
            )
            defense_ranking.append({
                "rank": idx + 1,
                "tile": c.action.tile or c.action.type,
                "action": c.action.key(),
                "deal_in_prob": deal_in,
                "safety_score": round(float(c.safety_score), 4),
                "q_raw": round(float((c.metrics.score or {}).get("model_q_raw", c.model_score)), 5),
                "q_norm": round(float(c.model_score), 4),
                "probability": round(float((c.metrics.probability or {}).get("policy_probability", c.model_score)), 5),
            })

    top = ranked_options[0] if ranked_options else None
    best_eff = eff_cands[0] if eff_cands else (eff_list[0] if eff_list else None)
    decision_analysis: Dict[str, Any] = {
        "best_action": dec.recommended_action.key() if dec is not None else None,
        "mortal_best_action": (dec.model_raw or {}).get("best_action") if dec is not None else None,
        "overridden_by_strategy": False,
        "action_scores": action_scores,
        "tile_efficiency": {
            "shanten": shanten,
            "current_ukeire": ukeire_count,
            "best_tile": best_eff["tile"] if best_eff else None,
            "effective_tiles": eff_tiles,
            "candidates": eff_cands[:10],
        },
        "expected_value": {
            "best_action": dec.recommended_action.key() if dec is not None else None,
            "q_raw": top["q_raw"] if top else 0.0,
            "q_norm": top["q_norm"] if top else 0.0,
            "probability": top["probability"] if top else 0.0,
            "expected_utility": top["expected_value"] if top else 0.0,
            "deal_in_risk": top["deal_in_risk"] if top else 0.0,
        },
        "ranked_options": ranked_options,
    }

    rv = (dec.risk_view or {}) if dec is not None else {}
    danger_by_tile: Dict[str, float] = dict(rv.get("danger_by_tile") or {})
    hand_tiles = list(obs.own_hand.tiles) if obs is not None else []
    hand_set = set(hand_tiles)
    safe_pool = set(danger_by_tile.keys()) | hand_set | set(cand_by_tile.keys())
    safe_tiles: List[Dict[str, Any]] = []
    for t in safe_pool:
        cand_info = cand_by_tile.get(t)
        prob = round(
            float(danger_by_tile[t])
            if t in danger_by_tile
            else (cand_info[4] if cand_info else 0.05),
            4,
        )
        in_hand = t in hand_set or cand_info is not None
        safe_tiles.append({
            "tile": t,
            "base_tile": t.rstrip("r") if t.endswith("r") else t,
            "deal_in_prob": prob,
            "safety_score": round(max(0.0, 1.0 - prob), 4),
            "in_hand": bool(in_hand),
            "q_norm": round(cand_info[2], 4) if cand_info else 0.0,
        })
    safe_tiles.sort(
        key=lambda x: (x["deal_in_prob"], 0 if x["in_hand"] else 1, -x["q_norm"], x["tile"])
    )

    tenpai_probs = {str(k): float(v) for k, v in (rv.get("tenpai_probs") or {}).items()}
    risk_analysis: Dict[str, Any] = {
        "shanten": shanten,
        "effective_ukeire": {
            "count": ukeire_count,
            "tiles": eff_tiles,
            "by_discard": by_discard,
        },
        "safe_tiles": safe_tiles[:14],
        "defense_ranking": defense_ranking,
        "tenpai_by_seat": tenpai_probs,
        "max_opponent_tenpai": float(rv.get("max_threat_tenpai_prob") or (max(tenpai_probs.values()) if tenpai_probs else 0.0)),
        "table_danger_level": float(rv.get("table_danger_level") or 0.0),
    }
    return decision_analysis, risk_analysis


def state_sse_response(rt: Any, request: Request, once: bool = False) -> StreamingResponse:
    """Create a text/event-stream SSE response pushing live snapshot updates on every game/control event."""
    async def gen():
        binding = rt.hud_binding
        q = rt.event_bus.subscribe_sse()
        try:
            init_snap = rt.snapshot()
            init_snap["event"] = init_snap.get("event") or "connected"
            yield f"retry: 2000\n\nevent: state\ndata: {json.dumps(init_snap, ensure_ascii=False)}\n\n"
            if once:
                return
            while not await request.is_disconnected():
                try:
                    item = await asyncio.wait_for(q.get(), timeout=5.0)
                    if binding != rt.hud_binding:
                        rt.event_bus.unsubscribe_sse(q)
                        binding = rt.hud_binding
                        q = rt.event_bus.subscribe_sse()
                        snap = rt.snapshot()
                        evt_name = "window_changed"
                    else:
                        snap = dict(item.get("data") or {})
                        if snap.get("hud_binding", binding) != binding:
                            continue
                        evt_name = item.get("event") or "state"
                    snap["event"] = evt_name
                    yield f"event: state\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    snap = await asyncio.to_thread(rt.snapshot)
                    if snap.get("hud_binding", binding) != binding:
                        continue
                    snap["event"] = "hud_heartbeat"
                    yield f"event: state\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"
        finally:
            rt.event_bus.unsubscribe_sse(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def build_hud_router(rt: Any, push) -> APIRouter:
    r = APIRouter(tags=["hud"])

    @r.post("/api/hud/ingest")
    async def hud_ingest(req: HudIngestReq) -> Dict[str, Any]:
        async with rt.hud_gate:
            data = req.model_dump()
            rt.check_hud_binding(data)
            rt.ingest_live_hud(data)
        snap = await push(f"hud_{req.event}")
        return {
            "ok": True,
            "seq": snap.get("seq"),
            "event": req.event,
            "source": snap.get("telemetry_source"),
        }

    @r.post("/api/hud/clear")
    async def hud_clear() -> Dict[str, Any]:
        rt.ingest_live_hud(None)
        snap = await push("hud_cleared")
        return {"ok": True, "seq": snap.get("seq"), "source": snap.get("telemetry_source")}

    @r.get("/api/hud/stream")
    async def hud_stream(request: Request, once: bool = False) -> StreamingResponse:
        return state_sse_response(rt, request, once=once)

    @r.get("/api/state/stream")
    async def state_stream(request: Request, once: bool = False) -> StreamingResponse:
        return state_sse_response(rt, request, once=once)

    @r.post("/api/hud/handback")
    async def hud_handback(req: Optional[HudHandbackReq] = None) -> Dict[str, Any]:
        """Restore script control lease after human_takeover when handing control back from HUD."""
        lease = rt.control
        cid = (req.client_id if req and req.client_id else None) or (
            lease.revoked.get("client_id") if isinstance(lease.revoked, dict) else None
        )
        if not cid:
            return {"ok": False, "restored": False, "control": rt.control_view(), "reason": "no_revoked_holder"}
        ttl = float(req.ttl_sec) if (req and req.ttl_sec is not None) else float(lease.ttl_sec or 30.0)
        lease.grant(cid, ttl, lease.label)
        snap = await push("control_handback")
        return {"ok": True, "restored": True, "control": snap.get("control")}

    @r.get("/api/models/zoo")
    async def get_models_zoo() -> Dict[str, Any]:
        return await asyncio.to_thread(rt.monitor.mortal_client.get_catalog)

    @r.post("/api/models/live")
    async def set_live_model(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
        purpose = str(payload.get("purpose") or "live").strip().lower()
        model_id = str(payload.get("model_id") or payload.get("id") or "").strip()
        warmup = bool(payload.get("warmup", True))
        if not model_id:
            raise HTTPException(status_code=400, detail="model_id is required")
        try:
            if purpose in ("review", "simulate", "baseline"):
                out = await asyncio.to_thread(rt.monitor.mortal_client.select_role, purpose, model_id)
                await push("model_selected")
                return {"ok": True, "purpose": purpose, "model_id": model_id, **out}
            if purpose != "live":
                raise ValueError("不支持的模型用途")
            res = await asyncio.to_thread(rt.monitor.mortal_client.set_live_model, model_id, warmup=warmup)
        except (ValueError, SystemExit) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        rt.monitor.sync_model_revision()
        rt.monitor._record_trace("ENGINE", f"实时/HUD 模型已切换为: {model_id}")
        await push("live_model_changed")
        return {
            **res,
            "live_model": rt.monitor.get_status().get("live_model"),
        }

    @r.get("/api/hud/preferences")
    async def get_hud_preferences() -> Dict[str, Any]:
        return {"ok": True, "preferences": rt.hud_prefs.get(include_bg_image=True)}

    @r.post("/api/hud/preferences")
    async def update_hud_preferences(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="preferences object is required")
        persist = str(getattr(rt, "profile", "default")).strip().lower() == "default"
        try:
            updated = rt.hud_prefs.update(payload, persist=persist)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail="HUD 设置保存失败，请检查配置格式和目录写入权限") from exc
        await push("hud_preferences_updated")
        return {"ok": True, "preferences": updated}

    return r
