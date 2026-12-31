SOURCE = r"""import com.epsilon.agent.observe.Observation;
import com.epsilon.agent.observe.ObservationBatch;
import com.epsilon.agent.observe.ObservationWriter;
import com.epsilon.agent.policy.Evaluation;
import com.epsilon.agent.policy.ModelFamily;
import com.epsilon.agent.policy.Policy;
import com.epsilon.agent.policy.PolicyOptions;
import com.epsilon.agent.policy.Series;
import com.epsilon.mahjong.action.Action;
import com.epsilon.mahjong.action.Meld;
import com.epsilon.mahjong.client.LiveTable;
import com.epsilon.mahjong.engine.Decisions;
import com.epsilon.mahjong.engine.SeatView;
import com.epsilon.mahjong.rules.RoundStart;
import com.epsilon.mahjong.rules.Variant;
import com.epsilon.mahjong.tile.Face;
import com.epsilon.mahjong.tile.TileSet;
import com.epsilon.mahjong.tile.Tiles;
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
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Persistent MJAI -> Epsilon PRISM 3P (Sanma) inference bridge (stdin/stdout JSON-lines).
 */
public final class Epsilon3pBridge {
    private static final String[] TILE34 = {
        "1m","2m","3m","4m","5m","6m","7m","8m","9m",
        "1p","2p","3p","4p","5p","6p","7p","8p","9p",
        "1s","2s","3s","4s","5s","6s","7s","8s","9s",
        "E","S","W","N","P","F","C"
    };
    private static final Gson GSON = new Gson();

    private static Face parseTile(String s) {
        if ("?".equals(s)) return null;
        return Face.parse(s);
    }

    private static String formatKind(int kind, boolean red) {
        if (kind < 0 || kind >= TILE34.length) return "?";
        if (red) {
            if (kind == Tiles.M5) return "5mr";
            if (kind == Tiles.P5) return "5pr";
            if (kind == Tiles.S5) return "5sr";
        }
        return TILE34[kind];
    }

    private static int allocFree(TileSet set, Face f, SeatView view, Set<Integer> extraUsed) {
        for (int c = 0; c < Tiles.COPIES; c++) {
            int pid = Tiles.physicalId(f.kind(), c);
            if (!set.contains(pid)) continue;
            if (set.red(pid) != f.red()) continue;
            if (view != null && view.holds(pid)) continue;
            if (extraUsed != null && extraUsed.contains(pid)) continue;
            return pid;
        }
        return representative(set, f);
    }

    private static int findHeld(TileSet set, Face f, LiveTable live) {
        SeatView v = live.view();
        for (int c = 0; c < Tiles.COPIES; c++) {
            int pid = Tiles.physicalId(f.kind(), c);
            if (set.contains(pid) && set.red(pid) == f.red() && v != null && v.holds(pid)) {
                return pid;
            }
        }
        return representative(set, f);
    }

    private static int representative(TileSet set, Face f) {
        for (int c = 0; c < Tiles.COPIES; c++) {
            int pid = Tiles.physicalId(f.kind(), c);
            if (set.contains(pid) && set.red(pid) == f.red()) {
                return pid;
            }
        }
        return Tiles.physicalId(f.kind(), 0);
    }

    private static Meld.RelativeSource relSrc(int actor, int target, int seats) {
        int diff = (target - actor + seats) % seats;
        if (diff == 1) return Meld.RelativeSource.SHIMOCHA;
        if (seats == 3) {
            return diff == 2 ? Meld.RelativeSource.KAMICHA : Meld.RelativeSource.SHIMOCHA;
        }
        if (diff == 2) return Meld.RelativeSource.TOIMEN;
        return Meld.RelativeSource.KAMICHA;
    }

    private static String toMortalAction(Action act, boolean atKanSelect, boolean reachStage) {
        Action.Type t = act.type();
        if (atKanSelect && (t == Action.Type.DAIMINKAN || t == Action.Type.ANKAN || t == Action.Type.KAKAN)) {
            return "discard:" + formatKind(act.tile(), false);
        }
        switch (t) {
            case DAHAI:
                return "discard:" + formatKind(act.tile(), act.selection().red());
            case RIICHI_DAHAI:
                if (reachStage) {
                    return "discard:" + formatKind(act.tile(), act.selection().red());
                }
                return "riichi";
            case CHI: {
                int rel = act.tile() - act.base();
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
            case NUKI:
                return "nukidora";
            case PASS:
            default:
                return "pass";
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 1) {
            System.err.println("Usage: Epsilon3pBridge <snapshot_dir> [model_id]");
            System.exit(2);
        }
        Path snapDir = Path.of(args[0]);
        String modelId = args.length > 1 ? args[1] : "epsilon-prism-3p-u3-v413";
        Variant variant = Variant.TENHOU_3P;
        TileSet tileSet = variant.tiles();
        int seats = variant.seats();

        long tLoad0 = System.nanoTime();
        Policy policy = ModelFamily.of(Series.PRISM).open(snapDir, variant, PolicyOptions.defaults());
        ObservationWriter writer = new ObservationWriter(variant);
        ObservationBatch batch = new ObservationBatch(variant, 1024);
        Observation observation = new Observation(variant);
        long loadMs = Math.round((System.nanoTime() - tLoad0) / 1_000_000.0);

        Map<String, Object> ready = new LinkedHashMap<>();
        ready.put("ready", true);
        ready.put("engine", modelId + " (Java/PRISM 3P)");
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
                if (seat >= seats) seat = seat % seats;
                boolean atKanSelect = req.has("at_kan_select") && req.get("at_kan_select").getAsBoolean();
                JsonArray rawEvents = req.getAsJsonArray("events");

                List<JsonObject> objs = new ArrayList<>(rawEvents.size());
                int lastStart = -1;
                for (int i = 0; i < rawEvents.size(); i++) {
                    JsonElement el = rawEvents.get(i);
                    String s = el.isJsonPrimitive() ? el.getAsString() : GSON.toJson(el);
                    JsonObject obj = JsonParser.parseString(s).getAsJsonObject();
                    if ("start_kyoku".equals(obj.has("type") ? obj.get("type").getAsString() : "")) {
                        lastStart = objs.size();
                    }
                    objs.add(obj);
                }
                if (lastStart < 0) {
                    throw new IllegalStateException("No start_kyoku in events");
                }

                LiveTable live = null;
                String lastType = "";
                int lastActor = -1;
                com.epsilon.mahjong.client.Decider dummyDecider = (v, d, sl) -> 0;

                for (int i = lastStart; i < objs.size(); i++) {
                    JsonObject ev = objs.get(i);
                    String tp = ev.has("type") ? ev.get("type").getAsString() : "";
                    lastType = tp;
                    lastActor = ev.has("actor") ? ev.get("actor").getAsInt() : -1;
                    switch (tp) {
                        case "start_kyoku": {
                            String bakaze = ev.get("bakaze").getAsString();
                            int kyoku = ev.get("kyoku").getAsInt();
                            int honba = ev.get("honba").getAsInt();
                            int kyotaku = ev.get("kyotaku").getAsInt();
                            JsonArray scArr = ev.getAsJsonArray("scores");
                            int[] scores3 = new int[seats];
                            for (int si = 0; si < seats; si++) {
                                scores3[si] = si < scArr.size() ? scArr.get(si).getAsInt() : variant.startPoints();
                            }
                            int windOffset = Face.parse(bakaze).kind() - Tiles.TON;
                            int roundIdx = windOffset * seats + (kyoku - 1);
                            RoundStart rs = new RoundStart(variant, roundIdx, honba, kyotaku, scores3);

                            JsonArray tehais = ev.getAsJsonArray("tehais");
                            JsonArray myArr = tehais.get(seat).getAsJsonArray();
                            Set<Integer> used = new HashSet<>();
                            int[] initIds = new int[myArr.size()];
                            for (int hi = 0; hi < myArr.size(); hi++) {
                                Face f = Face.parse(myArr.get(hi).getAsString());
                                int pid = allocFree(tileSet, f, null, used);
                                used.add(pid);
                                initIds[hi] = pid;
                            }
                            Face doraFace = Face.parse(ev.get("dora_marker").getAsString());
                            int doraId = allocFree(tileSet, doraFace, null, used);

                            live = new LiveTable(variant, seat, dummyDecider);
                            live.startRound(rs, initIds, doraId);
                            break;
                        }
                        case "tsumo": {
                            int actor = ev.get("actor").getAsInt();
                            String pai = ev.get("pai").getAsString();
                            int tid = (actor == seat && !"?".equals(pai))
                                ? allocFree(tileSet, Face.parse(pai), live.view(), null)
                                : -1;
                            live.draw(actor, tid);
                            break;
                        }
                        case "dahai": {
                            int actor = ev.get("actor").getAsInt();
                            Face f = Face.parse(ev.get("pai").getAsString());
                            boolean tsumogiri = ev.has("tsumogiri") && ev.get("tsumogiri").getAsBoolean();
                            int tid = actor == seat ? findHeld(tileSet, f, live) : representative(tileSet, f);
                            live.discard(actor, tid, tsumogiri);
                            break;
                        }
                        case "pon":
                        case "daiminkan": {
                            int actor = ev.get("actor").getAsInt();
                            int target = ev.get("target").getAsInt();
                            Face pai = Face.parse(ev.get("pai").getAsString());
                            JsonArray consArr = ev.getAsJsonArray("consumed");
                            List<Face> cons = new ArrayList<>();
                            for (JsonElement ce : consArr) cons.add(Face.parse(ce.getAsString()));
                            Meld.Type mType = Meld.Type.valueOf(tp.toUpperCase(Locale.ROOT));
                            Meld m = Meld.call(mType, relSrc(actor, target, seats), pai, cons);
                            live.call(actor, m.id());
                            break;
                        }
                        case "ankan": {
                            int actor = ev.get("actor").getAsInt();
                            Face f = Face.parse(ev.getAsJsonArray("consumed").get(0).getAsString());
                            live.closedKan(actor, f.kind());
                            break;
                        }
                        case "kakan": {
                            int actor = ev.get("actor").getAsInt();
                            Face f = Face.parse(ev.get("pai").getAsString());
                            live.addedKan(actor, f.kind());
                            break;
                        }
                        case "kita":
                        case "nuki":
                        case "nukidora": {
                            int actor = ev.get("actor").getAsInt();
                            String pai = ev.has("pai") ? ev.get("pai").getAsString() : "N";
                            int tid = (actor == seat && !"?".equals(pai))
                                ? findHeld(tileSet, Face.parse(pai), live)
                                : -1;
                            live.nuki(actor, tid);
                            break;
                        }
                        case "dora": {
                            Face f = Face.parse(ev.get("dora_marker").getAsString());
                            live.dora(allocFree(tileSet, f, live.view(), null));
                            break;
                        }
                        case "reach": {
                            live.declareRiichi(ev.get("actor").getAsInt());
                            break;
                        }
                        case "reach_accepted": {
                            live.acceptRiichi(ev.get("actor").getAsInt());
                            break;
                        }
                        default:
                            break;
                    }
                }

                boolean reachStage = "reach".equals(lastType) && lastActor == seat;
                Decisions decs = live.decisions();
                int slot = decs.slotOf(seat);
                Map<String, Object> actionsOut = new LinkedHashMap<>();
                String bestAction = "pass";
                int legalCount = 0;

                if (slot >= 0 && decs.legalCount(slot) > 0) {
                    legalCount = decs.legalCount(slot);
                    batch.clear();
                    int obsIdx = writer.capture(live.view(), decs, slot, batch);
                    Evaluation eval = policy.evaluate(observation.bind(batch, obsIdx));
                    float[] probs = eval.probabilities();
                    float[] values = eval.values();

                    float vMin = Float.POSITIVE_INFINITY;
                    float vMax = Float.NEGATIVE_INFINITY;
                    for (int i = 0; i < legalCount; i++) {
                        float qv = (values != null && i < values.length) ? values[i] : probs[i];
                        if (qv < vMin) vMin = qv;
                        if (qv > vMax) vMax = qv;
                    }
                    double span = Math.max(1e-5, vMax - vMin);

                    Map<String, double[]> agg = new LinkedHashMap<>();
                    for (int i = 0; i < legalCount; i++) {
                        Action a = Action.of(decs.legal(slot, i));
                        String k = toMortalAction(a, atKanSelect, reachStage);
                        double p = probs[i];
                        double qRaw = (values != null && i < values.length) ? values[i] : p;
                        double[] cur = agg.get(k);
                        if (cur == null) {
                            agg.put(k, new double[]{qRaw, p});
                        } else {
                            if (qRaw > cur[0]) cur[0] = qRaw;
                            cur[1] += p;
                        }
                    }

                    double bestProb = Double.NEGATIVE_INFINITY;
                    for (Map.Entry<String, double[]> ent : agg.entrySet()) {
                        double qRaw = ent.getValue()[0];
                        double prob = ent.getValue()[1];
                        double qNorm = legalCount == 1 ? 0.99 : Math.min(0.99, Math.max(0.15, 0.18 + 0.80 * ((qRaw - vMin) / span)));
                        Map<String, Object> row = new LinkedHashMap<>();
                        row.put("q_raw", Math.round(qRaw * 100000.0) / 100000.0);
                        row.put("q_norm", Math.round(qNorm * 10000.0) / 10000.0);
                        row.put("prob", Math.round(prob * 100000.0) / 100000.0);
                        actionsOut.put(ent.getKey(), row);
                        if (prob > bestProb) {
                            bestProb = prob;
                            bestAction = ent.getKey();
                        }
                    }
                }

                Map<String, Object> selfView = new LinkedHashMap<>();
                selfView.put("players", 3);

                Map<String, Object> resp = new LinkedHashMap<>();
                resp.put("engine", modelId + " (Java/PRISM 3P)");
                resp.put("model_id", modelId);
                resp.put("seat", seat);
                resp.put("event_count", rawEvents.size());
                resp.put("legal_count", legalCount);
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
        policy.close();
    }
}
"""
