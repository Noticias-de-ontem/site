"""Durable publication claims in a dedicated Git branch for GitHub Actions."""

import base64
import hashlib
import json
import os
from datetime import datetime, timezone

import requests

BRANCH = "editorial-operations"


class PublicationLedger:
    def __init__(self):
        self.repo = os.environ.get("GITHUB_REPOSITORY", "")
        self.token = os.environ.get("GITHUB_TOKEN", "")
        if not self.repo or not self.token:
            raise RuntimeError("Publication ledger requires GitHub repository credentials.")
        self.base = f"https://api.github.com/repos/{self.repo}"
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {self.token}",
                                     "Accept": "application/vnd.github+json"})

    def ensure_branch(self):
        ref = self.session.get(f"{self.base}/git/ref/heads/{BRANCH}", timeout=30)
        if ref.status_code == 200:
            return
        if ref.status_code != 404:
            ref.raise_for_status()
        head = self.session.get(f"{self.base}/git/ref/heads/main", timeout=30)
        head.raise_for_status()
        created = self.session.post(f"{self.base}/git/refs", timeout=30,
                                    json={"ref": f"refs/heads/{BRANCH}", "sha": head.json()["object"]["sha"]})
        if created.status_code != 422:  # Another runner may have created it.
            created.raise_for_status()

    def read(self, path):
        response = self.session.get(f"{self.base}/contents/{path}", params={"ref": BRANCH}, timeout=30)
        if response.status_code == 404:
            return None, None
        response.raise_for_status()
        data = response.json()
        return json.loads(base64.b64decode(data["content"])), data["sha"]

    def write(self, path, record, sha=None):
        content = base64.b64encode(json.dumps(record, sort_keys=True).encode()).decode()
        payload = {"message": "Record publication state [skip ci]", "branch": BRANCH, "content": content}
        if sha:
            payload["sha"] = sha
        for _ in range(3):
            response = self.session.put(f"{self.base}/contents/{path}", json=payload, timeout=30)
            if response.status_code not in {409, 422}:
                response.raise_for_status()
                return True
            _, current_sha = self.read(path)
            if current_sha != sha:
                return False
        return False

    def publish(self, key, revision, send, reconcile, successful):
        self.ensure_branch()
        path = "publications/" + key.split("/", 1)[0] + "/" + hashlib.sha256(key.encode()).hexdigest() + ".json"
        record, sha = self.read(path)
        if record:
            if record.get("revision") != revision:
                print(f"[Publicação] Revisão diferente para {key}; é necessária reconciliação.")
                return None
            if record.get("status") == "confirmed":
                return record.get("result")
            found = reconcile()
            if found and successful(found):
                record.update(status="confirmed", result=found)
                return found if self.write(path, record, sha) else None
            # A request may have succeeded before the runner stopped. Keep it
            # pending until the provider confirms its outcome.
            print(f"[Publicação] Estado por reconciliar para {key}.")
            return None
        record = {"key": key, "revision": revision, "status": "sending",
                  "created_at": datetime.now(timezone.utc).isoformat()}
        if not self.write(path, record):
            return None
        _, sha = self.read(path)
        result = send()
        if result and successful(result):
            record.update(status="confirmed", result=result)
            if not self.write(path, record, sha):
                print(f"[Publicação] Confirmação por reconciliar para {key}.")
            return result
        record["status"] = "uncertain"
        self.write(path, record, sha)
        return None


def guarded_publish(key, revision, send, reconcile, successful):
    if os.getenv("GITHUB_ACTIONS", "").lower() != "true":
        return send()
    try:
        return PublicationLedger().publish(key, revision, send, reconcile, successful)
    except (requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
        print(f"[Publicação] Registo indisponível para {key} ({type(exc).__name__}).")
        return None
