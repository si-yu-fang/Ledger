from pathlib import Path

from fastapi.staticfiles import StaticFiles

PATH = "/tool/ledger"
app = StaticFiles(directory=Path(__file__).resolve().parent / "web", html=True)
