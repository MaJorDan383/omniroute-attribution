"""Chart capture worker.

Runs under the *chart repo's* interpreter (it owns selenium + python-dotenv) and
writes a PNG straight to disk. The MCP server for the same tool is a thin wrapper
around this scraper, so calling the class directly removes a transport layer that
also interleaves human log lines into the JSON-RPC stream.

usage: python capture_worker.py <symbol> <interval> <out.png>
"""
import base64
import json
import sys
from pathlib import Path

CHART_REPO = Path(r"C:/Users/MaJor/Github/tradingview-chart-mcp")
sys.path.insert(0, str(CHART_REPO))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(CHART_REPO / ".env")
from tview_scraper import TradingViewScraper  # noqa: E402


def main() -> int:
    symbol, interval, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    with TradingViewScraper(headless=True, window_size="1600,1000",
                            chart_page_id=TradingViewScraper.DEFAULT_CHART_PAGE_ID,
                            use_save_shortcut=True) as scraper:
        url = scraper.get_chart_image_url(symbol, interval)
    if not url or not url.startswith("data:image/png;base64,"):
        print(json.dumps({"error": f"no image returned ({str(url)[:120]})"}))
        return 2
    raw = base64.b64decode(url.split(",", 1)[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw)
    print(json.dumps({"path": str(out), "bytes": len(raw), "symbol": symbol,
                      "interval": str(interval)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
