"""Trade-report listing and CSV download (files written by app.services.reports).

Both routes see only the caller's folder, ``REPORTS_DIR/users/<user_id>/`` (P3-2). Legacy files
directly in REPORTS_DIR are not listed or served.
"""
import logging
import os
import re

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.api.auth import get_current_user_id
from app.services.reports import user_reports_dir

REPORT_FILENAME_RE = re.compile(r"^trades_[A-Za-z0-9_-]{1,160}\.csv$")

router = APIRouter(tags=["Reports"])
logger = logging.getLogger(__name__)



@router.get("/reports")
async def list_reports(user_id: int = Depends(get_current_user_id)):
    """List the caller's generated CSV reports with parsed statistics"""
    import os
    import csv
    from datetime import datetime
    
    reports_dir = str(user_reports_dir(user_id))
    reports = []
    
    try:
        if not os.path.exists(reports_dir):
            return {"reports": []}
            
        for filename in os.listdir(reports_dir):
            if filename.endswith('.csv') and filename.startswith('trades_'):
                filepath = os.path.join(reports_dir, filename)
                
                try:
                    # Parse filename: trades_sessionid_timestamp.csv
                    parts = filename.replace('.csv', '').split('_')
                    if len(parts) >= 3:
                        session_id = '_'.join(parts[1:-1])
                        timestamp = parts[-1]
                        
                        # Get file stats
                        stat = os.stat(filepath)
                        file_size = stat.st_size
                        created_at = datetime.fromtimestamp(stat.st_ctime).isoformat()
                        
                        # Parse CSV directly (simplified)
                        total_trades = 0
                        total_pnl = 0.0
                        winning_trades = 0
                        first_trade = None
                        last_trade = None
                        
                        try:
                            with open(filepath, 'r') as csvfile:
                                reader = csv.DictReader(csvfile)
                                trades = list(reader)
                                total_trades = len(trades)
                                
                                for trade in trades:
                                    pnl = float(trade.get('pnl', 0))
                                    total_pnl += pnl
                                    if pnl > 0:
                                        winning_trades += 1
                                
                                if trades:
                                    first_trade = trades[0].get('timestamp')
                                    last_trade = trades[-1].get('timestamp')
                        except Exception:
                            pass
                        
                        # Calculate duration
                        duration = "N/A"
                        if first_trade and last_trade:
                            try:
                                first_dt = datetime.fromisoformat(first_trade.replace('Z', '+00:00'))
                                last_dt = datetime.fromisoformat(last_trade.replace('Z', '+00:00'))
                                duration_seconds = (last_dt - first_dt).total_seconds()
                                hours = int(duration_seconds // 3600)
                                minutes = int((duration_seconds % 3600) // 60)
                                duration = f"{hours}h {minutes}m" if hours > 0 else f"{minutes}m"
                            except Exception:
                                duration = "N/A"
                        
                        win_rate = (winning_trades / total_trades * 100) if total_trades > 0 else 0
                        
                        report = {
                            "filename": filename,
                            "session_id": session_id,
                            "timestamp": timestamp,
                            "created_at": created_at,
                            "file_size": file_size,
                            "download_url": f"/reports/download/{filename}",
                            "stats": {
                                "total_trades": total_trades,
                                "total_pnl": round(total_pnl, 2),
                                "winning_trades": winning_trades,
                                "losing_trades": total_trades - winning_trades,
                                "win_rate": round(win_rate, 1),
                                "first_trade": first_trade,
                                "last_trade": last_trade
                            },
                            "duration": duration
                        }
                        reports.append(report)
                        
                except Exception as e:
                    logger.error(f"Error processing {filename}: {e}")
                    continue
        
        # Sort by creation time (newest first)
        reports.sort(key=lambda x: x['created_at'], reverse=True)
        return {"reports": reports}
        
    except Exception as e:
        logger.error(f"Error in list_reports: {e}")
        return {"reports": [], "error": str(e)}
    
@router.get("/reports/download/{filename}")
async def download_report(filename: str, user_id: int = Depends(get_current_user_id)):
    """Download one of the caller's CSV reports (404 for anyone else's)"""
    from fastapi.responses import FileResponse
    
    # Security: only allow CSV files with expected naming pattern
    if not REPORT_FILENAME_RE.match(filename):
        return JSONResponse(status_code=400, content={"status": "error", "error": "Invalid filename"})
    
    reports_dir = os.path.realpath(str(user_reports_dir(user_id)))
    filepath = os.path.realpath(os.path.join(reports_dir, filename))
    if not filepath.startswith(reports_dir + os.sep):
        return JSONResponse(status_code=400, content={"status": "error", "error": "Invalid filename"})
    
    if not os.path.isfile(filepath):
        return JSONResponse(status_code=404, content={"status": "error", "error": "File not found"})
    
    return FileResponse(
        path=filepath,
        filename=filename,
        media_type='text/csv'
    )
