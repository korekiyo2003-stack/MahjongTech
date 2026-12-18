"""ObservationAdapter converting environment state into strict-boundary UnifiedObservation."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Set

from core.events.mjai import UnifiedAction
from core.observation.models import (
    MeldView,
    OpponentBeliefView,
    OracleStateView,
    OwnHandView,
    PublicTableView,
    UnifiedObservation,
)
from core.rules.danger import compute_tile_danger_matrix, estimate_opponent_tenpai_probs
from core.rules.shanten import calculate_shanten_34, compute_ukeire_for_13_hand
from core.rules.tiles import (
    mjai_to_tile34,
    tile34_to_mjai,
    tiles_mjai_to_counts34,
)
from core.rules.yaku import estimate_hand_value
from core.state_store.store import GameStateStore


class ObservationAdapter:
    """Builds UnifiedObservation while enforcing own/public/belief/oracle boundaries."""

    def build_from_store(
        self,
        store: GameStateStore,
        seat: int,
        legal_actions: Sequence[UnifiedAction],
        source_env: str = "riichienv",
        allow_oracle: bool = False,
        oracle_hands: Optional[List[List[str]]] = None,
        wall_remaining_tiles: Optional[List[str]] = None,
    ) -> UnifiedObservation:
        public_table = store.to_public_table_view()
        own_tiles = [t for t in store.hands[seat] if t != "?"]
        own_melds = [m.model_copy() for m in store.melds[seat]]
        own_counts34 = tiles_mjai_to_counts34(own_tiles)

        # Count all visible tiles strictly from own hand + public table
        visible34 = list(own_counts34)
        for ind in public_table.dora_indicators:
            if ind and ind != "?":
                visible34[mjai_to_tile34(ind)] += 1
        for seat_disc in public_table.discards:
            for tile in seat_disc:
                if tile and tile != "?":
                    visible34[mjai_to_tile34(tile)] += 1
        for seat_melds in public_table.melds:
            for meld in seat_melds:
                for tile in meld.tiles:
                    if tile and tile != "?":
                        visible34[mjai_to_tile34(tile)] += 1
        visible34 = [min(4, c) for c in visible34]

        melds_count = len(own_melds)
        shanten = calculate_shanten_34(own_counts34, melds_count=melds_count)
        waits: List[str] = []
        if shanten == 0 and sum(own_counts34) in (13, 10, 7, 4, 1):
            _, wait_t34s = compute_ukeire_for_13_hand(
                own_counts34, visible34, melds_count=melds_count, base_shanten=0
            )
            waits = [tile34_to_mjai(t) for t in wait_t34s]

        seat_wind_idx = (seat - public_table.oya) % 4
        hand_val = estimate_hand_value(
            hand_mjai=own_tiles,
            melds_tiles=[m.tiles for m in own_melds],
            dora_indicators_mjai=public_table.dora_indicators,
            round_wind_idx=public_table.round_wind_index,
            seat_wind_idx=seat_wind_idx,
            is_riichi=public_table.riichi_declared[seat],
            is_dealer=(seat == public_table.oya),
        )

        own_hand = OwnHandView(
            seat=seat,
            tiles=own_tiles,
            drawn_tile=store.drawn_tile if seat == store.self_seat else (own_tiles[-1] if len(own_tiles) % 3 == 2 else None),
            melds=own_melds,
            is_riichi=public_table.riichi_declared[seat],
            is_tenpai=(shanten <= 0),
            shanten=shanten,
            waits=waits,
            potential_yaku=hand_val.potential_yaku,
            dora_count=hand_val.dora_count,
            estimated_han=hand_val.estimated_han,
            expected_win_points=hand_val.expected_win_points,
        )

        discards34_by_seat: Dict[int, List[int]] = {
            s: [mjai_to_tile34(t) for t in public_table.discards[s] if t != "?"]
            for s in range(4)
        }
        dora_ind34 = [mjai_to_tile34(t) for t in public_table.dora_indicators if t != "?"]
        melds_counts = [len(public_table.melds[s]) for s in range(4)]

        tenpai_probs = estimate_opponent_tenpai_probs(
            self_seat=seat,
            riichi_declared=public_table.riichi_declared,
            melds_counts=melds_counts,
            turn=public_table.turn,
        )
        danger_matrix = compute_tile_danger_matrix(
            self_seat=seat,
            visible34=visible34,
            genbutsu_by_seat=store.genbutsu_by_seat,
            discards_by_seat=discards34_by_seat,
            riichi_declared=public_table.riichi_declared,
            melds_counts=melds_counts,
            dora_indicators34=dora_ind34,
            turn=public_table.turn,
        )
        danger_by_tile = {entry.tile_mjai: entry.deal_in_prob for entry in danger_matrix.values()}
        danger_reasons = {entry.tile_mjai: entry.reason for entry in danger_matrix.values()}

        opponent_belief = OpponentBeliefView(
            tenpai_probs=tenpai_probs,
            danger_by_tile=danger_by_tile,
            danger_reasons=danger_reasons,
            opponent_aggression={
                s: round(min(1.0, 0.35 + 0.45 * float(public_table.riichi_declared[s]) + 0.15 * melds_counts[s]), 3)
                for s in range(4)
                if s != seat
            },
        )

        oracle_view: Optional[OracleStateView] = None
        if allow_oracle and source_env in ("riichienv", "replay") and oracle_hands is not None:
            oracle_view = OracleStateView(
                all_hands=[list(h) for h in oracle_hands],
                wall_remaining_tiles=list(wall_remaining_tiles or []),
                authorized_for_training_only=True,
            )

        return UnifiedObservation(
            game_id=store.game_id,
            source_env=source_env,  # type: ignore[arg-type]
            seat=seat,
            own_hand=own_hand,
            public_table=public_table,
            opponent_belief=opponent_belief,
            oracle_state=oracle_view,
            legal_actions=list(legal_actions),
            visible_counts34=visible34,
        )
