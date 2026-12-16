#pragma once

#include "analytics.grpc.pb.h"
#include <chrono>
#include <cmath>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

using analytics::Snapshot;
using analytics::ProcessedSnapshot;

// Core feature definitions. They must match backend/app/services/analytics/core.py
// (OFI_SCALE, OBI_LEVELS, VOLATILITY_WINDOW, GAP_VOLUME_THRESHOLD, AnalyticsEngine._compute_core);
// backend/tests/test_engine_parity.py checks that both engines agree.
constexpr double OFI_SCALE = 500.0;
constexpr int OBI_LEVELS = 5;
constexpr size_t VOLATILITY_WINDOW = 20;
constexpr double GAP_VOLUME_THRESHOLD = 50.0;

// Analytics state for ONE stream of snapshots (one backend session).
class AnalyticsEngine {
public:
    AnalyticsEngine();
    ProcessedSnapshot processSnapshot(const Snapshot& snapshot);

private:
    void detectAnomalies(const Snapshot& snapshot, ProcessedSnapshot& result,
                         double spread, double obi, double prev_avg_spread);

    // Heuristic regime used only when the C++ engine is called directly: the backend
    // replaces regime/regime_label with its per-session KMeans regime.
    int classifyRegime(double spread_z, double obi, double volatility, double ofi);

    std::mutex engine_mutex;

    // OFI state (previous L1); has_prev is false until the first valid snapshot
    bool has_prev = false;
    double prev_best_bid = 0.0;
    double prev_best_ask = 0.0;
    double prev_bid_q = 0.0;
    double prev_ask_q = 0.0;

    // Dynamic baselines (EWMA)
    double avg_spread = 0.05;
    double avg_spread_sq = 0.0025;
    double avg_l1_vol = 10.0;
    const double alpha = 0.05;

    // Mid-price window for short realised volatility
    std::deque<double> price_history;

    const double tick_size = 0.01;

    // Spoofing tracking
    int spoofing_events_count = 0;
    long spoof_ticks = 0;  // per engine (was a function-level static shared by every caller)
    std::deque<double> volume_volatility_history;
    const size_t vol_history_size = 20;
};

// One AnalyticsEngine per session_id, with idle eviction and a hard cap.
class SessionRegistry {
public:
    std::shared_ptr<AnalyticsEngine> get(const std::string& session_id);
    bool release(const std::string& session_id);
    size_t size();

private:
    struct Entry {
        std::shared_ptr<AnalyticsEngine> engine;
        std::chrono::steady_clock::time_point last_used;
    };
    void evictLocked(std::chrono::steady_clock::time_point now);

    std::mutex mutex;
    std::unordered_map<std::string, Entry> sessions;
    unsigned long calls = 0;

    const std::chrono::minutes idle_ttl{15};
    const size_t max_sessions = 1024;
};
