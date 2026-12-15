"""Compatibility entry point.

The application lives in the ``app`` package (see app/main.py). This shim keeps
``uvicorn main:app`` and ``python main.py`` working for existing scripts and deployments.
"""
from app.main import app  # noqa: F401

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False)
