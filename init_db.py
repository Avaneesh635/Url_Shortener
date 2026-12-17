def init_tables(conn):
    """Create URL shortener tables and B-Tree indexes idempotently."""
    with conn.cursor() as cursor:
        cursor.execute("CREATE SCHEMA IF NOT EXISTS public;")
        cursor.execute("SET search_path TO public;")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS url_users (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                hashed_pass TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin'))
            );
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS url_links (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id INT NOT NULL REFERENCES url_users(id) ON DELETE CASCADE,
                short_code TEXT UNIQUE NOT NULL,
                long_url TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS url_clicks (
                id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                link_id INT NOT NULL REFERENCES url_links(id) ON DELETE CASCADE,
                user_agent TEXT,
                clicked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
        """)

        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_url_links_user_id ON url_links(user_id);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_url_clicks_link_id ON url_clicks(link_id);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_url_clicks_clicked_at ON url_clicks(clicked_at);"
        )

    conn.commit()
