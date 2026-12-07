"""Runs the existing transcribe.ps1 pipeline (Whisper -> speaker labels -> docx -> notes)
one file at a time from a queue, streaming its output to a log callback.

transcribe.ps1 / md-to-docx.py are shared with the installer project
(meetings-transcriber-installer/resources) and are bundled into the exe by build.ps1.
Requires on PATH: python (+ openai-whisper, python-docx), ffmpeg; `claude` is optional.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

MEDIA_EXTS = (".mp4", ".mkv", ".m4a", ".mp3", ".wav", ".flac", ".ogg")
MODELS = ("tiny", "base", "small", "medium", "large-v3", "turbo")
CREATE_NO_WINDOW = 0x08000000


def resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "resources"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent / "meetings-transcriber-installer" / "resources"


def is_media(p: Path) -> bool:
    return p.is_file() and p.suffix.lower() in MEDIA_EXTS


def media_in(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if is_media(p))


def have_claude() -> bool:
    return shutil.which("claude") is not None


def needs_work(p: Path, stages: dict) -> bool:
    """True if any output this run would produce is still missing."""
    stem, d = p.stem, p.parent
    if not (d / f"{stem}.transcript.md").exists():
        return True
    claude = have_claude()
    if stages.get("format") and claude and not (d / f"{stem}.transcript.formatted.md").exists():
        return True
    if stages.get("docx") and not (d / f"{stem}.transcript.docx").exists():
        return True
    if stages.get("notes") and claude and not (d / f"{stem}.notes.md").exists():
        return True
    # notes exist but the Project-notes import file hasn't been written yet
    if (d / f"{stem}.notes.md").exists() and not (d / f"{stem}.note.json").exists():
        return True
    return False


# ------------------------------------------------- Project-notes import file
_NO_OWNER = re.compile(r"^(unknown|tbd|n/?a|none|unassigned|not specified|owner unknown|\?|-|–|—)$", re.I)
_SPLIT = re.compile(r"\s+[-–—]\s+")
_DATE_FORMATS = ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y", "%m/%d/%Y", "%m/%d/%y")
_DATE_NOYEAR = ("%b %d", "%B %d")


def _iso_due(text: str, meeting_date: str) -> str:
    t = re.sub(r"(?i)^(by|due|on)\s+", "", text.strip().rstrip("."))
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    for fmt in _DATE_NOYEAR:
        try:
            d = datetime.strptime(t, fmt)
            return d.replace(year=int(meeting_date[:4])).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def _looks_like_date(text: str) -> bool:
    return bool(re.search(r"\d{4}-\d\d-\d\d|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|\d{1,2}/\d{1,2}|\b(due|by|eow|eod|next week)\b", text, re.I))


def _plain(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("**", "").replace("__", "").replace("`", "")).strip()


def build_note(notes_path: Path) -> dict:
    """Turn <stem>.notes.md (Claude's meeting notes) into the dict the Project-notes
    page imports (format "meeting-note/1"). No Claude call; pure parsing."""
    stem = notes_path.name[: -len(".notes.md")] if notes_path.name.endswith(".notes.md") else notes_path.stem
    lines = notes_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    title, date_raw = "", ""
    sections: list[tuple[str, list[str]]] = []
    for line in lines:
        s = line.strip()
        if not sections and not title and re.match(r"^#\s+\S", s):
            title = _plain(s.lstrip("#"))
            continue
        m = re.match(r"^\*\*Date:\*\*\s*(.+)$", s)
        if m and not sections:
            date_raw = m.group(1)
            continue
        m = re.match(r"^##\s+(.*)$", s) or re.match(r"^\*\*([^*]+?)\*\*:?$", s)  # "## Head" or a bold-only line
        if m:
            sections.append((_plain(m.group(1)), []))
            continue
        if s == "---":
            if sections:
                sections.append(("Notes", []))  # trailing remarks after a rule; replaced if a bold heading follows
            continue
        if sections:
            sections[-1][1].append(line.rstrip())
    # a rule immediately followed by a bold heading leaves an empty "Notes" section behind
    sections = [(h, c) for h, c in sections if h != "Notes" or any(x.strip() for x in c)]

    m = re.match(r"^(\d{4}-\d\d-\d\d)", stem) or re.search(r"(\d{4}-\d\d-\d\d)", date_raw)
    date = m.group(1) if m else datetime.fromtimestamp(notes_path.stat().st_mtime).strftime("%Y-%m-%d")

    attendees: list[str] = []
    actions: list[dict] = []
    body_parts: list[str] = []
    for head, content in sections:
        key = head.lower()
        if key.startswith("attendee"):
            bullets = [re.sub(r"^\s*[-*]\s+", "", c) for c in content if re.match(r"^\s*[-*]\s+", c)]
            if not bullets:
                prose = " ".join(c.strip() for c in content if c.strip())
                prose = re.sub(r"\(.*?best guess.*?\)", "", prose, flags=re.I)
                bullets = [p for p in re.split(r"[;,]", prose) if p.strip()]
            names = []
            for b in bullets:
                b = _plain(b)
                if re.search(r"not present|mentioned but|unidentified|possibly not|not an attendee", b, re.I):
                    continue
                names.append(b.split(":")[0].strip()[:80] if ":" in b[:40] else b[:80])
            attendees = [n for n in names if n][:60]
        elif key.startswith("action item"):
            for c in content:
                m = re.match(r"^\s*[-*]\s+(?:\[([ xX])\]\s+)?(.*)$", c)
                if not m or not m.group(2).strip():
                    continue
                done = (m.group(1) or " ") != " "
                rest = m.group(2).strip()
                om = re.match(r"^\*\*(.+?):?\*\*:?\s*(.*)$", rest)  # "- **Owner:** task"
                if om and om.group(2):
                    owner, task_txt = _plain(om.group(1)).rstrip(":"), om.group(2)
                    parts = [_plain(p) for p in _SPLIT.split(task_txt)]
                    task, due_txt = parts[0], ""
                    if len(parts) >= 2 and _looks_like_date(parts[-1]):
                        task, due_txt = " - ".join(parts[:-1]), parts[-1]
                    else:
                        task = _plain(task_txt)
                else:  # "- [ ] task - owner - due"
                    parts = [_plain(p) for p in _SPLIT.split(rest)]
                    task, owner, due_txt = parts[0], "", ""
                    if len(parts) >= 3:
                        task, owner, due_txt = " - ".join(parts[:-2]), parts[-2], parts[-1]
                    elif len(parts) == 2:
                        if _looks_like_date(parts[1]):
                            due_txt = parts[1]
                        else:
                            owner = parts[1]
                if _NO_OWNER.match(owner):
                    owner = ""
                if _NO_OWNER.match(due_txt):
                    due_txt = ""
                due = _iso_due(due_txt, date) if due_txt else ""
                if due_txt and not due:
                    task = f"{task} (due: {due_txt})"
                if task:
                    actions.append({"task": task[:300], "owner": owner[:80], "due": due, "done": done})
        else:
            text = "\n".join(content).strip()
            if text:
                body_parts.append(f"## {head}\n\n{text}")
    return {
        "format": "meeting-note/1",
        "title": (title or stem)[:160],
        "date": date,
        "type": "Meeting",
        "project": "",
        "tags": [],
        "attendees": attendees,
        "body": "\n\n".join(body_parts)[:100000],
        "actions": actions[:50],
        "source": stem,
    }


def export_note_json(media: Path) -> Path | None:
    """Write <stem>.note.json next to the media file if its notes exist. Returns the path."""
    notes = media.parent / f"{media.stem}.notes.md"
    if not notes.exists():
        return None
    out = media.parent / f"{media.stem}.note.json"
    if out.exists() and out.stat().st_mtime >= notes.stat().st_mtime:
        return out
    out.write_text(json.dumps(build_note(notes), indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def environment_report() -> list[str]:
    msgs = []
    if not shutil.which("python"):
        msgs.append("WARNING: python not found on PATH - transcription will fail.")
    if not shutil.which("ffmpeg"):
        msgs.append("WARNING: ffmpeg not found on PATH - Whisper needs it to read audio.")
    if not have_claude():
        msgs.append("Note: `claude` CLI not found - speaker labels and meeting notes will be skipped.")
    if not (resource_dir() / "transcribe.ps1").exists():
        msgs.append(f"WARNING: transcribe.ps1 missing at {resource_dir()}")
    return msgs


class Runner:
    def __init__(self, log: Callable[[str], None], on_state: Callable[[str | None, int], None]):
        self.log = log
        self.on_state = on_state          # (current file name or None, queued count)
        self.q: "queue.Queue[tuple[Path, str, dict]]" = queue.Queue()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.proc: subprocess.Popen | None = None
        self.current: str | None = None
        self._cancel = False

    @property
    def busy(self) -> bool:
        with self.lock:
            return self.thread is not None and self.thread.is_alive()

    def add(self, paths: list[Path], model: str, stages: dict) -> None:
        for p in paths:
            self.q.put((p, model, dict(stages)))
        with self.lock:
            self._cancel = False
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
        self.on_state(self.current, self.q.qsize())

    def cancel(self) -> None:
        with self.lock:
            self._cancel = True
            while True:
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    break
            proc = self.proc
        if proc and proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)

    def _run(self) -> None:
        while True:
            try:
                path, model, stages = self.q.get_nowait()
            except queue.Empty:
                break
            self.current = path.name
            self.on_state(self.current, self.q.qsize())
            self._one(path, model, stages)
        self.current = None
        self.on_state(None, 0)

    def _one(self, path: Path, model: str, stages: dict) -> None:
        script = resource_dir() / "transcribe.ps1"
        cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
               "-Path", str(path), "-Model", model, "-Language", "en"]
        if not stages.get("format"):
            cmd.append("-SkipFormat")
        if not stages.get("docx"):
            cmd.append("-SkipDocx")
        if not stages.get("notes"):
            cmd.append("-SkipNotes")
        self.log(f"=== {path.name}  (model={model}) ===")
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        try:
            self.proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", env=env, creationflags=CREATE_NO_WINDOW)
            assert self.proc.stdout is not None
            for line in self.proc.stdout:
                line = line.rstrip()
                if line:
                    self.log(line)
            rc = self.proc.wait()
        except Exception as e:  # noqa: BLE001
            self.log(f"ERROR starting transcriber: {e}")
            return
        finally:
            self.proc = None
        if self._cancel:
            self.log(f"Cancelled: {path.name}")
        elif rc == 0:
            try:
                nj = export_note_json(path)
                if nj:
                    self.log(f"Wrote: {nj}")
            except Exception as e:  # noqa: BLE001
                self.log(f"Could not write the notes-page import file: {e}")
            self.log(f"Done: {path.name}")
        else:
            self.log(f"FAILED (exit code {rc}): {path.name}")
