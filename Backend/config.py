import os
from pathlib import Path
from threading import Lock
import certifi
from dotenv import load_dotenv
from pymongo import MongoClient

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "sa_infra")

_lock = Lock()
_client = None
_db = None


def get_db():
    global _client, _db
    if _db is not None:
        return _db

    with _lock:
        if _db is None:
            mongo_uri = os.getenv("MONGO_URI")
            if not mongo_uri:
                raise RuntimeError("MONGO_URI is not set in .env")

            kwargs = {"serverSelectionTimeoutMS": 5000}
            if mongo_uri.startswith("mongodb+srv://"):
                kwargs["tlsCAFile"] = certifi.where()

            _client = MongoClient(mongo_uri, **kwargs)
            _db = _client[os.getenv("MONGO_DB_NAME", MONGO_DB_NAME)]
    return _db