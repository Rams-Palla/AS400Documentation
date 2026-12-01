import copy
import hashlib
import json
import os
import sqlite3
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from .config import DATA, MODE, credential, required


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class Conflict(ValueError):
    pass


class LocalStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS project (id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def connect(self):
        return sqlite3.connect(self.root / "projects.db", timeout=30)

    def list(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT body FROM project")]

    def get(self, key):
        with self.connect() as db:
            row = db.execute("SELECT body FROM project WHERE id=?", (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return json.loads(row[0])

    def create(self, project):
        with self.connect() as db:
            db.execute("INSERT INTO project VALUES (?,?)", (project["id"], encode(project)))

    def edit(self, key, update):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM project WHERE id=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            old = json.loads(row[0])
            new = copy.deepcopy(old)
            update(new)
            if new != old:
                db.execute("UPDATE project SET body=? WHERE id=?", (encode(new), key))
            return new

    def put(self, key, data):
        path = self.root / "blobs" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not path.exists():
                tmp = path.with_name(uuid4().hex + ".tmp")
                try:
                    tmp.write_bytes(data)
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)

    def read(self, key):
        try:
            return (self.root / "blobs" / key).read_bytes()
        except FileNotFoundError as exc:
            raise KeyError(key) from exc

    def exists(self, key):
        return (self.root / "blobs" / key).is_file()


class AzureStore:
    def __init__(self):
        from azure.data.tables import TableClient
        from azure.storage.blob import ContainerClient
        account, = required("ARTIFACT_ACCOUNT")
        identity = credential()
        self.table = TableClient(f"https://{account}.table.core.windows.net", "projects", credential=identity)
        self.blobs = ContainerClient(f"https://{account}.blob.core.windows.net", "artifacts", credential=identity)

    def list(self):
        return [self.read_project(row) for row in self.table.query_entities("PartitionKey eq 'project'")]

    def entity(self, key):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return self.table.get_entity("project", key)
        except ResourceNotFoundError as exc:
            raise KeyError(key) from exc

    def read_project(self, row):
        return json.loads(self.read(row["State"]))

    def get(self, key):
        return self.read_project(self.entity(key))

    def record(self, value):
        data = encode(value)
        key = f'{value["id"]}/state/{digest(data)}.json'
        self.put(key, data)
        return {"PartitionKey": "project", "RowKey": value["id"], "State": key}

    def create(self, project):
        self.table.create_entity(self.record(project))

    def edit(self, key, update):
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceModifiedError
        for _ in range(8):
            row = self.entity(key)
            old = self.read_project(row)
            new = copy.deepcopy(old)
            update(new)
            if new == old:
                return new
            try:
                self.table.update_entity(self.record(new), etag=row.metadata["etag"],
                                         match_condition=MatchConditions.IfNotModified)
                return new
            except ResourceModifiedError:
                continue
        raise Conflict("Concurrent updates. Reload and try again.")

    def put(self, key, data):
        from azure.core.exceptions import ResourceExistsError
        try:
            self.blobs.upload_blob(key, data)
        except ResourceExistsError:
            pass

    def read(self, key):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return self.blobs.download_blob(key).readall()
        except ResourceNotFoundError as exc:
            raise KeyError(key) from exc

    def exists(self, key):
        return self.blobs.get_blob_client(key).exists()


@lru_cache
def get_store():
    return AzureStore() if MODE == "azure" else LocalStore(DATA)
