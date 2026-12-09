# FlashDeck

FastAPI + PostgreSQL backend, offline-first vanilla JS frontend (one HTML file, no build step).

## Run it
```bash
docker compose up -d                      # starts Postgres
cd backend
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export SECRET_KEY="$(python -c 'import secrets;print(secrets.token_hex(32))')"
uvicorn main:app --reload
```
Open http://localhost:8000 (API docs at /docs). Tables are created on startup.
Set `DATABASE_URL` to use your own Postgres.

## How it maps to your report
FR1 auth · FR2-3 cards in course decks · FR4 instant search · FR5 flip and next · FR6 edit/delete (with undo) ·
FR7 cloud sync · FR8 know it / not yet + progress · NFR1 first-card form · NFR2 offline + sync ·
NFR3 local search, tiny page · NFR5 bcrypt + per-user data · NFR6 backup in Postgres · NFR7 any modern browser.
Not built (your "Could" items): FR9 pictures, FR10 sharing.
