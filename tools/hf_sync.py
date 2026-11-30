"""The data between runs (D54, D106): a private Hugging Face dataset holds what an update needs and the app's serving
database; GitHub's runner and the app start empty and pull it; the update pushes back what changed.

  python tools/hf_sync.py status          what a push would send (no upload)
  python tools/hf_sync.py push            pack and upload the changed packs, one commit (after a successful update)
  python tools/hf_sync.py pull            download and unpack everything an update needs
  python tools/hf_sync.py pull --only serving.duckdb      the app: its database alone

The dataset and the token come from the environment (HF_DATASET, e.g. 'owner/mimir-data'; HF_TOKEN), never from the
repo; the token is never printed. HF_STORE=<folder> uses a local folder instead of Hugging Face (tests, a dry run).

Packs: folders as uncompressed tar files (Hugging Face advises against tens of thousands of loose files; uncompressed,
its chunk deduplication sends only what changed inside). Each pack carries every file's exact modified time (the
fingerprints and verify_files read them; tar keeps whole seconds only) and is restored with it. The raw files an
update does without (D106) are never stored. A push sends the changed packs and the state file in one commit, so the
dataset is never half old, half new; a pull checks every pack against the state's checksum before unpacking.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

STATE = "state.json"
MTIMES = "__mtimes__.json"
# pack name -> the folders or files it holds (relative to the repo root)
PACKS = {
    "processed_prices.tar": ["data/processed/prices"],
    "processed.tar": ["data/processed"],
    "raw_prices.tar": ["data/raw/prices"],
    "raw_edinet.tar": ["data/raw/edinet"],
    "raw.tar": ["data/raw"],
    "records.tar": ["data/reference", "data/checks", "data/regression", "reference"],
}
PLAIN = {"finance.duckdb": "data/finance.duckdb", "serving.duckdb": "data/serving.duckdb"}
# never stored: what the cloud update does without (D106), working and backup folders, locks
EXCLUDE = ["data/raw/sec/quarterly", "data/raw/sec/companyfacts.zip", "data/raw/edinet/reports",
           "data/processed/update_backup", "data/duckdb_tmp", "data/update.lock"]


def _excluded(rel: str) -> bool:
    return any(rel == e or rel.startswith(e + "/") for e in EXCLUDE)


def pack_files(root: Path, name: str) -> list[str]:
    """The files of one pack: its folders, less what another (more specific) pack holds, less the excluded."""
    mine = PACKS[name]
    others = [p for n, ps in PACKS.items() if n != name for p in ps]
    out = []
    for top in mine:
        base = root / top
        if not base.exists():
            continue
        for f in sorted(base.rglob("*")) if base.is_dir() else [base]:
            if not f.is_file():
                continue
            rel = f.relative_to(root).as_posix()
            # a file belongs to the pack with the longest matching folder
            deeper = [o for o in others if (rel == o or rel.startswith(o + "/")) and len(o) > len(top)]
            if deeper or _excluded(rel):
                continue
            out.append(rel)
    return out


def listing_digest(root: Path, files: list[str]) -> str:
    """Cheap change detection: every file's path, size and modified time."""
    h = hashlib.sha256()
    for rel in files:
        st = (root / rel).stat()
        h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_pack(root: Path, files: list[str], out: Path) -> None:
    mtimes = {rel: (root / rel).stat().st_mtime_ns for rel in files}
    with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as t:
        data = json.dumps(mtimes).encode()
        info = tarfile.TarInfo(MTIMES)
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
        for rel in files:
            t.add(root / rel, arcname=rel, recursive=False)


def unpack(pack: Path, root: Path) -> int:
    """Unpack into root with exact modified times; members only under data/ or reference/, nothing else (the
    'data' filter refuses absolute paths, links out of the tree and special files)."""
    with tarfile.open(pack) as t:
        mtimes = json.loads(t.extractfile(MTIMES).read())
        members = [m for m in t.getmembers() if m.name != MTIMES]
        for m in members:
            if not (m.name.startswith("data/") or m.name.startswith("reference/")) or ".." in Path(m.name).parts:
                raise ValueError(f"{pack.name}: unexpected member {m.name!r}")
        t.extractall(root, members=members, filter="data")
    for rel, ns in mtimes.items():
        os.utime(root / rel, ns=(ns, ns))
    return len(members)


class DirStore:
    """A local folder standing in for the dataset (tests, a dry run)."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def get(self, name: str, dest: Path) -> bool:
        src = self.folder / name
        if not src.exists():
            return False
        shutil.copyfile(src, dest)
        return True

    def put(self, files: dict[str, Path], message: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        for name, src in files.items():
            tmp = self.folder / (name + ".part")
            shutil.copyfile(src, tmp)
            tmp.replace(self.folder / name)


class HFStore:
    """The private Hugging Face dataset."""

    def __init__(self, repo: str, token: str):
        from huggingface_hub import HfApi
        self.repo, self.token, self.api = repo, token, HfApi(token=token)

    def get(self, name: str, dest: Path) -> bool:
        from huggingface_hub import hf_hub_download
        from huggingface_hub.errors import EntryNotFoundError
        try:
            p = hf_hub_download(self.repo, name, repo_type="dataset", token=self.token, local_dir=dest.parent)
        except EntryNotFoundError:
            return False
        if Path(p) != dest:
            shutil.move(p, dest)
        return True

    def put(self, files: dict[str, Path], message: str) -> None:
        from huggingface_hub import CommitOperationAdd
        ops = [CommitOperationAdd(path_in_repo=name, path_or_fileobj=str(src)) for name, src in files.items()]
        self.api.create_commit(self.repo, ops, commit_message=message, repo_type="dataset")


def _setting(name: str, env_file: Path = Path(".env")) -> str | None:
    """From the environment (GitHub's secrets) or, on the laptop, from .env; never printed."""
    v = os.environ.get(name)
    if not v and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
    return v or None


def store_from_env() -> DirStore | HFStore:
    if os.environ.get("HF_STORE"):
        return DirStore(Path(os.environ["HF_STORE"]))
    repo, token = _setting("HF_DATASET"), _setting("HF_TOKEN")
    if not repo or not token:
        raise SystemExit("HF_DATASET and HF_TOKEN must be set (or HF_STORE for a local folder)")
    return HFStore(repo, token)


def remote_state(store, work: Path) -> dict:
    p = work / STATE
    return json.loads(p.read_text(encoding="utf-8")) if store.get(STATE, p) else {}


def local_state(root: Path) -> dict:
    out = {}
    for name in PACKS:
        files = pack_files(root, name)
        out[name] = {"listing": listing_digest(root, files), "files": len(files)}
    for name, rel in PLAIN.items():
        p = root / rel
        if p.exists():
            st = p.stat()
            out[name] = {"listing": f"{st.st_size}:{st.st_mtime_ns}", "files": 1, "mtime_ns": st.st_mtime_ns}
    return out


def changed(root: Path, store, work: Path) -> tuple[dict, dict, list[str]]:
    before, now = remote_state(store, work), local_state(root)
    names = [n for n in now if before.get(n, {}).get("listing") != now[n]["listing"]]
    return before, now, names


def push(root: Path, store, message: str = "update") -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        before, now, names = changed(root, store, work)
        files = {}
        for name in names:
            if name in PACKS:
                out = work / name
                make_pack(root, pack_files(root, name), out)
            else:
                out = root / PLAIN[name]
            now[name]["sha256"] = sha256(out)
            files[name] = out
        for name in now:
            if name not in names:
                now[name]["sha256"] = before[name].get("sha256")
        if not names:
            return []
        (work / STATE).write_text(json.dumps(now, indent=1), encoding="utf-8")
        store.put({**files, STATE: work / STATE}, message)       # one commit: the packs and the state together
        return names


def pull(root: Path, store, only: list[str] | None = None) -> dict:
    """Download, check and unpack; returns name -> files restored. A pack whose checksum differs stops the pull."""
    got = {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        state = remote_state(store, work)
        if not state:
            raise SystemExit("the dataset has no state.json: nothing pushed yet")
        for name, info in state.items():
            if only and name not in only:
                continue
            dest = work / name
            if not store.get(name, dest):
                raise SystemExit(f"{name} is in the state but not in the dataset")
            if info.get("sha256") and sha256(dest) != info["sha256"]:
                raise SystemExit(f"{name}: checksum differs from the state: not unpacked")
            if name in PACKS:
                got[name] = unpack(dest, root)
            else:
                target = root / PLAIN[name]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(dest, target)
                if info.get("mtime_ns"):
                    os.utime(target, ns=(info["mtime_ns"], info["mtime_ns"]))
                got[name] = 1
            dest.unlink(missing_ok=True)                    # one pack on disk at a time
    return got


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["status", "push", "pull"])
    ap.add_argument("--only", nargs="*", help="pull: these packs or files only (e.g. serving.duckdb)")
    ap.add_argument("--message", default="update", help="push: the commit message")
    args = ap.parse_args(argv)
    root, store = Path.cwd(), store_from_env()
    if args.action == "status":
        with tempfile.TemporaryDirectory() as tmp:
            _, now, names = changed(root, store, Path(tmp))
        for n in now:
            print(f"{n:22s} {now[n]['files']:7d} files  {'CHANGED' if n in names else 'same'}")
        return 0
    if args.action == "push":
        names = push(root, store, args.message)
        print("pushed:", ", ".join(names) if names else "nothing changed")
        return 0
    got = pull(root, store, args.only)
    print("pulled:", ", ".join(f"{n} ({k} files)" for n, k in got.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
