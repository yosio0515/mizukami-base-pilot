"""Persist fishing records in Supabase using the existing authenticated resident session.

This module must only be called by server-side code. Never expose DATABASE_URL.
"""
from aiohttp import web
from village_auth_api import db, current_resident


async def get_fish_book(request):
    with db() as con:
        resident = current_resident(con, request)
        if resident is None:
            return web.json_response({"error": "ログインが必要です。"}, status=401)
        rows = con.execute(
            """SELECT species_id, catch_count, best_size_cm
               FROM village.fish_records WHERE resident_id = %s""",
            (resident["id"],)
        ).fetchall()
    records = {
        row["species_id"]: {
            "count": row["catch_count"],
            "best": float(row["best_size_cm"] or 0)
        } for row in rows
    }
    return web.json_response({"records": records}, headers={"Cache-Control": "no-store"})


def save_fish_catch(request, result):
    """Persist exactly one server-generated catch; return saved count/best or None for guests.

    The species and size come from server.py, NOT from the browser request.
    """
    with db() as con:
        resident = current_resident(con, request)
        if resident is None:
            return None
        size = result.get("size") if result.get("kind") == "fish" else None
        row = con.execute(
            """INSERT INTO village.fish_records
               (resident_id, species_id, catch_count, best_size_cm, last_caught_at)
               VALUES (%s, %s, 1, %s, now())
               ON CONFLICT (resident_id, species_id)
               DO UPDATE SET
                 catch_count = village.fish_records.catch_count + 1,
                 best_size_cm = GREATEST(
                     COALESCE(village.fish_records.best_size_cm, 0),
                     COALESCE(EXCLUDED.best_size_cm, 0)
                 ),
                 last_caught_at = now()
               RETURNING catch_count, best_size_cm""",
            (resident["id"], result["id"], size)
        ).fetchone()
        return {"count": row["catch_count"], "best": float(row["best_size_cm"] or 0)}


def register_fish(app):
    app.router.add_get("/api/village/fish/book", get_fish_book)
