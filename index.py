"""Vercel entrypoint: exposes the FastAPI app defined in the repository root.

The FastAPI framework preset expects an ASGI app named ``app`` inside
``api/index.py``. vercel.json bundles the root module via includeFiles so the
import resolves inside the serverless function.
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from app import app  # noqa: E402

# Some Vercel Python runtime versions look for the WSGI/ASGI callable under
# ``handler`` as well; keep both names bound.
handler = app
