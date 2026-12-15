-- Copia de Api-Web-Personal/sql/guestbook_newsletter.sql, solo para las pruebas.
-- Libro de visitas y newsletter. Tablas en la misma D1 `cms` que usa el CMS.
-- Idempotente: se puede aplicar mas de una vez.
--   npx wrangler d1 execute cms --remote --file=./sql/guestbook_newsletter.sql

-- Firmas del libro de visitas. Nada se muestra hasta que status = 'approved'.
CREATE TABLE IF NOT EXISTS guestbook_entry (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    website     TEXT,
    message     TEXT NOT NULL,
    reply       TEXT,
    status      TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved')),
    flag        TEXT,              -- motivo de sospecha de spam, p.ej. 'PARECE SPAM · 4 enlaces'
    link_count  INTEGER NOT NULL DEFAULT 0,
    ip_hash     TEXT,              -- HMAC-SHA256(secreto, ip), solo para limitar envios
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    approved_at TEXT,
    replied_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_guestbook_status ON guestbook_entry(status, id);
CREATE INDEX IF NOT EXISTS idx_guestbook_ip ON guestbook_entry(ip_hash, created_at);

-- Suscriptores con doble confirmacion. `token` sirve para confirmar y para
-- darse de baja; se rota al volver a suscribirse.
CREATE TABLE IF NOT EXISTS subscriber (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    email            TEXT NOT NULL UNIQUE,
    status           TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'active', 'unsubscribed')),
    token            TEXT NOT NULL UNIQUE,
    ip_hash          TEXT,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    confirm_sent_at  TEXT,
    confirmed_at     TEXT,
    unsubscribed_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_subscriber_status ON subscriber(status);
CREATE INDEX IF NOT EXISTS idx_subscriber_ip ON subscriber(ip_hash, created_at);

-- Registro de confirmaciones enviadas, para topar cuantas recibe una misma direccion
-- (3 cada 24 h): sin esto cualquiera puede hacer que el dominio mande un correo a la
-- misma victima cada 10 minutos. Se puede purgar lo de mas de 2 dias.
CREATE TABLE IF NOT EXISTS newsletter_confirm_log (
    subscriber_id INTEGER NOT NULL,
    sent_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_newsletter_confirm_log ON newsletter_confirm_log (subscriber_id, sent_at);

-- Un correo del newsletter (un envio a todos los suscriptores activos).
CREATE TABLE IF NOT EXISTS newsletter_campaign (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,     -- 'post' | 'photo' | 'video' | 'note'
    ref_id        INTEGER NOT NULL,  -- id principal en entry (o en note)
    ref_ids       TEXT NOT NULL,     -- todos los ids, separados por coma (lote de fotos)
    subject       TEXT NOT NULL,
    html          TEXT NOT NULL,     -- con {{UNSUBSCRIBE_URL}} por reemplazar
    text          TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'sending' CHECK(status IN ('sending', 'sent')),
    total         INTEGER NOT NULL DEFAULT 0,
    sent_count    INTEGER NOT NULL DEFAULT 0,
    failed_count  INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at   TEXT
);

-- Cola de envio: una fila por suscriptor y campana. El cron la vacia por lotes.
CREATE TABLE IF NOT EXISTS newsletter_delivery (
    campaign_id    INTEGER NOT NULL REFERENCES newsletter_campaign(id) ON DELETE CASCADE,
    subscriber_id  INTEGER NOT NULL REFERENCES subscriber(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'sending', 'sent', 'failed', 'skipped')),
    claimed_at     TEXT,             -- cuando un lote la tomo ('sending')
    message_id     TEXT,
    error          TEXT,
    sent_at        TEXT,
    PRIMARY KEY (campaign_id, subscriber_id)
);
CREATE INDEX IF NOT EXISTS idx_campaign_ref ON newsletter_campaign(kind, ref_id);
CREATE INDEX IF NOT EXISTS idx_delivery_pending ON newsletter_delivery(status, campaign_id);
