"""Online Village: check the Supabase PostgreSQL connection and expected schema.

No credential is printed. Run from a trusted environment with DATABASE_URL set.
This script does not change or erase any game data.
"""
import os
import sys
from urllib.parse import urlsplit

EXPECTED = {'residents', 'fish_records', 'board_posts', 'board_status'}


def main():
    url = os.environ.get('DATABASE_URL', '').strip()
    if not url:
        print('ERROR: DATABASE_URL has not been set in this environment.')
        return 1
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('postgres', 'postgresql') or not parsed.hostname:
            raise ValueError('Invalid PostgreSQL connection URL')
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(url, connect_timeout=12, sslmode='require', row_factory=dict_row) as con:
            with con.cursor() as cur:
                cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s", ('village',))
                present = {row['table_name'] for row in cur.fetchall()}
        missing = sorted(EXPECTED - present)
        if missing:
            print('CONNECTED, but missing village tables: ' + ', '.join(missing))
            return 2
        print('SUCCESS: Supabase connection established; all four village tables found.')
        print('The game has NOT been switched to Supabase yet.')
        return 0
    except Exception as exc:
        print('CONNECTION FAILED: ' + type(exc).__name__)
        print('Check the database password, pooler URI, IPv4 connectivity and SSL settings.')
        return 3


if __name__ == '__main__':
    sys.exit(main())
