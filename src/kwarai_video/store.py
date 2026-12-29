"""Project storage: every project is a folder holding a human-editable project.yaml.

Deleted projects, shots and takes are moved to a `.trash/` folder instead of being erased, so a mistake can be
undone. Reads of `task.json` files are cached by file identity, because the takes panel asks for them repeatedly.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from .edit.models import EditDoc
from .models import Engine, Project, Run, Shot, new_id, utcnow

PROJECT_FILE = "project.yaml"
EDIT_FILE = "edit.yaml"  # the edit decision list, in the project's edit/ folder
TRASH_DIR = ".trash"
TRASH_ENTRY = "entry.json"
RUN_CACHE_SIZE = 5000

T = TypeVar("T", bound=BaseModel)


class ProjectNotFound(FileNotFoundError):
    """No project folder with that slug (or no project.yaml in it)."""

    def __init__(self, slug: str):
        super().__init__(f"project {slug!r} not found")
        self.slug = slug


class ProjectBroken(Exception):
    """The folder exists but project.yaml cannot be read: a hand-editing mistake, or a newer file format."""

    def __init__(self, slug: str, error: str, path: Path):
        super().__init__(error)
        self.slug, self.error, self.path = slug, error, path


class EditBroken(Exception):
    """edit/edit.yaml cannot be read: a hand-editing mistake, or a newer file format."""

    def __init__(self, slug: str, error: str, path: Path):
        super().__init__(error)
        self.slug, self.error, self.path = slug, error, path


@dataclass
class TrashEntry:
    id: str
    kind: str  # project | shot | run
    slug: str  # the project it belonged to
    title: str
    original: str  # where `files` was before it was trashed
    created_at: datetime
    meta: dict
    path: Path  # the entry folder

    @property
    def files(self) -> Path:
        return self.path / "files"


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text or "project"


def safe_filename(name: str) -> str:
    stem, ext = os.path.splitext(Path(name).name)
    return (slugify(stem) or "file") + ext.lower()


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _stamp(path: Path) -> tuple:
    s = path.stat()
    return s.st_ino, s.st_mtime_ns, s.st_size


def file_stamp(path: Path) -> str:
    """A cheap fingerprint of a file (size and modification time), to tell whether the film changed since the
    edit was made. Empty when the file does not exist."""
    try:
        ino, mtime, size = _stamp(path)
    except OSError:
        return ""
    return f"{size:x}-{mtime:x}-{ino:x}"


def _ts(dt: datetime) -> datetime:
    """A timezone-aware datetime for comparisons (a hand-written file may hold a naive one)."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _yaml_error(exc: yaml.YAMLError) -> str:
    mark = getattr(exc, "problem_mark", None)
    where = f"line {mark.line + 1}: " if mark else ""
    return f"YAML syntax error, {where}{getattr(exc, 'problem', exc)}"


class Workspace:
    def __init__(self, root: Path):
        self.root = Path(root).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)
        self._run_cache: OrderedDict[Path, tuple[tuple, Run]] = OrderedDict()
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()

    # ----- paths -------------------------------------------------------------------------
    def project_dir(self, slug: str) -> Path:
        path = (self.root / slug).resolve()
        if path.parent != self.root.resolve() or slug == TRASH_DIR:
            raise ValueError(f"invalid project slug: {slug!r}")
        return path

    def assets_dir(self, slug: str) -> Path:
        return self.project_dir(slug) / "assets"

    def renders_dir(self, slug: str) -> Path:
        return self.project_dir(slug) / "renders"

    def exports_dir(self, slug: str) -> Path:
        return self.project_dir(slug) / "exports"

    def run_dir(self, slug: str, shot_id: str, run_id: str) -> Path:
        return self.renders_dir(slug) / shot_id / run_id

    def _lock(self, slug: str) -> threading.RLock:
        with self._locks_guard:
            return self._locks.setdefault(slug, threading.RLock())

    # ----- projects ----------------------------------------------------------------------
    def list_projects(self) -> list[Project]:
        """Projects that can be opened, most recently changed first. Broken ones are in `broken_projects()`."""
        projects = []
        for child in sorted(self.root.iterdir()):
            if child.name == TRASH_DIR or not (child / PROJECT_FILE).is_file():
                continue
            try:
                projects.append(self.load(child.name))
            except (ProjectNotFound, ProjectBroken):  # shown separately on the index page
                continue
        return sorted(projects, key=lambda p: (_ts(p.updated_at or p.created_at), p.name), reverse=True)

    def broken_projects(self) -> list[ProjectBroken]:
        """Project folders whose project.yaml cannot be read, with the reason."""
        broken = []
        for child in sorted(self.root.iterdir()):
            if child.name == TRASH_DIR or not (child / PROJECT_FILE).is_file():
                continue
            try:
                self.load(child.name)
            except ProjectBroken as exc:
                broken.append(exc)
        return broken

    def create_project(self, name: str, description: str = "") -> Project:
        base = slugify(name)
        slug, n = base, 2
        while (self.root / slug).exists():
            slug, n = f"{base}-{n}", n + 1
        project = Project(name=name, slug=slug, description=description)
        for sub in ("assets", "renders", "exports", "scenes"):
            (self.root / slug / sub).mkdir(parents=True, exist_ok=True)
        self.save(project)
        return project

    def load(self, slug: str) -> Project:
        path = self.project_dir(slug) / PROJECT_FILE
        if not path.is_file():
            raise ProjectNotFound(slug)
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ProjectBroken(slug, _yaml_error(exc), path) from exc
        if not isinstance(data, dict):
            raise ProjectBroken(slug, "the file must hold a mapping of fields (name:, shots:, ...)", path)
        data["slug"] = slug
        try:
            return Project.model_validate(data)
        except ValidationError as exc:
            details = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'file'}: "
                                f"{e['msg'].removeprefix('Value error, ')}" for e in exc.errors()[:5])
            raise ProjectBroken(slug, f"invalid value(s): {details}", path) from exc

    def save(self, project: Project) -> None:
        """Write project.yaml. Keys the app does not know (from a hand-edited file) are written back as they were."""
        directory = self.project_dir(project.slug)
        directory.mkdir(parents=True, exist_ok=True)
        project.updated_at = utcnow()
        data = project.model_dump(mode="json", exclude={"slug"})
        _atomic_write(directory / PROJECT_FILE, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    @contextmanager
    def edit(self, slug: str) -> Iterator[Project]:
        """Load a project, let the caller change it, then save it; other `edit` calls for it wait meanwhile.

        The lock is a plain thread lock: do not `await` inside the block.
        """
        with self._lock(slug):
            project = self.load(slug)
            yield project
            self.save(project)

    def delete(self, slug: str) -> None:
        """Erase a project for good (the UI moves it to the trash instead)."""
        shutil.rmtree(self.project_dir(slug))

    # ----- trash --------------------------------------------------------------------------
    def trash_dir(self, slug: str | None = None) -> Path:
        """Where deleted things of a project are kept (`None`: the bin for whole projects)."""
        return (self.root if slug is None else self.project_dir(slug)) / TRASH_DIR

    def trash(self, kind: str, slug: str, source: Path, title: str, meta: dict | None = None) -> TrashEntry:
        """Move the folder `source` into the trash bin with a note on where it came from."""
        base = self.trash_dir(None if kind == "project" else slug)
        base.mkdir(parents=True, exist_ok=True)
        stamp = utcnow().strftime("%Y%m%d-%H%M%S")
        path = base / f"{stamp}-{slugify(title) or 'item'}-{new_id()[:4]}"
        while path.exists():
            path = path.with_name(path.name[:-4] + new_id()[:4])
        path.mkdir()
        source = Path(source)
        if source.exists():
            shutil.move(str(source), str(path / "files"))
        else:
            (path / "files").mkdir()
        created_at = utcnow()
        entry = TrashEntry(id=path.name, kind=kind, slug=slug, title=title, original=str(source),
                           created_at=created_at, meta=dict(meta or {}), path=path)
        self._write_entry(entry)
        return entry

    def _write_entry(self, entry: TrashEntry) -> None:
        data = {"id": entry.id, "kind": entry.kind, "slug": entry.slug, "title": entry.title,
                "original": entry.original, "created_at": entry.created_at.isoformat(), "meta": entry.meta}
        (entry.path / TRASH_ENTRY).write_text(json.dumps(data, indent=1), encoding="utf-8")

    def list_trash(self, slug: str | None = None) -> list[TrashEntry]:
        entries = []
        for file in self.trash_dir(slug).glob(f"*/{TRASH_ENTRY}"):
            try:
                d = json.loads(file.read_text(encoding="utf-8"))
                entries.append(TrashEntry(id=d["id"], kind=d["kind"], slug=d["slug"], title=d["title"],
                                          original=d["original"], created_at=datetime.fromisoformat(d["created_at"]),
                                          meta=d.get("meta", {}), path=file.parent))
            except (ValueError, KeyError, TypeError):
                continue
        return sorted(entries, key=lambda e: e.created_at, reverse=True)

    def trash_entry(self, slug: str | None, entry_id: str) -> TrashEntry:
        if not re.fullmatch(r"[\w-]+", entry_id):
            raise ValueError("invalid trash entry")
        for entry in self.list_trash(slug):
            if entry.id == entry_id:
                return entry
        raise FileNotFoundError("that is no longer in the trash")

    def restore(self, slug: str | None, entry_id: str) -> TrashEntry:
        """Move a trashed folder back to where it came from. Returns the entry, with `original` possibly renamed."""
        entry = self.trash_entry(slug, entry_id)
        target = Path(entry.original)
        if target.exists():
            if entry.kind != "project":
                raise FileExistsError(f"{target} already exists")
            stem, n = target.name, 2
            while target.exists():  # a new project took the slug meanwhile
                target, n = target.with_name(f"{stem}-{n}"), n + 1
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(entry.files), str(target))
        shutil.rmtree(entry.path, ignore_errors=True)
        entry.original = str(target)
        return entry

    def purge(self, slug: str | None, entry_id: str) -> None:
        shutil.rmtree(self.trash_entry(slug, entry_id).path, ignore_errors=True)

    def empty_trash(self, slug: str | None = None) -> int:
        entries = self.list_trash(slug)
        for entry in entries:
            self.purge(slug, entry.id)
        return len(entries)

    def trash_shot(self, slug: str, shot_id: str) -> TrashEntry:
        """Take a shot out of the project and move its renders and scene code to the trash, so it can be put back."""
        with self.edit(slug) as project:
            index = project.shot_index(shot_id)
            shot = project.shots.pop(index)
            renders = self.renders_dir(slug) / shot.id
            renders.mkdir(parents=True, exist_ok=True)  # a shot that was never rendered still gets an entry
            entry = self.trash("shot", slug, renders, shot.title,
                               {"shot": shot.model_dump(mode="json"), "index": index})
            scenes = [p for p in self.scenes_dir(slug).glob(f"{shot.id}.*") if p.is_file()]
            if scenes:
                (entry.path / "scenes").mkdir()
                for path in scenes:
                    shutil.move(str(path), entry.path / "scenes" / path.name)
        return entry

    def restore_shot(self, slug: str, entry_id: str) -> tuple[TrashEntry, Shot]:
        """Put a trashed shot back into the project (at its old position) and restore its files."""
        entry = self.trash_entry(slug, entry_id)
        if entry.kind != "shot":
            raise ValueError("not a shot")
        shot = Shot.model_validate(entry.meta["shot"])
        with self.edit(slug) as project:
            if all(s.id != shot.id for s in project.shots):
                project.shots.insert(min(int(entry.meta.get("index", len(project.shots))), len(project.shots)), shot)
        scenes = entry.path / "scenes"
        if scenes.is_dir():
            self.scenes_dir(slug).mkdir(parents=True, exist_ok=True)
            for path in scenes.iterdir():
                shutil.move(str(path), self.scenes_dir(slug) / path.name)
        return self.restore(slug, entry.id), shot

    def trash_run(self, slug: str, shot_id: str, run_id: str, selected: bool) -> TrashEntry:
        run_dir = self.run_dir(slug, shot_id, run_id)
        run_dir.parent.mkdir(parents=True, exist_ok=True)
        return self.trash("run", slug, run_dir, run_id, {"shot_id": shot_id, "run_id": run_id, "selected": selected})

    def restore_run(self, slug: str, entry_id: str) -> TrashEntry:
        entry = self.trash_entry(slug, entry_id)
        if entry.kind != "run":
            raise ValueError("not a take")
        restored = self.restore(slug, entry.id)
        if entry.meta.get("selected"):
            with self.edit(slug) as project:
                shot = next((s for s in project.shots if s.id == entry.meta["shot_id"]), None)
                if shot is not None and shot.selected_run is None:
                    shot.selected_run = entry.meta["run_id"]
        return restored

    # ----- assets ------------------------------------------------------------------------
    def import_asset(self, slug: str, filename: str, data: BinaryIO | bytes) -> str:
        assets = self.assets_dir(slug)
        assets.mkdir(parents=True, exist_ok=True)
        name = safe_filename(filename)
        stem, ext = os.path.splitext(name)
        n = 2
        while (assets / name).exists():
            name, n = f"{stem}-{n}{ext}", n + 1
        with open(assets / name, "wb") as fh:
            if isinstance(data, bytes):
                fh.write(data)
            else:
                shutil.copyfileobj(data, fh)
        return name

    def asset_path(self, slug: str, name: str) -> Path:
        path = (self.assets_dir(slug) / name).resolve()
        if path.parent != self.assets_dir(slug).resolve():
            raise ValueError(f"invalid asset name: {name!r}")
        return path

    # ----- the edit decision list of the film -------------------------------------------
    def edit_dir(self, slug: str) -> Path:
        return self.project_dir(slug) / "edit"

    def edit_path(self, slug: str, *parts: str) -> Path:
        """A path inside the project's edit/ folder; the name may name a subfolder (`render`, `subs.ass`)."""
        base = self.edit_dir(slug).resolve()
        path = base.joinpath(*parts).resolve()
        if not path.is_relative_to(base) or path == base:
            raise ValueError(f"invalid edit file name: {'/'.join(parts)!r}")
        return path

    def edit_version(self, slug: str) -> str:
        """A short content hash of edit.yaml, so a form filled in from an older page is refused."""
        path = self.edit_dir(slug) / EDIT_FILE
        return content_version(path.read_bytes() if path.is_file() else b"")

    def load_edit(self, slug: str) -> EditDoc:
        """The EDL; a new one when the project has none yet."""
        path = self.edit_dir(slug) / EDIT_FILE
        if not path.is_file():
            return EditDoc()
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise EditBroken(slug, _yaml_error(exc), path) from exc
        if not isinstance(data, dict):
            raise EditBroken(slug, "the file must hold a mapping of fields (settings:, cuts:, cues:...)", path)
        try:
            return EditDoc.model_validate(data)
        except ValidationError as exc:
            details = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'file'}: "
                                f"{e['msg'].removeprefix('Value error, ')}" for e in exc.errors()[:5])
            raise EditBroken(slug, f"invalid value(s): {details}", path) from exc

    def save_edit(self, slug: str, doc: EditDoc) -> None:
        path = self.edit_dir(slug) / EDIT_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        doc.updated_at = utcnow()
        _atomic_write(path, yaml.safe_dump(doc.model_dump(mode="json"), sort_keys=False, allow_unicode=True))

    @contextmanager
    def editing(self, slug: str) -> Iterator[EditDoc]:
        """Load the EDL, let the caller change it, then save it. Shares the project's lock with `edit`, so a
        job's result cannot overwrite a change made in a form meanwhile. Do not `await` inside the block."""
        with self._lock(slug):
            doc = self.load_edit(slug)
            yield doc
            self.save_edit(slug, doc)

    def load_edit_json(self, slug: str, name: str, model: type[T]) -> T | None:
        path = self.edit_path(slug, name)
        if not path.is_file():
            return None
        return model.model_validate_json(path.read_text(encoding="utf-8"))

    def save_edit_json(self, slug: str, name: str, data: BaseModel) -> Path:
        path = self.edit_path(slug, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, data.model_dump_json(indent=1))
        return path

    def exports_file(self, slug: str, name: str) -> Path:
        """A file in the project's exports/ folder (the films and their subtitle sidecars)."""
        base = self.exports_dir(slug).resolve()
        path = (base / name).resolve()
        if path.parent != base:
            raise ValueError(f"invalid export file name: {name!r}")
        return path

    # ----- scene code (code-driven engines) ---------------------------------------------
    def scenes_dir(self, slug: str) -> Path:
        return self.project_dir(slug) / "scenes"

    def scene_path(self, slug: str, shot: Shot, engine: Engine | None = None) -> Path:
        engine = engine or shot.engine
        if not engine.is_code:
            raise ValueError(f"engine {engine} has no scene code")
        return self.scenes_dir(slug) / f"{shot.id}{engine.code_ext}"

    def read_scene(self, slug: str, shot: Shot, engine: Engine | None = None) -> str:
        path = self.scene_path(slug, shot, engine)
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def write_scene(self, slug: str, shot: Shot, code: str, engine: Engine | None = None) -> Path:
        path = self.scene_path(slug, shot, engine)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, code.rstrip() + "\n" if code.strip() else "")
        return path

    def scene_version(self, slug: str, shot: Shot, engine: Engine | None = None) -> str:
        """A short content hash of the scene code, used to detect edits made since a page was loaded."""
        path = self.scene_path(slug, shot, engine)
        return content_version(path.read_bytes() if path.is_file() else b"")

    def delete_scenes(self, slug: str, shot_id: str) -> None:
        for path in self.scenes_dir(slug).glob(f"{shot_id}.*"):
            path.unlink(missing_ok=True)

    def copy_scenes(self, slug: str, src_id: str, dst_id: str) -> None:
        for path in self.scenes_dir(slug).glob(f"{src_id}.*"):
            shutil.copyfile(path, path.with_name(dst_id + path.suffix))

    # ----- runs --------------------------------------------------------------------------
    def _read_run(self, path: Path) -> Run:
        """Parse a task.json, reusing the previous parse while the file is unchanged."""
        try:
            stamp = _stamp(path)
        except OSError:
            raise FileNotFoundError(path) from None
        hit = self._run_cache.get(path)
        if hit is not None and hit[0] == stamp:
            self._run_cache.move_to_end(path)
            return hit[1]
        run = Run.model_validate(json.loads(path.read_text(encoding="utf-8")))
        self._run_cache[path] = (stamp, run)
        self._run_cache.move_to_end(path)
        while len(self._run_cache) > RUN_CACHE_SIZE:
            self._run_cache.popitem(last=False)
        return run

    def save_run(self, slug: str, run: Run) -> None:
        directory = self.run_dir(slug, run.shot_id, run.id)
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write(directory / "task.json", run.model_dump_json(indent=2))

    def load_run(self, slug: str, shot_id: str, run_id: str) -> Run:
        path = self.run_dir(slug, shot_id, run_id) / "task.json"
        return self._read_run(path)

    def list_runs(self, slug: str, shot_id: str) -> list[Run]:
        directory = self.renders_dir(slug) / shot_id
        if not directory.is_dir():
            return []
        runs = [self._read_run(child / "task.json") for child in directory.iterdir()
                if (child / "task.json").is_file()]
        return sorted(runs, key=lambda r: r.created_at, reverse=True)

    def iter_all_runs(self) -> Iterator[tuple[str, Run]]:
        for child in self.root.iterdir():
            renders = child / "renders"
            if child.name == TRASH_DIR or not (child / PROJECT_FILE).is_file() or not renders.is_dir():
                continue
            for task_file in renders.glob("*/*/task.json"):
                try:
                    yield child.name, self._read_run(task_file)
                except Exception:  # noqa: BLE001 - a run with a damaged task.json must not stop the others
                    continue

    def run_file(self, slug: str, shot_id: str, run_id: str, name: str) -> Path:
        path = (self.run_dir(slug, shot_id, run_id) / name).resolve()
        if path.parent != self.run_dir(slug, shot_id, run_id).resolve():
            raise ValueError("invalid file name")
        return path


def content_version(data: bytes) -> str:
    """A short content hash, used to detect changes made since a page was loaded (scene code, forms)."""
    return hashlib.sha1(data).hexdigest()[:12]
