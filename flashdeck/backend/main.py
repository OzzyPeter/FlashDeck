"""FlashDeck API: FastAPI + PostgreSQL.

Offline-first design (see report 5.1): the browser keeps cards on the device and
pushes/pulls changes through POST /api/sync. Items carry client-made UUIDs, so
cards can be created offline. Conflicts use last-write-wins on `updated_at`.
Every query is filtered by user_id, so cards are private (NFR5).
"""
import os
import re
import time
import uuid
from pathlib import Path
from typing import Literal

import bcrypt
import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import BigInteger, Boolean, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg2://flashdeck:flashdeck@localhost:5432/flashdeck")
if DATABASE_URL.startswith(("postgres://", "postgresql://")):
    DATABASE_URL = "postgresql+psycopg2://" + DATABASE_URL.split("://", 1)[1]

SECRET_KEY = os.getenv("SECRET_KEY", "change-me-in-production")
TOKEN_DAYS = 30
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


# ---------- database models ----------
class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(100))


class Deck(Base):  # one deck per course, e.g. "SEN 201"
    __tablename__ = "decks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(120))
    updated_at: Mapped[int] = mapped_column(BigInteger)
    synced_at: Mapped[int] = mapped_column(BigInteger, index=True)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)


class Card(Base):
    __tablename__ = "cards"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    deck_id: Mapped[str] = mapped_column(String(36), index=True)
    front: Mapped[str] = mapped_column(Text)
    back: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(8), default="new")  # new | know | notyet
    updated_at: Mapped[int] = mapped_column(BigInteger)
    synced_at: Mapped[int] = mapped_column(BigInteger, index=True)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------- schemas ----------
class DeckIO(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str = Field(min_length=8, max_length=36)
    name: str = Field(min_length=1, max_length=120)
    updated_at: int
    deleted: bool = False


class CardIO(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str = Field(min_length=8, max_length=36)
    deck_id: str = Field(min_length=8, max_length=36)
    front: str = Field(max_length=2000)
    back: str = Field(max_length=2000)
    status: Literal["new", "know", "notyet"] = "new"
    updated_at: int
    deleted: bool = False


class SyncIn(BaseModel):
    since: int = 0
    decks: list[DeckIO] = Field(default_factory=list, max_length=1000)
    cards: list[CardIO] = Field(default_factory=list, max_length=2000)


class SyncOut(BaseModel):
    decks: list[DeckIO]
    cards: list[CardIO]
    server_time: int


class SignupIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=72)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=72)


# ---------- helpers ----------
def get_db():
    with SessionLocal() as db:
        yield db


bearer = HTTPBearer(auto_error=False)


def make_token(user_id: str) -> str:
    return jwt.encode({"sub": user_id, "exp": int(time.time()) + TOKEN_DAYS * 86400}, SECRET_KEY, "HS256")


def current_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)) -> User:
    try:
        uid = jwt.decode(cred.credentials, SECRET_KEY, ["HS256"])["sub"] if cred else None
    except jwt.PyJWTError:
        uid = None
    user = db.get(User, uid) if uid else None
    if not user:
        raise HTTPException(401, "Your session has ended. Log in again.")
    return user


def public(u: User) -> dict:
    return {"id": u.id, "name": u.name, "email": u.email}


def upsert(db: Session, model, user_id: str, items, now: int):
    for it in items:
        row = db.get(model, it.id)
        if row is None:
            row = model(id=it.id, user_id=user_id)
            db.add(row)
        elif row.user_id != user_id or it.updated_at < row.updated_at:
            continue  # someone else's id, or the server copy is newer
        for k, v in it.model_dump().items():
            setattr(row, k, v)
        row.synced_at = now
        db.flush()


# ---------- app ----------
app = FastAPI(title="FlashDeck API")


@app.on_event("startup")
def create_tables():
    Base.metadata.create_all(engine)


@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/auth/signup", status_code=201)
def signup(data: SignupIn, db: Session = Depends(get_db)):
    email = data.email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "An account with this email already exists. Log in instead.")
    pw = bcrypt.hashpw(data.password.encode(), bcrypt.gensalt()).decode()
    user = User(name=data.name.strip(), email=email, password_hash=pw)
    db.add(user)
    db.commit()
    return {"token": make_token(user.id), "user": public(user)}


@app.post("/api/auth/login")
def login(data: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == data.email.strip().lower()))
    if not user or not bcrypt.checkpw(data.password.encode(), user.password_hash.encode()):
        raise HTTPException(400, "Email or password is wrong. Check both and try again.")
    return {"token": make_token(user.id), "user": public(user)}


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return public(user)


@app.post("/api/sync", response_model=SyncOut)
def sync(data: SyncIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    now = int(time.time() * 1000)
    upsert(db, Deck, user.id, data.decks, now)
    upsert(db, Card, user.id, data.cards, now)
    db.commit()
    decks = db.scalars(select(Deck).where(Deck.user_id == user.id, Deck.synced_at >= data.since)).all()
    cards = db.scalars(select(Card).where(Card.user_id == user.id, Card.synced_at >= data.since)).all()
    # 5s overlap so a write from another device that commits mid-request is never missed
    return SyncOut(
        decks=[DeckIO.model_validate(d) for d in decks],
        cards=[CardIO.model_validate(c) for c in cards],
        server_time=now - 5000,
    )


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(FRONTEND / "sw.js", media_type="application/javascript")


app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="web")
