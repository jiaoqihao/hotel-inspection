from pathlib import Path

REPORT_STYLE = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
