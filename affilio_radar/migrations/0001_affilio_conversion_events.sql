-- Durable, append-only Affilio conversion events.
-- A single conversion may progress through pending -> approved -> declined.
-- The composite primary key makes each conversion/status callback idempotent.
CREATE TABLE IF NOT EXISTS affilio_conversion_events (
  conversion_id TEXT NOT NULL,
  event_type TEXT NOT NULL CHECK (event_type IN ('sale', 'lead', 'action')),
  status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'declined')),
  event_timestamp TEXT NOT NULL,
  aff_sub TEXT,
  payout_toman INTEGER CHECK (payout_toman IS NULL OR payout_toman >= 0),
  amount_toman INTEGER CHECK (amount_toman IS NULL OR amount_toman >= 0),
  items_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(items_json)),
  received_at TEXT NOT NULL,
  PRIMARY KEY (conversion_id, status)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_affilio_conversion_status_time
  ON affilio_conversion_events (status, event_timestamp DESC);

CREATE INDEX IF NOT EXISTS idx_affilio_conversion_aff_sub
  ON affilio_conversion_events (aff_sub)
  WHERE aff_sub IS NOT NULL;
