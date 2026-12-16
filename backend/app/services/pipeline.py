"""Background pipeline tasks.

Per session (started by the WebSocket endpoint, see app/api/websocket.py):

    session_replay_loop (DB)  --.
    session_csv_replay_loop   ---+--> session.raw_snapshot_queue
    live_data_dispatcher (LIVE) -'          |
                                            v
                         session_analytics_worker_async
                         (analytics engine -> DeepLOB -> strategies -> custom alerts)
                                            |
                                            v
                         session.processed_snapshot_queue -> session_broadcast_loop -> WebSocket

Process-wide (started in the app lifespan, see app/main.py):

    live_grpc_loop:       market_ingestor gRPC stream -> state.raw_snapshot_queue (only while some session is LIVE)
    live_data_dispatcher: state.raw_snapshot_queue -> the raw queue of every active session in LIVE mode

The data mode is per session (UserSession.mode). Feeder tasks are started, stopped and swapped on a
mode change by app/services/session_lifecycle.py.
"""
import asyncio
import logging
import os
import queue
from datetime import datetime

import grpc
import pandas as pd

from app.config import (
    BACKPRESSURE_THRESHOLD,
    MARKET_INGESTOR_HOST,
    MARKET_INGESTOR_PORT,
    RAW_QUEUE_SIZE,
    REPLAY_BATCH_SIZE,
)
from app.core.db_pool import get_connection, return_connection
from app.grpc_stubs import live_pb2, live_pb2_grpc
from app.services.analytics.core import AnalyticsEngine, db_row_to_snapshot
from app.services.analytics.processor import SnapshotProcessor
from app.services.sessions import UserSession
from app.state import (
    alert_audit_log,
    alert_system,
    analytics_executor,
    inference_engine,
    inference_lock,
    manager,
    metrics,
    raw_snapshot_queue,
    runtime,
    session_manager,
    strategy_manager,
)

logger = logging.getLogger(__name__)


def get_session_processor(session: UserSession) -> SnapshotProcessor:
    """Return the session's own analytics processor, creating it on first use (FIX_PLAN P2-3).

    Every session gets its own AnalyticsEngine (and its own C++ state key), so OFI deltas,
    EWMA baselines, VPIN buckets, detector history and the KMeans regime model never mix
    sessions. In LIVE mode each session's engine sees every live snapshot exactly once.
    """
    if session.analytics is None:
        engine = AnalyticsEngine(audit_log=alert_audit_log, session_id=session.session_id)
        session.analytics = SnapshotProcessor(
            engine, runtime=runtime, session_id=session.session_id, max_failures=5
        )
    return session.analytics


def _analyze_snapshot(processor: SnapshotProcessor, session_id: str, snapshot: dict):
    """Blocking part of the per-snapshot pipeline. Runs in ``analytics_executor``."""
    processed, processing_time, used_engine = processor.process(snapshot)
    with inference_lock:
        prediction = inference_engine.predict(session_id, snapshot)
    return processed, processing_time, used_engine, prediction


def release_session_analytics(session: UserSession):
    """Free a session's analytics state (Python engine and its C++ state). Blocking (gRPC)."""
    processor = session.detach_analytics()
    if processor is not None:
        processor.release()


def reset_session_analytics(session: UserSession) -> None:
    """Start the session's analytics from fresh state; safe to call from the event loop.

    Use on a mode switch or teardown. The next snapshot creates a new engine; any snapshot
    already in flight is dropped by the worker (generation check). The old C++ state is
    released in the background; if an in-flight call re-creates it, the C++ server evicts it
    after 15 idle minutes.
    """
    processor = session.detach_analytics()
    if processor is not None:
        try:
            analytics_executor.submit(processor.release)
        except RuntimeError:  # executor shut down
            pass


async def session_analytics_worker_async(session: UserSession):
    """
    Async analytics worker for a specific session.

    The blocking work (C++ gRPC call, Python analytics, DeepLOB) runs in ``analytics_executor``;
    the worker awaits each snapshot before taking the next, so a session's snapshots are
    still processed one at a time and in order (FIX_PLAN P4-2). Strategies and custom alerts
    stay on the event loop, as before, because the API mutates them there.
    """
    logger.info(f"Async analytics worker started for session {session.session_id}")
    loop = asyncio.get_running_loop()

    try:
        while session.is_active():
            try:
                # Non-blocking queue check
                try:
                    snapshot = session.raw_snapshot_queue.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.01)  # Yield control, 10ms sleep
                    continue

                if snapshot is None:
                    continue

                # Looked up per snapshot so reset_session_analytics takes effect immediately
                processor = get_session_processor(session)
                generation = session.analytics_generation
                processed, processing_time, used_engine, prediction = await loop.run_in_executor(
                    analytics_executor, _analyze_snapshot, processor, session.session_id, snapshot
                )
                if generation != session.analytics_generation or not session.is_active():
                    continue  # analytics were reset (e.g. mode switch) while this snapshot was in flight
                processed["engine"] = used_engine

                # === MODEL PREDICTION ===
                if prediction:
                    processed['prediction'] = prediction

                    # === STRATEGY ENGINE ===
                    # Strategies read the processed features (ofi, vpin, spoofing_risk, ...).
                    # They used to get the raw snapshot, which has none of them on the C++ path.
                    strategy = strategy_manager.get_or_create(session.session_id)
                    strategy_update = strategy.process_signal(prediction, processed)
                    if strategy_update:
                        processed['strategy'] = strategy_update

                # === CUSTOM ALERTS ===
                triggered_alerts = alert_system.evaluate(session.session_id, processed)
                if triggered_alerts:
                    processed['custom_alerts'] = triggered_alerts

                session.processed_snapshot_queue.put((processed, processing_time))
                metrics.record_engine_latency(used_engine.replace("_fallback", ""), processing_time)

            except queue.Empty:
                await asyncio.sleep(0.01)
            except Exception as e:
                metrics.record_error("session_analytics_worker_error")
                logger.error(f"Session {session.session_id} async analytics error: {e}")
                await asyncio.sleep(0.1)  # Back off on error
    finally:
        try:
            await loop.run_in_executor(analytics_executor, release_session_analytics, session)
        except Exception as e:  # executor shut down during app shutdown
            logger.debug(f"Session {session.session_id}: analytics release skipped: {e}")
            session.analytics = None

    logger.info(f"Async analytics worker stopped for session {session.session_id}")


async def _fetch_replay_batch(last_ts, limit):
    """Fetch one batch of l2_orderbook rows, holding a pooled connection only for the query (P3-1)."""
    conn = await get_connection()
    try:
        return await conn.fetch(_REPLAY_QUERY_BATCH, last_ts, limit)
    finally:
        await return_connection(conn)


_REPLAY_QUERY_BATCH = """
    SELECT *
    FROM l2_orderbook
    WHERE ts > $1
    ORDER BY ts
    LIMIT $2
"""


async def session_replay_loop(session: UserSession):
    """DB replay feeder for one session (REPLAY mode, replay_source == "DB").

    Started and cancelled by app.services.session_lifecycle. It borrows a pooled connection
    only while fetching each batch of REPLAY_BATCH_SIZE rows, so idle or paused sessions hold none.
    """
    logger.info(f"Starting replay loop for session {session.session_id}")

    consecutive_errors = 0
    max_consecutive_errors = 5
    
    while session.is_active():
        try:
            if session.state != "PLAYING":
                await asyncio.sleep(0.1)
                continue
            
            # Refill buffer if empty
            if not session.replay_buffer:
                last_ts = session.cursor_ts or datetime(2020, 1, 1)
                
                try:
                    rows = await _fetch_replay_batch(last_ts, REPLAY_BATCH_SIZE)
                except Exception as db_err:
                    logger.error(f"Session {session.session_id} DB error: {db_err}")
                    consecutive_errors += 1
                    
                    if consecutive_errors >= max_consecutive_errors:
                        logger.error(f"Session {session.session_id}: Too many DB errors")
                        break
                    
                    await asyncio.sleep(1.0)
                    continue
                
                if not rows:
                    logger.info(f"Session {session.session_id}: Replay finished")
                    session.stop()
                    continue
                
                consecutive_errors = 0
                
                for r in rows:
                    session.replay_buffer.append(dict(r))
            
            # Pop next row
            row = session.replay_buffer.popleft()
            session.cursor_ts = row["ts"]
            session.last_activity = datetime.now()
            
            snapshot = db_row_to_snapshot(row)
            
            # Process snapshot
            try:
                # Backpressure handling: check queue size before pushing
                queue_size = session.raw_snapshot_queue.qsize()
                if queue_size > BACKPRESSURE_THRESHOLD:
                    logger.warning(f"Session {session.session_id}: High backpressure ({queue_size}/{RAW_QUEUE_SIZE}), skipping snapshot")
                    metrics.record_drop("queue_backpressure")
                    await asyncio.sleep(0.5)  # Slow down replay
                    continue
                
                session.raw_snapshot_queue.put_nowait(snapshot)
                consecutive_errors = 0  # Reset on success
            except queue.Full:
                logger.warning(f"Session {session.session_id}: Queue full, dropping snapshot")
                metrics.record_drop("queue_full")
                consecutive_errors += 1
            
            # Replay speed
            await asyncio.sleep(0.25 / session.speed)
        
        except Exception as e:
            logger.error(f"Session {session.session_id} loop error: {e}")
            consecutive_errors += 1
            
            if consecutive_errors >= max_consecutive_errors:
                break
            
            await asyncio.sleep(0.5)

    logger.info(f"Replay loop stopped for session {session.session_id}")


async def session_broadcast_loop(session: UserSession):
    """Broadcast processed snapshots to specific session."""
    while session.is_active():
        try:
            while not session.processed_snapshot_queue.empty():
                processed, processing_time = session.processed_snapshot_queue.get_nowait()
                
                session.data_buffer.append(processed)
                session.last_activity = datetime.now()
                
                # Send to this session only
                message = {**processed, "type": "snapshot"}
                await manager.send_to_session(session.session_id, message)

                # Check for Strategy Trade Events and broadcast separately
                if "strategy" in processed and processed["strategy"] and processed["strategy"].get("trade_event"):
                    trade_msg = {
                        "type": "trade_event",
                        "data": processed["strategy"]["trade_event"]
                    }
                    await manager.send_to_session(session.session_id, trade_msg)
                
                # Check for triggered custom alerts and broadcast separately
                if "custom_alerts" in processed and processed["custom_alerts"]:
                    alert_msg = {
                        "type": "custom_alerts",
                        "data": processed["custom_alerts"]
                    }
                    await manager.send_to_session(session.session_id, alert_msg)
                
                metrics.record_snapshot(processing_time, processing_time)
            
            await asyncio.sleep(0.005)
        except Exception as e:
            logger.error(f"Session {session.session_id} broadcast error: {e}")
            await asyncio.sleep(0.05)


async def session_csv_replay_loop(session: UserSession, csv_path: str):
    """Streams data from CSV for a specific session."""
    print(f"DEBUG: Starting CSV replay for session {session.session_id} from {csv_path}")
    logger.info(f"Starting CSV replay for session {session.session_id} from {csv_path}")
    
    try:
        # Check if file exists
        if not os.path.exists(csv_path):
             print(f"DEBUG: ERROR - File not found: {csv_path}")
             logger.error(f"File not found: {csv_path}")
             return

        # Use pandas for easy chunk reading
        chunk_size = 1000
        print("DEBUG: Reading CSV chunks...")
        for chunk in pd.read_csv(csv_path, chunksize=chunk_size):
            print(f"DEBUG: Processing chunk of size {len(chunk)}")
            if not session.is_active():
                print("DEBUG: Session not active, breaking")
                break
                
            # Convert chunk to dict records
            records = chunk.to_dict('records')
            
            for row in records:
                if not session.is_active():
                    break
                    
                # Map CSV columns to snapshot format
                # Assuming l2_clean.csv format: 
                # [exchange_ts, receive_ts, bid1, vol1, ..., mid_price]
                # We need to construct the snapshot carefully.
                # Actually, data_loader.py logic handles this mapping usually.
                # Let's align with what DataHandler does or simple mapping.
                
                # Simple mapping for visualization:
                # 40 columns are features. 
                # 0-20: Bids (Price, Vol) x 10
                # 20-40: Asks (Price, Vol) x 10
                
                # Check columns to decide mapping
                # If unnamed columns, we might need to assume indices.
                # Let's assume standard LOB format.
                
                # Construct snapshot with safer column handling
                snapshot = {
                    "timestamp": datetime.utcnow().isoformat(),
                    "symbol": "BTCUSDT",
                    "bids": [],
                    "asks": [],
                    "mid_price": 0.0
                }
                
                # Try to use column names if available, fallback to positional
                try:
                    # Check if we have named columns (safer approach)
                    if any(col.startswith('bid_price') for col in row.keys()):
                        # Use named columns
                        for i in range(1, 11):
                            bid_price_col = f'bid_price_{i}'
                            bid_vol_col = f'bid_volume_{i}'
                            if bid_price_col in row and bid_vol_col in row:
                                snapshot['bids'].append([float(row[bid_price_col]), float(row[bid_vol_col])])
                        for i in range(1, 11):
                            ask_price_col = f'ask_price_{i}'
                            ask_vol_col = f'ask_volume_{i}'
                            if ask_price_col in row and ask_vol_col in row:
                                snapshot['asks'].append([float(row[ask_price_col]), float(row[ask_vol_col])])
                    else:
                        # Fallback to positional indexing
                        vals = list(row.values())
                        start_idx = 1 if "Unnamed: 0" in row else 0
                        features = vals[start_idx:start_idx+40] if len(vals) >= start_idx + 40 else vals[start_idx:]
                        
                        if len(features) < 40:
                            logger.warning(f"Insufficient features in CSV row: {len(features)}/40")
                            continue
                        
                        current_bids = []
                        current_asks = []
                        
                        for i in range(0, 20, 2):
                            if i+1 < len(features):
                                current_bids.append([float(features[i]), float(features[i+1])])
                        
                        for i in range(20, 40, 2):
                            if i+1 < len(features):
                                current_asks.append([float(features[i]), float(features[i+1])])
                        
                        snapshot["bids"] = current_bids
                        snapshot["asks"] = current_asks
                
                    # Calc mid price from top levels
                    if snapshot["bids"] and snapshot["asks"]:
                        snapshot["mid_price"] = (snapshot["bids"][0][0] + snapshot["asks"][0][0]) / 2
                    
                except (ValueError, KeyError, IndexError) as e:
                    logger.error(f"CSV parsing error: {e}")
                    continue
                
                try:
                    session.raw_snapshot_queue.put_nowait(snapshot)
                    session.last_activity = datetime.now()
                except queue.Full:
                    await asyncio.sleep(0.01)
                    
                await asyncio.sleep(0.1) # Throttled playback speed
                
    except Exception as e:
        logger.error(f"CSV Replay Error: {e}")


async def live_data_dispatcher():
    """
    Dispatcher to broadcast live data from global queue to all active session queues.
    This bridges the gap between singleton ingestion and per-session workers.
    """
    logger.info("Starting live data dispatcher...")
    while True:
        try:
            # Get snapshot from global queue
            try:
                snapshot = raw_snapshot_queue.get_nowait()
                if "timestamp" in snapshot:
                    # logger.debug(f"DEBUG DISPATCHER: Got snapshot with timestamp: {snapshot['timestamp']}")
                    pass
            except queue.Empty:
                await asyncio.sleep(0.005) # 5ms poll
                continue
                
            # Broadcast to all active sessions
            async with session_manager._lock:
                current_sessions = list(session_manager.sessions.values())

            # Only LIVE sessions get live data (P3-3 / P4-3), and only for their own symbol (P3-7).
            symbol = snapshot.get("symbol")
            for session in current_sessions:
                if session.is_active() and session.mode == "LIVE" and session.symbol == symbol:
                    try:
                        session.raw_snapshot_queue.put_nowait(snapshot)
                    except (queue.Full, AttributeError):
                        pass
            
        except Exception as e:
            logger.error(f"Live data dispatcher error: {e}")
            await asyncio.sleep(1)


async def _resend_live_symbols(stub) -> None:
    """On every (re)connect, tell the ingestor which symbols the LIVE sessions need (P3-7).

    An ingestor that restarted, or was down when the set last changed, would otherwise stream
    the wrong symbols. Older ingestors without SetSymbols keep their own default.
    """
    try:
        await stub.SetSymbols(live_pb2.SetSymbolsRequest(symbols=list(runtime.active_symbols)), timeout=5.0)
    except grpc.aio.AioRpcError as e:
        if e.code() != grpc.StatusCode.UNIMPLEMENTED:
            logger.warning(f"Could not send live symbols to market_ingestor: {e.details()}")


async def live_grpc_loop():
    
    logger.info("Starting live gRPC loop...")
    
    while True:  # Retry loop
        try:
            logger.info("Attempting to connect to market_ingestor...")
            async with grpc.aio.insecure_channel(f"{MARKET_INGESTOR_HOST}:{MARKET_INGESTOR_PORT}") as channel:
                stub = live_pb2_grpc.LiveFeedServiceStub(channel)
                logger.info("Connected to market_ingestor gRPC service")
                await _resend_live_symbols(stub)

                async for msg in stub.StreamSnapshots(
                    live_pb2.SubscribeRequest(source="BINANCE")
                ):
                    if not session_manager.has_live_sessions():
                        continue  # nobody is in LIVE mode: drop the message

                    logger.debug(f"Received live snapshot: symbol={msg.symbol}, mid_price={msg.mid_price}")

                    snapshot = {
                        # analytics timestamp remains internal / synthetic
                        "timestamp": datetime.utcnow().isoformat(),

                        # LIVE-specific timestamps
                        "exchange_ts": msg.exchange_ts,
                        "ingest_ts": msg.ingest_ts,

                        "bids": [[l.price, l.volume] for l in msg.bids],
                        "asks": [[l.price, l.volume] for l in msg.asks],
                        "mid_price": msg.mid_price,
                        "symbol": msg.symbol,
                        "source": msg.source
                    }
                    # logger.debug(f"DEBUG LIVE_GRPC: Generated timestamp: {snapshot['timestamp']}")



                    try:
                        raw_snapshot_queue.put_nowait(snapshot)
                        logger.debug("Successfully queued live snapshot")
                    except queue.Full:
                        metrics.record_drop("live_queue_full")
                        logger.warning("Live snapshot queue is full")
                        
        except Exception as e:
            logger.error(f"Live gRPC loop error: {e}")
            logger.info("Retrying connection to market_ingestor in 5 seconds...")
            await asyncio.sleep(5)  # Wait before retrying
