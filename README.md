# Lead Finder

Type a product and a city, and get 10 businesses (up to 50 if you ask) from Google Maps (India), collected through
[Apify](https://apify.com). Built with Django and SQLite. It runs on your own computer.

## First-time setup (Mac)

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Put a long random `SECRET_KEY` in `.env`. This prints one:

```bash
python -c "import secrets; print(secrets.token_urlsafe(50))"
```

Then create the database and your login:

```bash
python manage.py migrate
python manage.py createsuperuser
```

On Windows, use `py -m venv venv`, `venv\Scripts\activate` and `copy .env.example .env`.

## Start the app

```bash
source venv/bin/activate
python manage.py runserver
```

Open <http://127.0.0.1:8000> and sign in. Press Ctrl+C to stop.

## Test mode

`TEST_MODE=True` in `.env` shows a yellow banner and uses 12 made-up leads. Apify is not called and
no credit is used.

## Go live

1. In `.env`, set `APIFY_TOKEN` to your token from Apify (Settings, then API & Integrations) and set
   `TEST_MODE=False`. Never put the token anywhere else.
2. Restart the app and run one search.
3. Compare three leads with Google Maps, and check Billing in Apify (about $0.05 for 10 leads).

A search asks for `RESULTS_PER_SEARCH` results (10) and shows 10 per page. On the last page, **Next**
searches once for up to `RESULTS_FOR_MORE` (50); after that, paging is free. Apify cannot skip what was
already fetched, so those 50 include the first 10 and all of them are charged (about $0.30 in total).
The same search within 30 days shows the saved results.

## Credit protection

| Rule | Setting in `config/settings.py` |
| --- | --- |
| Results asked for per search (never above 50) | `RESULTS_PER_SEARCH` |
| Results per calendar month, India time | `MONTHLY_LIMIT` (800) |
| Results asked for by **Next** (never above 50) | `RESULTS_FOR_MORE` |
| Days a repeat search reuses saved results | `CACHE_DAYS` (30) |

Each run also has a $0.30 cost cap. The app cannot see credit used outside it (for example by n8n),
and deleting a search in admin lowers the app's count although Apify has already charged.

## Back up the database

All leads, statuses and searches are in `db.sqlite3`. This is safe even while the app is running:

```bash
mkdir -p backups && sqlite3 db.sqlite3 ".backup backups/leadfinder-$(date +%F).sqlite3"
```

To restore, stop the app and copy a backup over `db.sqlite3`. Copy backups to another drive too.
Backups and exports are ignored by Git because they hold phone numbers. Keep `.env` backed up privately.

## Tests

```bash
python manage.py test
```

## Before you rely on it

- 50 is a maximum. A narrow product in a small city may return far fewer.
- Scraping goes against Google's terms. Use the official Places API if you sell or share the app.
- Some numbers are personal mobiles. Contact people only about relevant business, stop when asked,
  and check India's rules on promotional messages.
- This setup is for your own computer. Before putting it online, turn `DEBUG` off and run
  `python manage.py check --deploy`.
