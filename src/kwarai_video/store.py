"""Project storage: every project is a folder holding a human-editable project.yaml."""

from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from pathlib import Path
from typing import BinaryIO, Iterator

import yaml

from .models import Engine, Project, Run, Shot

PROJECT_FILE = "project.yaml"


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


class Workspace:
    def __init__(self, root: Path):
        self.root = Path(root).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)

    # ----- paths -------------------------------------------------------------------------
    def project_dir(self, slug: str) -> Path:
        path = (self.root / slug).resolve()
        if path.parent != self.root.resolve():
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

    # ----- projects ----------------------------------------------------------------------
    def list_projects(self) -> list[Project]:
        projects = []
        for child in sorted(self.root.iterdir()):
            if (child / PROJECT_FILE).is_file():
                try:
                    projects.append(self.load(child.name))
                except Exception:  # noqa: BLE001 - skip broken project files in listings
                    continue
        return sorted(projects, key=lambda p: p.created_at, reverse=True)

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
        data = yaml.safe_load((self.project_dir(slug) / PROJECT_FILE).read_text(encoding="utf-8")) or {}
        data["slug"] = slug
        return Project.model_validate(data)

    def save(self, project: Project) -> None:
        directory = self.project_dir(project.slug)
        directory.mkdir(parents=True, exist_ok=True)
        data = project.model_dump(mode="json", exclude={"slug"})
        _atomic_write(directory / PROJECT_FILE, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    def delete(self, slug: str) -> None:
        shutil.rmtree(self.project_dir(slug))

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
        import hashlib

        path = self.scene_path(slug, shot, engine)
        data = path.read_bytes() if path.is_file() else b""
        return hashlib.sha1(data).hexdigest()[:12]

    def delete_scenes(self, slug: str, shot_id: str) -> None:
        for path in self.scenes_dir(slug).glob(f"{shot_id}.*"):
            path.unlink(missing_ok=True)

    def copy_scenes(self, slug: str, src_id: str, dst_id: str) -> None:
        for path in self.scenes_dir(slug).glob(f"{src_id}.*"):
            shutil.copyfile(path, path.with_name(dst_id + path.suffix))

    # ----- runs --------------------------------------------------------------------------
    def save_run(self, slug: str, run: Run) -> None:
        directory = self.run_dir(slug, run.shot_id, run.id)
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write(directory / "task.json", run.model_dump_json(indent=2))

    def load_run(self, slug: str, shot_id: str, run_id: str) -> Run:
        path = self.run_dir(slug, shot_id, run_id) / "task.json"
        return Run.model_validate(json.loads(path.read_text(encoding="utf-8")))

    def list_runs(self, slug: str, shot_id: str) -> list[Run]:
        directory = self.renders_dir(slug) / shot_id
        if not directory.is_dir():
            return []
        runs = []
        for child in directory.iterdir():
            if (child / "task.json").is_file():
                runs.append(Run.model_validate(json.loads((child / "task.json").read_text(encoding="utf-8"))))
        return sorted(runs, key=lambda r: r.created_at, reverse=True)

    def iter_all_runs(self) -> Iterator[tuple[str, Run]]:
        for child in self.root.iterdir():
            renders = child / "renders"
            if not (child / PROJECT_FILE).is_file() or not renders.is_dir():
                continue
            for task_file in renders.glob("*/*/task.json"):
                try:
                    yield child.name, Run.model_validate(json.loads(task_file.read_text(encoding="utf-8")))
                except Exception:  # noqa: BLE001
                    continue

    def run_file(self, slug: str, shot_id: str, run_id: str, name: str) -> Path:
        path = (self.run_dir(slug, shot_id, run_id) / name).resolve()
        if path.parent != self.run_dir(slug, shot_id, run_id).resolve():
            raise ValueError("invalid file name")
        return path
