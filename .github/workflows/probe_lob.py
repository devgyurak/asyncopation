import asyncio, os
os.environ["DJANGO_SETTINGS_MODULE"] = "harness.settings"
import django
django.setup()
import oracledb
from django.db import connection
from tests.support.oracle_live import live_driver

T = "lobprobe"
FORMS = {
    "values": ("INSERT INTO lobprobe (id, body) VALUES (%s, %s)", 1),
    "bulk": ("INSERT INTO lobprobe (id, body) SELECT * FROM (SELECT %s col_0, TO_NCLOB(%s) col_1 FROM DUAL UNION ALL SELECT %s, TO_NCLOB(%s) FROM DUAL)", 2),
    "update": ("UPDATE lobprobe SET body = %s WHERE id = 0", 0),
    "case": ("UPDATE lobprobe SET body = CASE WHEN id = %s THEN %s WHEN id = %s THEN %s ELSE NULL END WHERE id = 0", 3),
}
TEXTS = {"x4000": "x" * 4000, "x4001": "x" * 4001, "k1334": "가" * 1334, "k4001": "가" * 4001, "x32767": "x" * 32767, "x32768": "x" * 32768, "x40000": "x" * 40000, "k11000": "가" * 11000, "e40000": "é😀" * 20000, "x200000": "x" * 200000}

def params(kind, t):
    return {0: [t], 1: [1, t], 2: [1, t, 2, t], 3: [0, t, 5, t]}[kind]

def check(t):
    with connection.cursor() as c:
        c.execute("SELECT body FROM lobprobe")
        rows = [r[0].read() if hasattr(r[0], "read") else r[0] for r in c.fetchall()]
        return "ok" if t in rows and all(r in (t, "old") for r in rows) else f"WRONG {[len(r or '') for r in rows]}"

def clear():
    with connection.cursor() as c:
        c.execute("DELETE FROM lobprobe")
        c.execute("INSERT INTO lobprobe (id, body) VALUES (0, 'old')")

async def main():
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "1"
    with connection.cursor() as c:
        c.execute("DROP TABLE IF EXISTS lobprobe")
        c.execute("CREATE TABLE lobprobe (id NUMBER, body NCLOB)")
    async with live_driver() as driver, driver.connection() as ours:
        for form, (sql, kind) in FORMS.items():
            for name, t in TEXTS.items():
                clear()
                try:
                    with connection.cursor() as c:
                        c.execute(sql, params(kind, t))
                    d = check(t)
                except Exception as e:
                    d = str(e)[:60].replace("\n", " ")
                clear()
                try:
                    await ours.execute(sql, params(kind, t))
                    o = check(t)
                except Exception as e:
                    o = str(e)[:60].replace("\n", " ")
                clear()
                try:
                    raw = ours._session.raw
                    lob = await raw.createlob(oracledb.DB_TYPE_NCLOB, t)
                    n = 0
                    s = sql
                    ps = {}
                    for p in params(kind, t):
                        s = s.replace("%s", f":a{n}", 1)
                        ps[f"a{n}"] = lob if p == t else p
                        n += 1
                    with raw.cursor() as c:
                        await c.execute(s, ps)
                    l = check(t)
                except Exception as e:
                    l = str(e)[:60].replace("\n", " ")
                print(f"{form:7} {name:8} django={d:62} ours={o:62} lob={l}", flush=True)
asyncio.run(main())
