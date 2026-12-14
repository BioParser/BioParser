import uvicorn


def main() -> None:
    from .app import app

    uvicorn.run(app, host="127.0.0.1", port=8080, log_config=None, log_level="info")
