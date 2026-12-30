from pathlib import Path

from fastapi.staticfiles import StaticFiles

PATH = "/tool/ledger"


class Pages(StaticFiles):
    def file_response(self, *args, **more):
        response = super().file_response(*args, **more)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = Pages(directory=Path(__file__).resolve().parent / "web", html=True)
