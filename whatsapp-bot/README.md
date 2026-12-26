# WhatsApp Bot — Hostinger PHP + SQLite Backend

Pure PHP + SQLite backend to upload on Hostinger shared hosting.
Keeps track of all messaged customers/vendors in `sent_log.db` so even if Render sleeps or restarts, no one is ever re-messaged.

## Files
- `index.php` — Dashboard showing Total, Already Messaged, Remaining, and recent logs.
- `api.php` — JSON API:
  - `GET api.php?action=stats`
  - `GET api.php?action=next_target`
  - `POST api.php?action=mark_sent` (JSON body: `{"phone": "...", "party_name": "...", "message": "..."}`)
- `db.php` — SQLite (`sent_log.db`) & CSV loader.
- `customers_vendors.csv` & `finished_goods.csv` — Data files.

## Upload to Hostinger
Upload the entire `whatsapp-bot/` folder into `public_html/whatsapp-bot/` on Hostinger. No extra packages needed (uses built-in PHP PDO SQLite).
