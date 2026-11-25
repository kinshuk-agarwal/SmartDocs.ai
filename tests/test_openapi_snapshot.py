"""The React client is typed from frontend/src/lib/api/openapi.json. Fail if the API drifts from it.

Regenerate with:  cd frontend && npm run gen:api
"""
from __future__ import annotations

import json

from smartdocs_ai import config
from smartdocs_ai.main import app


def test_frontend_openapi_snapshot_matches_backend():
    snapshot = config.PROJECT_ROOT / "frontend" / "src" / "lib" / "api" / "openapi.json"
    assert snapshot.is_file(), "missing frontend API snapshot; run `npm run gen:api` in frontend/"
    assert json.loads(snapshot.read_text(encoding="utf-8")) == json.loads(json.dumps(app.openapi())), (
        "API contract changed: run `npm run gen:api` in frontend/ and update the client"
    )
