"""Create the 4 demo businesses (30 days of data each) for one owner.

    python scripts/seed_demo.py <owner_id>          # owner_id = the Supabase user id, or a dev:<uuid> id

Uses DATABASE_URL from backend/.env. Never run against a production project with real owners.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main(owner: str) -> None:
    from app.db import create_all, session_scope
    from app.services import demo, profiles, schemes

    await create_all()
    async with session_scope() as db:
        await schemes.seed(db)
        for persona in profiles.ACTIVE:
            biz = await demo.seed(db, owner, persona, 30)
            print(f"{persona}: {biz.name} ({biz.id})")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/seed_demo.py <owner_id>")
    asyncio.run(main(sys.argv[1]))
