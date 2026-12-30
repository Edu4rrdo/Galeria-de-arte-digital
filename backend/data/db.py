"""Capa de datos SQLite para Galería Galán."""

import os
import re
import secrets
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
from werkzeug.security import generate_password_hash

from backend.data.catalog_seed import ARTIST_DEFAULT, CATEGORIES, INITIAL_ARTWORKS

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "gallery.db")
TRASH_RETENTION_DAYS = 30

DEFAULT_SETTINGS = {
    "gallery_name": "Galería Galán",
    "gallery_tagline": "Cuadros Originales, Pinturas al Óleo y Colección en Línea",
    "require_login": "false",
    "require_email_verification": "false",
    "shipping_flat_mxn": "0",
    "contact_email": "contacto@galeria.local",
    "artist_name": "Humberto Batista Galán",
    "artist_subtitle": "Artista plástico · Óleo, acrílico y técnica mixta",
    "artist_location": "Veracruz, México",
    "artist_quote": "“Cada lienzo busca detener un instante de luz, emoción y color para habitar contigo.”",
    "artist_bio": (
        "Con una trayectoria dedicada al color y la expresión figurativa, Humberto Batista Galán crea piezas originales "
        "que abarcan desde paisajes costeros e internacionales hasta retratos íntimos, composiciones botánicas "
        "y obras simbólicas. Cada cuadro se entrega firmado y con certificado de autenticidad. "
        "Puedes editar esta biografía y subir la fotografía del artista desde el Panel de Gestión."
    ),
    "artist_photo": "",
    "social_facebook": "https://www.facebook.com/profile.php?id=100058661873718",
    "social_tiktok": "https://www.tiktok.com/@galan.arte",
    "social_youtube": "https://www.youtube.com/@galanarte",
    "meta_pixel_id": os.environ.get("META_PIXEL_ID", "").strip(),
    "tiktok_pixel_id": os.environ.get("TIKTOK_PIXEL_ID", "").strip(),
    "origin_name": "Galería Galán",
    "origin_phone": "2290000000",
    "origin_street": "Av. Independencia",
    "origin_number": "100",
    "origin_district": "Centro",
    "origin_postal_code": "91700",
    "origin_city": "Veracruz",
    "origin_state": "VE",
    "shipping_insured_default": "true",
    "auto_generate_label": "true",
    "mp_fee_pass_through": "true",
    "mp_fee_percent": "3.49",
    "mp_fee_fixed_mxn": "4.00",
    "mp_fee_iva_percent": "16",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def get_settings(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    result = dict(DEFAULT_SETTINGS)
    for row in rows:
        result[row["key"]] = row["value"]
    return result


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return DEFAULT_SETTINGS.get(key, default)
    return row["value"]


def _is_usable_password(value: str) -> bool:
    if not value:
        return False
    stripped = value.strip()
    if len(stripped) < 8 or stripped.upper().startswith("CHANGE_ME_"):
        return False
    return True


def _seed_env_account(conn: sqlite3.Connection, role: str, prefix: str) -> None:
    username = os.environ.get(f"{prefix}_USERNAME", "").strip().lower()
    email = os.environ.get(f"{prefix}_EMAIL", "").strip().lower()
    full_name = os.environ.get(f"{prefix}_NAME", "").strip()
    password = os.environ.get(f"{prefix}_PASSWORD", "")

    if not username or not email or not _is_usable_password(password):
        print(
            f"[AVISO] Cuenta inicial '{role}' no sembrada: define {prefix}_USERNAME, "
            f"{prefix}_EMAIL y {prefix}_PASSWORD segura en tu archivo .env."
        )
        return

    if not full_name:
        full_name = "Administrador" if role == "admin" else "Dueño de la Galería"

    existing = conn.execute(
        "SELECT id FROM users WHERE LOWER(username) = ? OR LOWER(email) = ?",
        (username, email),
    ).fetchone()

    password_hash = generate_password_hash(password, method="scrypt")
    now = utc_now()

    if existing is None:
        conn.execute(
            """
            INSERT INTO users (username, email, full_name, role, password_hash, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (username, email, full_name, role, password_hash, now),
        )
    else:
        sync_env = os.environ.get("SYNC_ENV_ACCOUNTS", "false").strip().lower() in (
            "true",
            "1",
            "yes",
            "si",
            "sí",
        )
        if not sync_env:
            return
        # Sincroniza explícitamente desde .env cuando SYNC_ENV_ACCOUNTS=true.
        username_conflict = conn.execute(
            "SELECT id FROM users WHERE LOWER(username) = ? AND id != ?",
            (username, existing["id"]),
        ).fetchone()
        email_conflict = conn.execute(
            "SELECT id FROM users WHERE LOWER(email) = ? AND id != ?",
            (email, existing["id"]),
        ).fetchone()

        updates = [
            "role = ?",
            "full_name = ?",
            "password_hash = ?",
            "is_active = 1",
            "session_version = session_version + 1",
        ]
        params = [role, full_name, password_hash]

        if username_conflict is None:
            updates.append("username = ?")
            params.append(username)
        else:
            print(
                f"[AVISO] No se actualizó el usuario de '{role}' a {username} porque ya pertenece a otro usuario."
            )

        if email_conflict is None:
            updates.append("email = ?")
            params.append(email)
        else:
            print(
                f"[AVISO] No se actualizó el correo de '{role}' a {email} porque ya pertenece a otro usuario."
            )

        params.append(existing["id"])
        conn.execute(
            f"UPDATE users SET {', '.join(updates)} WHERE id = ?",
            params,
        )


def slugify_title(title: str, fallback: str = "obra") -> str:
    """Genera un slug URL ASCII limpio sin espacios, acentos ni símbolos."""
    text = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return text[:80] or fallback


def unique_slug(conn: sqlite3.Connection, title: str, exclude_id: int | None = None) -> str:
    base = slugify_title(title)
    candidate = base
    counter = 2
    while True:
        if exclude_id is None:
            row = conn.execute("SELECT 1 FROM artworks WHERE slug = ?", (candidate,)).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM artworks WHERE slug = ? AND id != ?", (candidate, exclude_id)
            ).fetchone()
        if row is None:
            return candidate
        candidate = f"{base}-{counter}"
        counter += 1


def _migrate_artworks_slug(conn: sqlite3.Connection) -> None:
    """Agrega y puebla la columna slug en bases existentes de forma idempotente."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(artworks)").fetchall()}
    if "slug" not in existing:
        conn.execute("ALTER TABLE artworks ADD COLUMN slug TEXT NOT NULL DEFAULT ''")

    rows = conn.execute("SELECT id, title, slug FROM artworks ORDER BY id ASC").fetchall()
    used: set[str] = set()
    for row in rows:
        cur_slug = (row["slug"] or "").strip()
        if cur_slug and cur_slug not in used:
            used.add(cur_slug)
            continue
        base = slugify_title(row["title"], fallback=f"obra-{row['id']}")
        candidate = base
        idx = 2
        while candidate in used:
            candidate = f"{base}-{idx}"
            idx += 1
        used.add(candidate)
        conn.execute("UPDATE artworks SET slug = ? WHERE id = ?", (candidate, row["id"]))

    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_artworks_slug ON artworks (slug)")


def generate_certificate_folio(
    conn: sqlite3.Connection, artwork_id: int, year: int | None = None
) -> str:
    """Genera un folio único de autenticidad: GAL-COA-<YYYY>-<ID:04d>-<4_HEX>."""
    if year is None:
        year = datetime.now(timezone.utc).year
    while True:
        suffix = secrets.token_hex(2).upper()
        candidate = f"GAL-COA-{int(year):04d}-{int(artwork_id):04d}-{suffix}"
        row = conn.execute(
            "SELECT 1 FROM artworks WHERE certificate_folio = ?", (candidate,)
        ).fetchone()
        if row is None:
            return candidate


def _migrate_artworks_certificate_folio(conn: sqlite3.Connection) -> None:
    """Agrega y puebla la columna certificate_folio en bases existentes de forma idempotente."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(artworks)").fetchall()}
    if "certificate_folio" not in existing:
        conn.execute(
            "ALTER TABLE artworks ADD COLUMN certificate_folio TEXT NOT NULL DEFAULT ''"
        )

    rows = conn.execute(
        "SELECT id, certificate_folio, created_at FROM artworks ORDER BY id ASC"
    ).fetchall()
    used: set[str] = set()
    cur_year = datetime.now(timezone.utc).year
    for row in rows:
        cur_folio = (row["certificate_folio"] or "").strip()
        if cur_folio and cur_folio not in used:
            used.add(cur_folio)
            continue
        raw_created = str(row["created_at"] or "")
        year = int(raw_created[:4]) if len(raw_created) >= 4 and raw_created[:4].isdigit() else cur_year
        while True:
            suffix = secrets.token_hex(2).upper()
            candidate = f"GAL-COA-{year:04d}-{int(row['id']):04d}-{suffix}"
            if candidate not in used:
                break
        used.add(candidate)
        conn.execute(
            "UPDATE artworks SET certificate_folio = ? WHERE id = ?",
            (candidate, row["id"]),
        )

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_artworks_certificate_folio "
        "ON artworks (certificate_folio)"
    )


def _migrate_artworks_deleted_at(conn: sqlite3.Connection) -> None:
    """Agrega la columna deleted_at para borrado suave / Papelera de 30 días."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(artworks)").fetchall()}
    if "deleted_at" not in existing:
        conn.execute("ALTER TABLE artworks ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_artworks_deleted_at ON artworks (deleted_at)")


def _migrate_artworks_creation_year(conn: sqlite3.Connection) -> None:
    """Agrega la columna creation_year de forma idempotente en bases existentes."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(artworks)").fetchall()}
    if "creation_year" not in existing:
        conn.execute("ALTER TABLE artworks ADD COLUMN creation_year TEXT NOT NULL DEFAULT ''")


def purge_expired_artworks(
    conn: sqlite3.Connection,
    uploads_dir: str | None = None,
    retention_days: int = TRASH_RETENTION_DAYS,
) -> int:
    """Elimina definitivamente las obras que llevan >= retention_days días en Papelera."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(retention_days))).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    expired = conn.execute(
        "SELECT id, image_source, image_filename FROM artworks "
        "WHERE deleted_at != '' AND deleted_at <= ?",
        (cutoff,),
    ).fetchall()
    if not expired:
        return 0

    for row in expired:
        conn.execute("DELETE FROM artworks WHERE id = ?", (row["id"],))
        if uploads_dir and row["image_source"] == "uploads" and row["image_filename"]:
            raw_fname = str(row["image_filename"]).strip()
            if (
                raw_fname
                and "/" not in raw_fname
                and "\\" not in raw_fname
                and "\x00" not in raw_fname
                and os.path.basename(raw_fname) == raw_fname
            ):
                real_base = os.path.realpath(uploads_dir)
                path = os.path.realpath(os.path.join(uploads_dir, raw_fname))
                if path.startswith(real_base + os.sep) and os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
    conn.commit()
    return len(expired)


def _migrate_artworks_status_check(conn: sqlite3.Connection) -> None:
    """Reconstruye artworks si el CHECK de status aún no permite 'exhibicion'."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'artworks'"
    ).fetchone()
    if not row or not row["sql"]:
        return
    if "'exhibicion'" in row["sql"]:
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        conn.execute(
            """
            CREATE TABLE artworks_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT NOT NULL DEFAULT '',
                certificate_folio TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                dimensions TEXT NOT NULL,
                category TEXT NOT NULL,
                technique TEXT NOT NULL,
                creation_year TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL,
                price_mxn REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'disponible'
                    CHECK (status IN ('disponible', 'reservada', 'vendida', 'exhibicion')),
                featured INTEGER NOT NULL DEFAULT 0,
                image_source TEXT NOT NULL CHECK (image_source IN ('img', 'uploads')),
                image_filename TEXT NOT NULL,
                display_order INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT NOT NULL DEFAULT '',
                vip_until TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO artworks_new (
                id, title, artist, dimensions, category, technique, description,
                price_mxn, status, featured, image_source, image_filename,
                display_order, created_at, updated_at
            )
            SELECT id, title, artist, dimensions, category, technique, description,
                   price_mxn, status, featured, image_source, image_filename,
                   display_order, created_at, updated_at
              FROM artworks
            """
        )
        conn.execute("DROP TABLE artworks")
        conn.execute("ALTER TABLE artworks_new RENAME TO artworks")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_users_columns(conn: sqlite3.Connection) -> None:
    """Agrega de forma idempotente email_verified, session_version y columnas 2FA a bases existentes."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "email_verified" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1")
    if "session_version" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1")
    if "totp_secret" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT NOT NULL DEFAULT ''")
    if "totp_enabled" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0")
    if "totp_last_step" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN totp_last_step INTEGER NOT NULL DEFAULT 0")
    if "terms_accepted_at" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN terms_accepted_at TEXT NOT NULL DEFAULT ''")
    if "marketing_opt_in" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN marketing_opt_in INTEGER NOT NULL DEFAULT 0")


def _migrate_email_verifications_columns(conn: sqlite3.Connection) -> None:
    existing = {
        row["name"] for row in conn.execute("PRAGMA table_info(email_verifications)").fetchall()
    }
    if "terms_accepted" not in existing:
        conn.execute(
            "ALTER TABLE email_verifications ADD COLUMN terms_accepted INTEGER NOT NULL DEFAULT 0"
        )
    if "marketing_opt_in" not in existing:
        conn.execute(
            "ALTER TABLE email_verifications ADD COLUMN marketing_opt_in INTEGER NOT NULL DEFAULT 0"
        )


def _migrate_artworks_vip_until(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(artworks)").fetchall()}
    if "vip_until" not in existing:
        conn.execute("ALTER TABLE artworks ADD COLUMN vip_until TEXT NOT NULL DEFAULT ''")


def _migrate_orders_columns(conn: sqlite3.Connection) -> None:
    """Agrega de forma idempotente columnas de pago a bases existentes."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
    migrations = [
        ("payment_provider", "TEXT NOT NULL DEFAULT 'manual'"),
        ("payment_status", "TEXT NOT NULL DEFAULT 'pendiente'"),
        ("mp_preference_id", "TEXT NOT NULL DEFAULT ''"),
        ("mp_payment_id", "TEXT NOT NULL DEFAULT ''"),
        ("mp_checkout_url", "TEXT NOT NULL DEFAULT ''"),
        ("paid_at", "TEXT NOT NULL DEFAULT ''"),
        ("dest_postal_code", "TEXT NOT NULL DEFAULT ''"),
        ("dest_city", "TEXT NOT NULL DEFAULT ''"),
        ("dest_state", "TEXT NOT NULL DEFAULT ''"),
        ("dest_district", "TEXT NOT NULL DEFAULT ''"),
        ("dest_street", "TEXT NOT NULL DEFAULT ''"),
        ("dest_number", "TEXT NOT NULL DEFAULT ''"),
        ("shipping_carrier", "TEXT NOT NULL DEFAULT ''"),
        ("shipping_service", "TEXT NOT NULL DEFAULT ''"),
        ("shipping_service_name", "TEXT NOT NULL DEFAULT ''"),
        ("shipping_insured", "INTEGER NOT NULL DEFAULT 1"),
        ("tracking_number", "TEXT NOT NULL DEFAULT ''"),
        ("label_url", "TEXT NOT NULL DEFAULT ''"),
        ("track_url", "TEXT NOT NULL DEFAULT ''"),
        ("label_status", "TEXT NOT NULL DEFAULT ''"),
        ("label_error", "TEXT NOT NULL DEFAULT ''"),
        ("delivered_at", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col, definition in migrations:
        if col not in existing:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col} {definition}")


def init_db() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'owner', 'cliente')),
                password_hash TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                email_verified INTEGER NOT NULL DEFAULT 1,
                session_version INTEGER NOT NULL DEFAULT 1,
                totp_secret TEXT NOT NULL DEFAULT '',
                totp_enabled INTEGER NOT NULL DEFAULT 0,
                totp_last_step INTEGER NOT NULL DEFAULT 0,
                terms_accepted_at TEXT NOT NULL DEFAULT '',
                marketing_opt_in INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS email_verifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                username TEXT NOT NULL,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                terms_accepted INTEGER NOT NULL DEFAULT 0,
                marketing_opt_in INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_email_verifications_email
                ON email_verifications (email);

            CREATE TABLE IF NOT EXISTS password_resets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                email TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                terms_accepted INTEGER NOT NULL DEFAULT 0,
                marketing_opt_in INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_password_resets_user
                ON password_resets (user_id);

            CREATE TABLE IF NOT EXISTS email_change_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                new_email TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                terms_accepted INTEGER NOT NULL DEFAULT 0,
                marketing_opt_in INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_email_change_user
                ON email_change_requests (user_id);

            CREATE TABLE IF NOT EXISTS totp_recovery_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                code_hash TEXT NOT NULL,
                used_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_totp_recovery_user
                ON totp_recovery_codes (user_id);

            CREATE TABLE IF NOT EXISTS artworks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT NOT NULL DEFAULT '',
                certificate_folio TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                dimensions TEXT NOT NULL,
                category TEXT NOT NULL,
                technique TEXT NOT NULL,
                creation_year TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL,
                price_mxn REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'disponible'
                    CHECK (status IN ('disponible', 'reservada', 'vendida', 'exhibicion')),
                featured INTEGER NOT NULL DEFAULT 0,
                image_source TEXT NOT NULL CHECK (image_source IN ('img', 'uploads')),
                image_filename TEXT NOT NULL,
                display_order INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT NOT NULL DEFAULT '',
                vip_until TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_code TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                customer_name TEXT NOT NULL,
                customer_email TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                shipping_address TEXT NOT NULL,
                payment_method TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                subtotal_mxn REAL NOT NULL,
                shipping_mxn REAL NOT NULL,
                total_mxn REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pendiente'
                    CHECK (status IN ('pendiente', 'confirmado', 'enviado', 'entregado', 'cancelado')),
                payment_provider TEXT NOT NULL DEFAULT 'manual',
                payment_status TEXT NOT NULL DEFAULT 'pendiente',
                mp_preference_id TEXT NOT NULL DEFAULT '',
                mp_payment_id TEXT NOT NULL DEFAULT '',
                mp_checkout_url TEXT NOT NULL DEFAULT '',
                paid_at TEXT NOT NULL DEFAULT '',
                dest_postal_code TEXT NOT NULL DEFAULT '',
                dest_city TEXT NOT NULL DEFAULT '',
                dest_state TEXT NOT NULL DEFAULT '',
                dest_district TEXT NOT NULL DEFAULT '',
                dest_street TEXT NOT NULL DEFAULT '',
                dest_number TEXT NOT NULL DEFAULT '',
                shipping_carrier TEXT NOT NULL DEFAULT '',
                shipping_service TEXT NOT NULL DEFAULT '',
                shipping_service_name TEXT NOT NULL DEFAULT '',
                shipping_insured INTEGER NOT NULL DEFAULT 1,
                tracking_number TEXT NOT NULL DEFAULT '',
                label_url TEXT NOT NULL DEFAULT '',
                track_url TEXT NOT NULL DEFAULT '',
                label_status TEXT NOT NULL DEFAULT '',
                label_error TEXT NOT NULL DEFAULT '',
                delivered_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id)
            );

            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                artwork_id INTEGER,
                title_snapshot TEXT NOT NULL,
                dimensions_snapshot TEXT NOT NULL,
                price_mxn REAL NOT NULL,
                FOREIGN KEY (order_id) REFERENCES orders (id) ON DELETE CASCADE,
                FOREIGN KEY (artwork_id) REFERENCES artworks (id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS favorites (
                user_id INTEGER NOT NULL,
                artwork_id INTEGER NOT NULL,
                PRIMARY KEY (user_id, artwork_id),
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
                FOREIGN KEY (artwork_id) REFERENCES artworks (id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS webhook_events (
                event_key TEXT PRIMARY KEY,
                received_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_addresses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                label TEXT NOT NULL DEFAULT 'Casa',
                recipient_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                postal_code TEXT NOT NULL,
                district TEXT NOT NULL,
                street TEXT NOT NULL,
                number TEXT NOT NULL,
                city TEXT NOT NULL,
                state TEXT NOT NULL,
                references_note TEXT NOT NULL DEFAULT '',
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_user_addresses_user
                ON user_addresses (user_id, is_default DESC, id DESC);

            CREATE TABLE IF NOT EXISTS vip_subscribers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                full_name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'web',
                is_active INTEGER NOT NULL DEFAULT 1,
                unsubscribe_token TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_vip_subscribers_active
                ON vip_subscribers (is_active, created_at DESC);

            CREATE TABLE IF NOT EXISTS damage_claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                description TEXT NOT NULL,
                photos_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'en_revision'
                    CHECK (status IN ('en_revision', 'en_tramite_seguro', 'resuelto', 'rechazado')),
                admin_notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (order_id) REFERENCES orders (id) ON DELETE CASCADE,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_damage_claims_status
                ON damage_claims (status, created_at DESC);

            CREATE TABLE IF NOT EXISTS rate_limit_hits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                store_key TEXT NOT NULL,
                hit_ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_rate_limit_key_ts
                ON rate_limit_hits (store_key, hit_ts);
            """
        )

        _migrate_users_columns(conn)
        _migrate_email_verifications_columns(conn)
        _migrate_orders_columns(conn)
        _migrate_artworks_status_check(conn)
        _migrate_artworks_slug(conn)
        _migrate_artworks_certificate_folio(conn)
        _migrate_artworks_deleted_at(conn)
        _migrate_artworks_creation_year(conn)
        _migrate_artworks_vip_until(conn)

        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )

        cat_count = conn.execute("SELECT COUNT(*) AS cnt FROM categories").fetchone()["cnt"]
        if cat_count == 0:
            now_cat = utc_now()
            for idx, cname in enumerate(CATEGORIES, start=1):
                conn.execute(
                    "INSERT OR IGNORE INTO categories (name, display_order, created_at) VALUES (?, ?, ?)",
                    (cname.strip(), idx, now_cat),
                )

        # Garantizar que cualquier categoría existente en artworks figure en categories
        existing_art_cats = conn.execute(
            "SELECT DISTINCT TRIM(category) AS cname FROM artworks "
            "WHERE TRIM(category) != '' AND deleted_at = '' ORDER BY cname ASC"
        ).fetchall()
        max_cat_order = conn.execute("SELECT COALESCE(MAX(display_order), 0) AS m FROM categories").fetchone()["m"]
        now_cat = utc_now()
        for row in existing_art_cats:
            cname = row["cname"]
            exists_cat = conn.execute(
                "SELECT 1 FROM categories WHERE LOWER(name) = LOWER(?)", (cname,)
            ).fetchone()
            if exists_cat is None:
                max_cat_order += 1
                conn.execute(
                    "INSERT OR IGNORE INTO categories (name, display_order, created_at) VALUES (?, ?, ?)",
                    (cname, max_cat_order, now_cat),
                )

        count = conn.execute("SELECT COUNT(*) AS cnt FROM artworks").fetchone()["cnt"]
        if count == 0:
            now = utc_now()
            for idx, item in enumerate(INITIAL_ARTWORKS, start=1):
                slug = unique_slug(conn, item["title"])
                cur = conn.execute(
                    """
                    INSERT INTO artworks (
                        slug, title, artist, dimensions, category, technique, description,
                        price_mxn, status, featured, image_source, image_filename,
                        display_order, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'disponible', ?, 'img', ?, ?, ?, ?)
                    """,
                    (
                        slug,
                        item["title"],
                        item.get("artist", ARTIST_DEFAULT),
                        item["dimensions"],
                        item["category"],
                        item["technique"],
                        item["description"],
                        float(item["price_mxn"]),
                        int(item.get("featured", 0)),
                        item["image_filename"],
                        idx,
                        now,
                        now,
                    ),
                )
                folio = generate_certificate_folio(conn, cur.lastrowid)
                conn.execute(
                    "UPDATE artworks SET certificate_folio = ? WHERE id = ?",
                    (folio, cur.lastrowid),
                )

        _seed_env_account(conn, "admin", "ADMIN")
        _seed_env_account(conn, "owner", "OWNER")

        conn.commit()
    finally:
        conn.close()


def get_categories(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM categories ORDER BY display_order ASC, id ASC"
    ).fetchall()
    return [r["name"] for r in rows]


def get_categories_with_counts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT c.id, c.name, c.display_order,
               (SELECT COUNT(*) FROM artworks a WHERE LOWER(a.category) = LOWER(c.name) AND a.deleted_at = '') AS artwork_count
          FROM categories c
         ORDER BY c.display_order ASC, c.id ASC
        """
    ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "name": r["name"],
            "display_order": int(r["display_order"]),
            "artwork_count": int(r["artwork_count"] or 0),
        }
        for r in rows
    ]


def ensure_category(conn: sqlite3.Connection, name: str) -> str:
    clean = re.sub(r"\s+", " ", str(name or "").strip())[:60]
    if not clean:
        return CATEGORIES[0]
    existing = conn.execute(
        "SELECT name FROM categories WHERE LOWER(name) = LOWER(?)",
        (clean,),
    ).fetchone()
    if existing is not None:
        return existing["name"]
    max_order = conn.execute("SELECT COALESCE(MAX(display_order), 0) AS m FROM categories").fetchone()["m"]
    conn.execute(
        "INSERT INTO categories (name, display_order, created_at) VALUES (?, ?, ?)",
        (clean, int(max_order) + 1, utc_now()),
    )
    return clean


def upsert_vip_subscriber(
    conn: sqlite3.Connection,
    email: str,
    full_name: str = "",
    source: str = "web",
    is_active: int = 1,
) -> tuple[dict, bool]:
    """Inserta o actualiza un suscriptor en la Lista VIP. Devuelve (row_dict, already_active)."""
    clean_email = str(email or "").strip().lower()[:160]
    clean_name = re.sub(r"\s+", " ", str(full_name or "").strip())[:100]
    clean_source = re.sub(r"[^a-zA-Z0-9_-]+", "", str(source or "web"))[:32] or "web"
    now = utc_now()

    existing = conn.execute(
        "SELECT * FROM vip_subscribers WHERE LOWER(email) = LOWER(?)",
        (clean_email,),
    ).fetchone()
    if existing is None:
        token = secrets.token_urlsafe(24)
        cur = conn.execute(
            """
            INSERT INTO vip_subscribers (
                email, full_name, source, is_active, unsubscribe_token, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (clean_email, clean_name, clean_source, int(bool(is_active)), token, now, now),
        )
        row = conn.execute("SELECT * FROM vip_subscribers WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row), False

    already_active = bool(existing["is_active"]) and bool(is_active)
    token = (existing["unsubscribe_token"] or "").strip() or secrets.token_urlsafe(24)
    new_name = clean_name or existing["full_name"] or ""
    conn.execute(
        """
        UPDATE vip_subscribers
           SET full_name = ?, is_active = ?, unsubscribe_token = ?, updated_at = ?
         WHERE id = ?
        """,
        (new_name, int(bool(is_active)), token, now, existing["id"]),
    )
    row = conn.execute("SELECT * FROM vip_subscribers WHERE id = ?", (existing["id"],)).fetchone()
    return dict(row), already_active


def is_vip_email(conn: sqlite3.Connection, email: str) -> bool:
    clean_email = str(email or "").strip().lower()
    if not clean_email:
        return False
    row = conn.execute(
        "SELECT 1 FROM vip_subscribers WHERE LOWER(email) = LOWER(?) AND is_active = 1 LIMIT 1",
        (clean_email,),
    ).fetchone()
    return row is not None
