from contextlib import asynccontextmanager
import os

from fastapi import Depends, FastAPI, HTTPException
from psycopg import Connection, Error as PsycopgError

from db import close_pool, get_db, open_pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    open_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(title="Tarnfield triage", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/db")
def health_db(conn: Connection = Depends(get_db)):
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), 1")
            row = cur.fetchone()
    except PsycopgError as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc

    response = {
        "status": "ok",
        "database": row[0],
    }
    branch = os.getenv("NEON_BRANCH")
    if branch:
        response["branch"] = branch
    return response
