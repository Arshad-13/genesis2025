#include "analytics_engine.h"
#include <algorithm>
#include <cstdio>
#include <numeric>

AnalyticsEngine::AnalyticsEngine() {}

static double meanOf(const std::deque<double>& d) {
    return std::accumulate(d.begin(), d.end(), 0.0) / static_cast<double>(d.size());
}

// Population standard deviation (same as numpy.std).
static double stdOf(const std::vector<double>& v) {
    if (v.empty()) return 0.0;
    double mean = std::accumulate(v.begin(), v.end(), 0.0) / v.size();
    double var = 0.0;
    for (double x : v) var += (x - mean) * (x - mean);
    return std::sqrt(var / v.size());
}

ProcessedSnapshot AnalyticsEngine::processSnapshot(const Snapshot& snapshot) {
    std::lock_guard<std::mutex> lock(engine_mutex);
    ProcessedSnapshot result;

    const double mid_price = snapshot.mid_price();
    result.set_timestamp(snapshot.timestamp());
    result.set_mid_price(mid_price);

    // Defaults for an empty or invalid book (FIX_PLAN P2-6: OBI used to default to 20.0)
    result.set_spread(0.0);
    result.set_ofi(0.0);
    result.set_obi(0.0);
    result.set_microprice(mid_price);
    result.set_divergence(0.0);
    result.set_directional_prob(50.0);
    result.set_regime(0);
    result.set_regime_label("Calm");
    result.set_vpin(0.0);  // needs trade data; computed by the backend

    if (snapshot.bids_size() == 0 || snapshot.asks_size() == 0) {
        return result;
    }

    const double best_bid_px = snapshot.bids(0).price();
    const double best_ask_px = snapshot.asks(0).price();
    const double best_bid_q = snapshot.bids(0).volume();
    const double best_ask_q = snapshot.asks(0).volume();

    // Invalid L1: return the defaults without touching state. The backend validates
    // (and rejects crossed books) before calling, so this is a safety net.
    if (!(best_bid_px > 0) || !(best_ask_px > 0) || !(best_bid_q >= 0) || !(best_ask_q >= 0) ||
        best_ask_px <= best_bid_px) {
        return result;
    }

    // Previous L1 (used by OFI and by the spoofing rule) before it is overwritten
    const bool had_prev = has_prev;
    const double p_bid_px = prev_best_bid, p_bid_q = prev_bid_q;
    const double p_ask_px = prev_best_ask, p_ask_q = prev_ask_q;

    // --- OFI (Cont et al.), L1, against this session's previous snapshot ---
    double ofi = 0.0;
    if (had_prev) {
        if (best_bid_px > prev_best_bid)      ofi += best_bid_q;
        else if (best_bid_px < prev_best_bid) ofi -= prev_bid_q;
        else                                  ofi += best_bid_q - prev_bid_q;

        if (best_ask_px > prev_best_ask)      ofi += prev_ask_q;
        else if (best_ask_px < prev_best_ask) ofi -= best_ask_q;
        else                                  ofi -= best_ask_q - prev_ask_q;
    }
    has_prev = true;
    prev_best_bid = best_bid_px;
    prev_best_ask = best_ask_px;
    prev_bid_q = best_bid_q;
    prev_ask_q = best_ask_q;
    const double ofi_normalized = std::max(-1.0, std::min(1.0, ofi / OFI_SCALE));

    const double spread = best_ask_px - best_bid_px;

    // --- Level-weighted OBI over the top OBI_LEVELS levels, weights exp(-0.5 * i) ---
    double w_bid = 0.0, w_ask = 0.0, total_w = 0.0;
    const int obi_n = std::min(OBI_LEVELS, std::min(snapshot.bids_size(), snapshot.asks_size()));
    for (int i = 0; i < obi_n; i++) {
        const double weight = std::exp(-0.5 * i);
        w_bid += snapshot.bids(i).volume() * weight;
        w_ask += snapshot.asks(i).volume() * weight;
        total_w += (snapshot.bids(i).volume() + snapshot.asks(i).volume()) * weight;
    }
    const double obi = total_w > 1e-9 ? (w_bid - w_ask) / total_w : 0.0;

    // --- Microprice, divergence, directional probability (percent) ---
    const double total_q_1 = best_bid_q + best_ask_q;
    const double microprice = total_q_1 > 1e-9
        ? (best_bid_q * best_ask_px + best_ask_q * best_bid_px) / total_q_1
        : (best_ask_px + best_bid_px) / 2.0;
    const double divergence = microprice - mid_price;
    const double exponent = std::max(-500.0, std::min(500.0, -2.0 * divergence / tick_size));
    const double directional_prob = 100.0 / (1.0 + std::exp(exponent));

    // --- Short-window realised volatility (std of log returns of the last 20 mids, x1000) ---
    price_history.push_back(mid_price);
    if (price_history.size() > VOLATILITY_WINDOW) price_history.pop_front();
    double volatility = 0.0;
    if (price_history.size() >= VOLATILITY_WINDOW) {
        std::vector<double> log_returns;
        for (size_t i = 1; i < price_history.size(); i++) {
            log_returns.push_back(std::log(price_history[i] / price_history[i - 1]));
        }
        volatility = stdOf(log_returns) * 1000.0;
    }

    // --- Spread EWMA and z-score ---
    const double prev_avg_spread = avg_spread;
    avg_spread = (1 - alpha) * avg_spread + alpha * spread;
    avg_spread_sq = (1 - alpha) * avg_spread_sq + alpha * (spread * spread);
    const double spread_std = std::sqrt(std::max(0.0, avg_spread_sq - avg_spread * avg_spread));
    const double spread_z = (spread - avg_spread) / std::max(spread_std, 1e-6);

    // --- Liquidity gap counts (each side scanned over its own top 10 levels) ---
    int gap_count = 0;
    double gap_severity_score = 0.0;
    for (int i = 0; i < std::min(10, snapshot.bids_size()); i++) {
        if (snapshot.bids(i).volume() < GAP_VOLUME_THRESHOLD) { gap_count++; gap_severity_score += (10 - i) * 2; }
    }
    for (int i = 0; i < std::min(10, snapshot.asks_size()); i++) {
        if (snapshot.asks(i).volume() < GAP_VOLUME_THRESHOLD) { gap_count++; gap_severity_score += (10 - i) * 2; }
    }

    // --- L1 volume baseline and volume volatility ---
    const double current_l1_vol = (best_bid_q + best_ask_q) / 2.0;
    avg_l1_vol = (1 - alpha) * avg_l1_vol + alpha * current_l1_vol;
    volume_volatility_history.push_back(current_l1_vol);
    if (volume_volatility_history.size() > vol_history_size) volume_volatility_history.pop_front();
    double volume_volatility = 0.0;
    if (volume_volatility_history.size() > 5) {
        std::vector<double> vols(volume_volatility_history.begin(), volume_volatility_history.end());
        volume_volatility = stdOf(vols) / (meanOf(volume_volatility_history) + 1e-6);
    }

    // --- Spoofing-like behaviour: large L1 order (> 3x avg) vanishes (< 0.3x avg) at the same price ---
    bool spoofing_detected = false;
    std::string spoofing_side;
    double spoofing_ratio = 0.0, spoofing_price = 0.0;
    if (had_prev) {
        if (p_bid_q > 3 * avg_l1_vol && best_bid_q < 0.3 * avg_l1_vol &&
            std::abs(best_bid_px - p_bid_px) < 0.001) {
            spoofing_detected = true;
            spoofing_side = "BID";
            spoofing_ratio = p_bid_q / std::max(best_bid_q, 1.0);
            spoofing_price = best_bid_px;
            spoofing_events_count++;
        }
        if (p_ask_q > 3 * avg_l1_vol && best_ask_q < 0.3 * avg_l1_vol &&
            std::abs(best_ask_px - p_ask_px) < 0.001) {
            spoofing_detected = true;
            spoofing_side = "ASK";
            spoofing_ratio = p_ask_q / std::max(best_ask_q, 1.0);
            spoofing_price = best_ask_px;
            spoofing_events_count++;
        }
    }
    // --- Spoofing risk, 0-1 (FIX_PLAN P2-1) ---
    const double base_risk = std::min(volume_volatility * 0.5, 0.3);
    const double event_risk = std::min(spoofing_events_count * 0.05, 0.4);
    double size_risk = 0.0;
    if (current_l1_vol > 4 * avg_l1_vol)      size_risk = 0.3;
    else if (current_l1_vol > 2 * avg_l1_vol) size_risk = 0.15;
    const double spoofing_risk = std::min(base_risk + event_risk + size_risk, 1.0);

    spoof_ticks++;
    if (spoof_ticks % 10 == 0) spoofing_events_count = std::max(0, spoofing_events_count - 1);

    // --- Output ---
    result.set_spread(spread);
    result.set_ofi(ofi_normalized);
    result.set_obi(obi);
    result.set_microprice(microprice);
    result.set_divergence(divergence);
    result.set_directional_prob(directional_prob);
    result.set_best_bid(best_bid_px);
    result.set_best_ask(best_ask_px);
    result.set_q_bid(best_bid_q);
    result.set_q_ask(best_ask_q);
    result.set_gap_count(gap_count);
    result.set_gap_severity_score(gap_severity_score);
    result.set_spoofing_risk(spoofing_risk);
    result.set_volume_volatility(volume_volatility);
    result.set_volatility(volatility);
    result.set_spread_z(spread_z);
    result.set_spread_std(spread_std);
    result.set_prev_avg_spread(prev_avg_spread);
    result.set_avg_l1_vol(avg_l1_vol);
    result.set_spoofing_detected(spoofing_detected);
    result.set_spoofing_side(spoofing_side);
    result.set_spoofing_volume_ratio(spoofing_ratio);
    result.set_spoofing_price_level(spoofing_price);

    const int regime = classifyRegime(spread_z, obi, volatility, ofi_normalized);
    static const char* regime_labels[] = {"Calm", "Stressed", "Execution Hot", "Manipulation Suspected"};
    result.set_regime(regime);
    result.set_regime_label(regime_labels[regime]);

    detectAnomalies(snapshot, result, spread, obi, prev_avg_spread);
    return result;
}

int AnalyticsEngine::classifyRegime(double spread_z, double obi, double volatility, double ofi) {
    // 0 = Calm, 1 = Stressed, 2 = Execution Hot, 3 = Manipulation Suspected
    const double stress_score = std::abs(spread_z) + std::abs(obi) * 2.0 + volatility / 10.0 + std::abs(ofi) * 3.0;
    if (std::abs(ofi) > 0.7 && volatility > 5.0 && spread_z > 2.0) return 3;
    if (volatility > 4.0 || std::abs(ofi) > 0.6) return 2;
    if (stress_score > 3.0) return 1;
    return 0;
}

// The anomalies the core can decide on its own, with the same type/severity rules as the
// Python engine. The backend builds the anomaly list (with detail fields) in Python for both
// engines, so this list is for direct callers of the C++ service and for the parity test.
void AnalyticsEngine::detectAnomalies(const Snapshot& snapshot, ProcessedSnapshot& result,
                                      double spread, double obi, double prev_avg_spread) {
    const int gap_count = result.gap_count();
    if (gap_count > 0) {
        bool near_top = false;
        for (int i = 0; i < std::min(2, snapshot.bids_size()); i++)
            if (snapshot.bids(i).volume() < GAP_VOLUME_THRESHOLD) near_top = true;
        for (int i = 0; i < std::min(2, snapshot.asks_size()); i++)
            if (snapshot.asks(i).volume() < GAP_VOLUME_THRESHOLD) near_top = true;
        auto* a = result.add_anomalies();
        a->set_type("LIQUIDITY_GAP");
        a->set_severity(gap_count > 6 || near_top ? "critical" : gap_count > 3 ? "high" : "medium");
        a->set_message("Liquidity Gaps at " + std::to_string(gap_count) + " levels");
    }

    if (spread > 0 && prev_avg_spread > 0 && spread > 3 * prev_avg_spread) {
        char buf[96];
        std::snprintf(buf, sizeof(buf), "Wide spread detected: %.4f (avg %.4f)", spread, prev_avg_spread);
        auto* a = result.add_anomalies();
        a->set_type("SPREAD_SHOCK");
        a->set_severity("medium");
        a->set_message(buf);
    }

    if (result.spoofing_detected()) {
        char buf[128];
        std::snprintf(buf, sizeof(buf), "Potential Spoofing: Large %s order cancelled (Volume dropped %.1fx)",
                      result.spoofing_side().c_str(), result.spoofing_volume_ratio());
        auto* a = result.add_anomalies();
        a->set_type("SPOOFING");
        a->set_severity("critical");
        a->set_message(buf);
    }

    if (std::abs(obi) > 0.5) {
        char buf[64];
        std::snprintf(buf, sizeof(buf), "Heavy %s Pressure (OBI: %.2f)", obi > 0 ? "BUY" : "SELL", obi);
        auto* a = result.add_anomalies();
        a->set_type("HEAVY_IMBALANCE");
        a->set_severity("high");
        a->set_message(buf);
    }
}

// ---------------------------------------------------------------------------
// SessionRegistry
// ---------------------------------------------------------------------------

std::shared_ptr<AnalyticsEngine> SessionRegistry::get(const std::string& session_id) {
    const std::string key = session_id.empty() ? "default" : session_id;
    const auto now = std::chrono::steady_clock::now();
    std::lock_guard<std::mutex> lock(mutex);

    if (++calls % 256 == 0 || sessions.size() >= max_sessions) {
        evictLocked(now);
    }
    auto it = sessions.find(key);
    if (it == sessions.end()) {
        it = sessions.emplace(key, Entry{std::make_shared<AnalyticsEngine>(), now}).first;
    }
    it->second.last_used = now;
    return it->second.engine;
}

bool SessionRegistry::release(const std::string& session_id) {
    const std::string key = session_id.empty() ? "default" : session_id;
    std::lock_guard<std::mutex> lock(mutex);
    return sessions.erase(key) > 0;
}

size_t SessionRegistry::size() {
    std::lock_guard<std::mutex> lock(mutex);
    return sessions.size();
}

void SessionRegistry::evictLocked(std::chrono::steady_clock::time_point now) {
    // Drop states idle for longer than idle_ttl (backend restarts never release theirs)...
    for (auto it = sessions.begin(); it != sessions.end();) {
        if (now - it->second.last_used > idle_ttl) it = sessions.erase(it);
        else ++it;
    }
    // ...and if still at the cap, the least recently used one.
    while (sessions.size() >= max_sessions) {
        auto oldest = std::min_element(sessions.begin(), sessions.end(),
            [](const auto& a, const auto& b) { return a.second.last_used < b.second.last_used; });
        sessions.erase(oldest);
    }
}
