SOURCE = r"""import com.epsilon.calculate.shape.HandShapeAnalyzer;
import com.epsilon.client.ObservedRoundState;
import com.epsilon.client.riichi.MjaiRoundState;
import com.epsilon.config.settings.SettingsLoader;
import com.epsilon.core.Action;
import com.epsilon.core.GameState;
import com.epsilon.core.Hand;
import com.epsilon.core.Meld;
import com.epsilon.core.PublicObservation;
import com.epsilon.core.Tile;
import com.epsilon.core.TurnEvent;
import com.epsilon.engine.ActionGenerator;
import com.epsilon.engine.EngineActionBuffer;
import com.epsilon.engine.PostCallDiscards;
import com.epsilon.prism.play.SnapshotScorer;
import com.epsilon.spi.ReviewEvaluation;
import com.google.gson.Gson;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Persistent MJAI -> Epsilon PRISM 4P inference bridge (stdin/stdout JSON-lines).
 * Keeps SnapshotScorer & DJL libtorch warm so each decision takes milliseconds.
 */
public final class Epsilon4pBridge {
    private static final String[] TILE34 = {
        "1m","2m","3m","4m","5m","6m","7m","8m","9m",
        "1p","2p","3p","4p","5p","6p","7p","8p","9p",
        "1s","2s","3s","4s","5s","6s","7s","8s","9s",
        "E","S","W","N","P","F","C"
    };
    private static final Set<String> ROUND_EVENTS = Set.of(
        "start_kyoku", "tsumo", "dahai", "chi", "pon",
        "daiminkan", "ankan", "kakan", "reach", "reach_accepted",
        "dora", "hora", "ryukyoku", "end_kyoku"
    );
    private static final Gson GSON = new Gson();

    private static String tileStr(int tileType, boolean isAka) {
        if (tileType < 0 || tileType >= TILE34.length) return "?";
        if (isAka) {
            if (tileType == Tile.M5) return "5mr";
            if (tileType == Tile.P5) return "5pr";
            if (tileType == Tile.S5) return "5sr";
        }
        return TILE34[tileType];
    }

    private static String toMortalAction(Action act, boolean atKanSelect, boolean reachStage) {
        Action.Type t = act.type();
        if (atKanSelect && t.isKan()) {
            return "discard:" + tileStr(act.tileType(), false);
        }
        switch (t) {
            case DAHAI:
                return "discard:" + tileStr(act.tileType(), act.tileSelection().usesAkaTileFromHand());
            case RIICHI_DAHAI:
                if (reachStage) {
                    return "discard:" + tileStr(act.tileType(), act.tileSelection().usesAkaTileFromHand());
                }
                return "riichi";
            case CHI: {
                int rel = act.tileType() - act.chiSequenceBaseTileType();
                if (rel == 0) return "chi_low";
                if (rel == 1) return "chi_mid";
                return "chi_high";
            }
            case PON:
                return "pon";
            case DAIMINKAN:
            case ANKAN:
            case KAKAN:
                return "kan";
            case TSUMO_AGARI:
            case RON_AGARI:
                return "hora";
            case KYUSHU_KYUHAI:
                return "ryukyoku";
            case PASS:
            default:
                return "pass";
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 1) {
            System.err.println("Usage: Epsilon4pBridge <snapshot_dir> [model_id]");
            System.exit(2);
        }
        Path snapDir = Path.of(args[0]);
        String modelId = args.length > 1 ? args[1] : "epsilon-prism-4p-v760";

        long tLoad0 = System.nanoTime();
        SettingsLoader settings = SettingsLoader.fromResource("prism/settings.toml");
        SnapshotScorer scorer = SnapshotScorer.open(snapDir, settings);
        ActionGenerator ag = new ActionGenerator();
        HandShapeAnalyzer shape = new HandShapeAnalyzer();
        long loadMs = Math.round((System.nanoTime() - tLoad0) / 1_000_000.0);

        Map<String, Object> ready = new LinkedHashMap<>();
        ready.put("ready", true);
        ready.put("engine", modelId + " (Java/PRISM 4P)");
        ready.put("model_id", modelId);
        ready.put("load_ms", loadMs);
        System.out.println(GSON.toJson(ready));
        System.out.flush();

        BufferedReader reader = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String line;
        while ((line = reader.readLine()) != null) {
            line = line.trim();
            if (line.isEmpty()) continue;
            long t0 = System.nanoTime();
            try {
                JsonObject req = JsonParser.parseString(line).getAsJsonObject();
                int seat = req.get("seat").getAsInt();
                boolean atKanSelect = req.has("at_kan_select") && req.get("at_kan_select").getAsBoolean();
                JsonArray rawEvents = req.getAsJsonArray("events");

                // Slice from latest start_kyoku and strip non-round events like start_game
                int lastStart = 0;
                List<String> parsedStrings = new ArrayList<>(rawEvents.size());
                String lastType = "";
                int lastActor = -1;
                for (int i = 0; i < rawEvents.size(); i++) {
                    JsonElement el = rawEvents.get(i);
                    String s = el.isJsonPrimitive() ? el.getAsString() : GSON.toJson(el);
                    JsonObject obj = JsonParser.parseString(s).getAsJsonObject();
                    String tp = obj.has("type") ? obj.get("type").getAsString() : "";
                    if ("start_kyoku".equals(tp)) lastStart = parsedStrings.size();
                    if (ROUND_EVENTS.contains(tp)) {
                        parsedStrings.add(s);
                        lastType = tp;
                        lastActor = obj.has("actor") ? obj.get("actor").getAsInt() : -1;
                    }
                }
                JsonArray feed = new JsonArray();
                for (int i = lastStart; i < parsedStrings.size(); i++) {
                    feed.add(parsedStrings.get(i));
                }

                boolean reachStage = "reach".equals(lastType) && lastActor == seat;
                MjaiRoundState mrs = new MjaiRoundState(seat);
                if (feed.size() > 0) {
                    mrs.apply(feed);
                }

                ObservedRoundState ors = mrs.round();
                GameState gs = ors.state();
                PublicObservation obs = new PublicObservation(gs, seat);
                List<Action> legal = new ArrayList<>();
                TurnEvent te = obs.turnEvent();
                if (reachStage && te instanceof TurnEvent.Draw) {
                    // SnapshotScorer requires each RIICHI_DAHAI to have its paired DAHAI in the
                    // candidate list; score both together, then filter output to RIICHI_DAHAI only.
                    List<Action> riichiOnly = new ArrayList<>();
                    ag.generateRiichiDahaiActionsInto(riichiOnly, ors.selfTiles(), (TurnEvent.Draw) te);
                    if (!riichiOnly.isEmpty()) {
                        legal.addAll(riichiOnly);
                        for (Action ra : riichiOnly) {
                            Action dama = Action.dahai(ra.tileType(), ra.tileSelection());
                            if (!legal.contains(dama)) {
                                legal.add(dama);
                            }
                        }
                    } else {
                        ag.generateTurnActionsInto(legal, gs, seat, (TurnEvent.Draw) te);
                    }
                } else if (te instanceof TurnEvent.Draw) {
                    TurnEvent.Draw d = (TurnEvent.Draw) te;
                    if (d.player() == seat) {
                        ag.generateTurnActionsInto(legal, gs, seat, d);
                    }
                } else if (te instanceof TurnEvent.ResponseSource) {
                    ag.generateResponseActionsInto(legal, gs, seat, (TurnEvent.ResponseSource) te);
                }

                // After hero calls chi/pon, MjaiRoundState emits TurnEvent.None (no draw occurs).
                // Generate legal post-call discards (enforcing Kuikae swap restrictions via PostCallDiscards).
                if (legal.isEmpty() && !reachStage && ("chi".equals(lastType) || "pon".equals(lastType)) && lastActor == seat && gs.currentPlayer() == seat) {
                    Hand selfHand = ors.selfTiles();
                    int mc = selfHand.meldCount();
                    if (mc > 0) {
                        Meld latestMeld = selfHand.meld(mc - 1);
                        EngineActionBuffer postBuf = new EngineActionBuffer();
                        PostCallDiscards.generateInto(selfHand, latestMeld, postBuf);
                        legal.addAll(postBuf);
                    }
                    if (legal.isEmpty()) {
                        long mask = selfHand.concealedTileTypeMask();
                        while (mask != 0L) {
                            int tt = Long.numberOfTrailingZeros(mask);
                            if (selfHand.hasAkaTile(tt)) {
                                legal.add(Action.dahai(tt, true));
                                if (selfHand.hasNonAkaTile(tt)) {
                                    legal.add(Action.dahai(tt, false));
                                }
                            } else {
                                legal.add(Action.dahai(tt));
                            }
                            mask &= (mask - 1L);
                        }
                    }
                }

                Map<String, Object> actionsOut = new LinkedHashMap<>();
                String bestAction = "pass";
                if (!legal.isEmpty()) {
                    float[] scores = scorer.scores(obs, legal);
                    if (reachStage) {
                        List<Action> rLegal = new ArrayList<>();
                        List<Float> rScores = new ArrayList<>();
                        for (int i = 0; i < legal.size(); i++) {
                            if (legal.get(i).type() == Action.Type.RIICHI_DAHAI) {
                                rLegal.add(legal.get(i));
                                rScores.add(scores[i]);
                            }
                        }
                        if (!rLegal.isEmpty()) {
                            legal = rLegal;
                            scores = new float[rScores.size()];
                            for (int i = 0; i < rScores.size(); i++) {
                                scores[i] = rScores.get(i);
                            }
                        }
                    } else if (atKanSelect) {
                        List<Action> kLegal = new ArrayList<>();
                        List<Float> kScores = new ArrayList<>();
                        for (int i = 0; i < legal.size(); i++) {
                            if (legal.get(i).type().isKan()) {
                                kLegal.add(legal.get(i));
                                kScores.add(scores[i]);
                            }
                        }
                        if (!kLegal.isEmpty()) {
                            legal = kLegal;
                            scores = new float[kScores.size()];
                            for (int i = 0; i < kScores.size(); i++) {
                                scores[i] = kScores.get(i);
                            }
                        }
                    }
                    float[] probs = ReviewEvaluation.softmax(scores, 1.0);
                    float sMin = Float.POSITIVE_INFINITY;
                    float sMax = Float.NEGATIVE_INFINITY;
                    for (float v : scores) {
                        if (v < sMin) sMin = v;
                        if (v > sMax) sMax = v;
                    }
                    double span = Math.max(1e-5, sMax - sMin);

                    // Aggregate by Mortal action key (best score / summed prob)
                    Map<String, double[]> agg = new LinkedHashMap<>();
                    for (int i = 0; i < legal.size(); i++) {
                        String k = toMortalAction(legal.get(i), atKanSelect, reachStage);
                        double qRaw = scores[i];
                        double p = probs[i];
                        double[] cur = agg.get(k);
                        if (cur == null) {
                            agg.put(k, new double[]{qRaw, p});
                        } else {
                            if (qRaw > cur[0]) cur[0] = qRaw;
                            cur[1] += p;
                        }
                    }

                    double bestQ = Double.NEGATIVE_INFINITY;
                    for (Map.Entry<String, double[]> ent : agg.entrySet()) {
                        double qRaw = ent.getValue()[0];
                        double prob = ent.getValue()[1];
                        double qNorm = Math.min(0.99, Math.max(0.15, 0.18 + 0.80 * ((qRaw - sMin) / span)));
                        if (legal.size() == 1) qNorm = 0.99;
                        Map<String, Object> row = new LinkedHashMap<>();
                        row.put("q_raw", Math.round(qRaw * 100000.0) / 100000.0);
                        row.put("q_norm", Math.round(qNorm * 10000.0) / 10000.0);
                        row.put("prob", Math.round(prob * 100000.0) / 100000.0);
                        actionsOut.put(ent.getKey(), row);
                        if (qRaw > bestQ) {
                            bestQ = qRaw;
                            bestAction = ent.getKey();
                        }
                    }
                }

                int shanten = 8;
                try {
                    shanten = shape.calculateMinimum(ors.selfTiles().copyConcealedTileCounts(), ors.selfTiles().meldCount());
                } catch (Exception ignored) {
                }

                Map<String, Object> selfView = new LinkedHashMap<>();
                selfView.put("shanten", shanten);

                Map<String, Object> resp = new LinkedHashMap<>();
                resp.put("engine", modelId + " (Java/PRISM 4P)");
                resp.put("model_id", modelId);
                resp.put("seat", seat);
                resp.put("event_count", rawEvents.size());
                resp.put("legal_count", legal.size());
                resp.put("self_view", selfView);
                resp.put("best_action", bestAction);
                resp.put("actions", actionsOut);
                resp.put("latency_ms", Math.round((System.nanoTime() - t0) / 1_000_000.0 * 100.0) / 100.0);
                System.out.println(GSON.toJson(resp));
                System.out.flush();
            } catch (Throwable err) {
                Map<String, Object> errMap = new LinkedHashMap<>();
                errMap.put("error", err.getClass().getSimpleName() + ": " + String.valueOf(err.getMessage()));
                System.out.println(GSON.toJson(errMap));
                System.out.flush();
            }
        }
        scorer.close();
    }
}
"""
