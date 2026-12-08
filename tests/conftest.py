import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="speakbook-test-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(Path(_tmp, "storage"))
os.environ["APP_ENV"] = "test"  # the only mode that allows the throwaway SQLite test database
os.environ["GEMINI_API_KEY"] = ""  # tests prove the core flow works with AI off
os.environ["SUPABASE_JWKS_URL"] = ""
# Never reach the real Supabase project from tests (backend/.env may configure Storage).
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_SERVICE_KEY"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402


@pytest_asyncio.fixture
async def client():
    from app.main import app, lifespan

    async with lifespan(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c


@pytest.fixture
def auth():
    import uuid

    return {"Authorization": f"Bearer dev:{uuid.uuid4()}"}
