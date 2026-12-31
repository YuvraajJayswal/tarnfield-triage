from fastapi import FastAPI

app = FastAPI(title="Tarnfield triage")


@app.get("/health")
def health():
    return {"status": "ok"}
