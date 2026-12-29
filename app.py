from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse

from projects.ledger import original, router as ledger

API = "/api/ledger"
app = FastAPI(docs_url=None, openapi_url=None, redoc_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.include_router(ledger.router, prefix=API)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
@app.get(original.PATH, include_in_schema=False)
def to_page():
    return RedirectResponse(original.PATH + "/", 307)


app.mount(original.PATH, original.app)
