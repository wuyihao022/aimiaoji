#!/usr/bin/env python3
"""
Monitor Win11 Live Captions log files and generate Markdown study notes with Ollama.

Pipeline:
1) Tail subtitle lines from LiveCaptionsLogger output directory.
2) Collapse noisy incremental subtitle updates.
3) Persist cleaned transcript to Markdown.
4) Periodically call local Ollama model to summarize into study notes (Markdown).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import requests


TIME_PATTERNS = [
    re.compile(r"^\[(\d{1,2}:\d{2}:\d{2})\]\s*(.+)$"),
    re.compile(r"^\[(\d{1,2}:\d{2})\]\s*(.+)$"),
    re.compile(r"^(\d{1,2}:\d{2}:\d{2})\s*[-:]\s*(.+)$"),
    re.compile(r"^(\d{1,2}:\d{2})\s*[-:]\s*(.+)$"),
]


@dataclass
class CaptionEntry:
    timestamp: str
    text: str
    seen_at: datetime


@dataclass
class AppConfig:
    source_type: str
    source_window_class: str
    log_dir: Path
    glob_pattern: str
    poll_seconds: float
    start_from_end: bool
    ollama_base_url: str
    ollama_model: str
    ollama_timeout_seconds: int
    ollama_disable_thinking: bool
    ollama_max_output_tokens: int
    interval_minutes: float
    min_chars_per_summary: int
    max_chars_per_summary: int
    max_lines_per_summary: int
    summary_retry_backoff_seconds: int
    output_root: Path
    obsidian_vault: Optional[Path]
    note_prefix: str
    transcript_subdir: str
    notes_subdir: str
    stable_seconds: float
    extension_gap_seconds: float


DEFAULT_CONFIG: dict[str, Any] = {
    "source": {
        "type": "live_captions_ui",
        "window_class": "LiveCaptionsDesktopWindow",
    },
    "log_dir": "~/Documents/LiveCaptions",
    "glob_pattern": "*.log",
    "poll_seconds": 1.0,
    "start_from_end": True,
    "ollama": {
        "base_url": "http://127.0.0.1:11434",
        "model": "qwen2.5:7b",
        "timeout_seconds": 300,
        "disable_thinking": True,
        "max_output_tokens": 320,
    },
    "summary": {
        "interval_minutes": 1.0,
        "min_chars_per_summary": 120,
        "max_chars_per_summary": 900,
        "max_lines_per_summary": 12,
        "retry_backoff_seconds": 20,
    },
    "output": {
        "root_dir": "./output",
        "obsidian_vault": "",
        "note_prefix": "学习笔记",
        "transcript_subdir": "transcripts",
        "notes_subdir": "notes",
    },
    "caption_cleanup": {
        "stable_seconds": 1.6,
        "extension_gap_seconds": 6.0,
    },
}


def normalize_text(text: str) -> str:
    lowered = text.lower()
    lowered = re.sub(r"\s+", " ", lowered)
    lowered = re.sub(r"[^\w\u4e00-\u9fff ]+", "", lowered)
    return lowered.strip()


def normalize_for_extension(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def safe_filename_component(name: str, fallback: str = "notes") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip()
    return cleaned or fallback


def parse_caption_line(raw_line: str, fallback_dt: datetime) -> Optional[CaptionEntry]:
    raw_line = raw_line.strip()
    if not raw_line:
        return None

    for pattern in TIME_PATTERNS:
        match = pattern.match(raw_line)
        if not match:
            continue
        ts_text = match.group(1)
        text = match.group(2).strip()
        if not text:
            return None
        if len(ts_text) == 5:
            ts_text = f"{ts_text}:00"
        return CaptionEntry(timestamp=ts_text, text=text, seen_at=fallback_dt)

    return CaptionEntry(
        timestamp=fallback_dt.strftime("%H:%M:%S"),
        text=raw_line,
        seen_at=fallback_dt,
    )


class LiveCaptionsTailer:
    def __init__(
        self,
        log_dir: Path,
        glob_pattern: str,
        poll_seconds: float = 1.0,
        start_from_end: bool = True,
    ) -> None:
        self.log_dir = log_dir
        self.glob_pattern = glob_pattern
        self.poll_seconds = poll_seconds
        self.start_from_end = start_from_end
        self.current_file: Optional[Path] = None
        self.current_fp = None
        self.opened_once = False

    def _find_latest_log(self) -> Optional[Path]:
        if not self.log_dir.exists():
            return None
        files = [p for p in self.log_dir.glob(self.glob_pattern) if p.is_file()]
        if not files:
            for fallback_glob in ("*.log", "*.txt"):
                files.extend([p for p in self.log_dir.glob(fallback_glob) if p.is_file()])
        if not files:
            return None
        files.sort(key=lambda p: p.stat().st_mtime)
        return files[-1]

    def latest_log_file(self) -> Optional[Path]:
        return self._find_latest_log()

    def _switch_file_if_needed(self) -> None:
        latest = self._find_latest_log()
        if latest is None:
            return
        if self.current_file == latest and self.current_fp:
            current_pos = self.current_fp.tell()
            current_size = latest.stat().st_size
            if current_size < current_pos:
                self.current_fp.seek(0)
            return
        if self.current_fp:
            self.current_fp.close()
        self.current_file = latest
        self.current_fp = latest.open("r", encoding="utf-8", errors="ignore")
        if self.start_from_end and not self.opened_once:
            self.current_fp.seek(0, 2)
        self.opened_once = True

    def poll_lines(self) -> list[str]:
        self._switch_file_if_needed()
        if not self.current_fp:
            time.sleep(self.poll_seconds)
            return []

        lines: list[str] = []
        while True:
            line = self.current_fp.readline()
            if not line:
                break
            line = line.rstrip("\r\n")
            if line.strip():
                lines.append(line)
        if not lines:
            time.sleep(self.poll_seconds)
        return lines


class LiveCaptionsUISource:
    """
    Read current text directly from Win11 Live Captions UIA tree.
    This avoids OCR logger dependencies and works well for zh/en mixed captions.
    """

    def __init__(self, poll_seconds: float, window_class: str) -> None:
        self.poll_seconds = poll_seconds
        self.window_class = window_class
        self._auto = None
        self._import_error: Optional[str] = None
        self._window_found = False
        self._last_text = ""
        self._last_error: Optional[str] = None
        self._load_uiautomation()

    def _load_uiautomation(self) -> None:
        try:
            import uiautomation as auto  # type: ignore
        except Exception as exc:  # noqa: BLE001
            self._import_error = str(exc)
            self._auto = None
            return
        self._auto = auto

    def _extract_caption_text(self, root: Any) -> str:
        queue = [root]
        best = ""
        visited = 0
        max_nodes = 300

        while queue and visited < max_nodes:
            node = queue.pop(0)
            visited += 1
            try:
                children = node.GetChildren()
            except Exception:  # noqa: BLE001
                continue

            for child in children:
                queue.append(child)
                try:
                    control_type = getattr(child, "ControlTypeName", "")
                    name = (getattr(child, "Name", "") or "").strip()
                except Exception:  # noqa: BLE001
                    continue
                if control_type == "TextControl" and name and len(name) > len(best):
                    best = name

        return best

    def status_message(self) -> str:
        if self._import_error:
            return (
                "[WARN] Python package 'uiautomation' is missing. "
                "Run: pip install uiautomation"
            )
        if self._last_error:
            return f"[WARN] Live Captions UI read failed: {self._last_error}"
        if not self._window_found:
            return (
                "[WARN] Live Captions window not found. "
                "Open Win11 Live Captions first (shortcut: Win + Ctrl + L)."
            )
        return ""

    def poll_lines(self) -> list[str]:
        if self._import_error or self._auto is None:
            time.sleep(self.poll_seconds)
            return []

        try:
            window = self._auto.WindowControl(ClassName=self.window_class)
            if not window.Exists(0.3, 0.1):
                self._window_found = False
                self._last_error = None
                time.sleep(self.poll_seconds)
                return []

            self._window_found = True
            self._last_error = None
            text = self._extract_caption_text(window).replace("\r", " ").strip()
            if not text or text == self._last_text:
                time.sleep(self.poll_seconds)
                return []

            self._last_text = text
            return [text]
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            time.sleep(self.poll_seconds)
            return []


class CaptionCollapser:
    """
    Live captions often produce incremental text updates:
    "hello" -> "hello world" -> "hello world today".
    Keep only stable phrases to avoid transcript noise.
    """

    def __init__(self, stable_seconds: float, extension_gap_seconds: float) -> None:
        self.stable_seconds = stable_seconds
        self.extension_gap_seconds = extension_gap_seconds
        self.active: Optional[CaptionEntry] = None
        self.last_emitted_norm: str = ""

    def _can_merge_extension(self, old_text: str, new_text: str, delta_seconds: float) -> bool:
        if delta_seconds > self.extension_gap_seconds:
            return False
        old_norm = normalize_for_extension(old_text)
        new_norm = normalize_for_extension(new_text)
        if not old_norm or not new_norm:
            return False
        if old_norm == new_norm:
            return True
        return new_norm.startswith(old_norm) and len(new_norm) > len(old_norm)

    def _emit_active(self) -> list[CaptionEntry]:
        if not self.active:
            return []
        emitted = self.active
        self.active = None
        norm = normalize_text(emitted.text)
        if norm and norm != self.last_emitted_norm:
            self.last_emitted_norm = norm
            return [emitted]
        return []

    def feed(self, incoming: CaptionEntry) -> list[CaptionEntry]:
        if not self.active:
            self.active = incoming
            return []

        delta_seconds = (incoming.seen_at - self.active.seen_at).total_seconds()
        if self._can_merge_extension(self.active.text, incoming.text, delta_seconds):
            self.active = incoming
            return []

        active_norm = normalize_for_extension(self.active.text)
        incoming_norm = normalize_for_extension(incoming.text)
        if active_norm.startswith(incoming_norm):
            return []

        emitted = self._emit_active()
        self.active = incoming
        return emitted

    def flush_stable(self, now: datetime) -> list[CaptionEntry]:
        if not self.active:
            return []
        if (now - self.active.seen_at).total_seconds() >= self.stable_seconds:
            return self._emit_active()
        return []

    def flush_all(self) -> list[CaptionEntry]:
        return self._emit_active()


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout_seconds: int,
        disable_thinking: bool = True,
        max_output_tokens: int = 320,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.disable_thinking = disable_thinking
        self.max_output_tokens = max_output_tokens

    def summarize_transcript(self, transcript_text: str) -> str:
        prompt = (
            "你是课堂笔记助手。\n"
            "请把以下转写内容整理为“学生上课记录知识点”的中文 Markdown。\n"
            "要求:\n"
            "- 只记录知识点，不输出主题/复习题/额外模板。\n"
            "- 只基于转写内容，不补充未出现的信息。\n"
            "- 去掉口头语、重复句、噪声词。\n"
            "- 保留关键术语原文（如 USB Type-C, D+, D-, VBUS, 3.3V, UART）。\n\n"
            "输出格式:\n"
            "### 知识点笔记\n"
            "- 知识点 1\n"
            "- 知识点 2\n"
            "- 知识点 3\n\n"
            f"转写内容:\n{transcript_text}"
        )
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.2,
                "num_predict": self.max_output_tokens,
            },
        }
        return self._generate_text(payload)

    def rewrite_note(self, selected_note_text: str, instruction: str) -> str:
        prompt = (
            "你是课堂笔记润色助手。\n"
            "请根据用户要求改写“选中的笔记片段”，输出更清晰的知识点。\n"
            "要求:\n"
            "- 只输出改写后的 Markdown 内容，不要解释。\n"
            "- 保留核心事实，不添加原文没有的事实。\n"
            "- 保持知识点风格，优先使用简洁条目。\n\n"
            f"用户要求:\n{instruction.strip()}\n\n"
            f"选中的笔记片段:\n{selected_note_text.strip()}\n"
        )
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.2,
                "num_predict": self.max_output_tokens,
            },
        }
        return self._generate_text(payload)

    def _generate_text(self, payload: dict[str, Any]) -> str:
        if self.disable_thinking:
            payload["think"] = False
        response = requests.post(
            f"{self.base_url}/api/generate",
            json=payload,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        answer = data.get("response", "").strip()
        if not answer:
            raise RuntimeError("Ollama returned empty summary text.")
        return answer


class MarkdownStore:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.root_dir = config.output_root
        self.transcript_dir = self.root_dir / config.transcript_subdir
        self.notes_dir = self.root_dir / config.notes_subdir
        self.transcript_dir.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)

    def _active_note_root(self) -> Path:
        if self.config.obsidian_vault:
            self.config.obsidian_vault.mkdir(parents=True, exist_ok=True)
            return self.config.obsidian_vault
        return self.notes_dir

    def transcript_path(self, day: datetime) -> Path:
        return self.transcript_dir / f"{day.strftime('%Y-%m-%d')}_captions.md"

    def note_path(self, day: datetime) -> Path:
        safe_prefix = safe_filename_component(self.config.note_prefix, fallback="study_notes")
        return self._active_note_root() / f"{day.strftime('%Y-%m-%d')}_{safe_prefix}.md"

    def append_transcript(self, entries: list[CaptionEntry]) -> None:
        if not entries:
            return
        day = entries[-1].seen_at
        path = self.transcript_path(day)
        is_new = not path.exists()
        with path.open("a", encoding="utf-8") as fp:
            if is_new:
                fp.write(f"# Captions {day.strftime('%Y-%m-%d')}\n\n")
            for entry in entries:
                fp.write(f"- [{entry.timestamp}] {entry.text}\n")

    def ensure_note_file(self, now: datetime) -> Path:
        path = self.note_path(now)
        if path.exists():
            return path
        with path.open("w", encoding="utf-8") as fp:
            fp.write("---\n")
            fp.write(f"title: {self.config.note_prefix} {now.strftime('%Y-%m-%d')}\n")
            fp.write(f"created: {now.strftime('%Y-%m-%d %H:%M:%S')}\n")
            fp.write("tags: [study, auto-note, live-captions]\n")
            fp.write("source: win11-live-captions\n")
            fp.write("---\n\n")
            fp.write(f"# {self.config.note_prefix} ({now.strftime('%Y-%m-%d')})\n\n")
            fp.write("> Auto-generated from Win11 live captions and Ollama.\n\n")
        return path

    def append_summary(
        self,
        now: datetime,
        start_ts: str,
        end_ts: str,
        source_line_count: int,
        summary_md: str,
    ) -> Path:
        note = self.ensure_note_file(now)
        with note.open("a", encoding="utf-8") as fp:
            fp.write(f"## {start_ts} - {end_ts}\n\n")
            fp.write(f"_Source lines: {source_line_count}_\n\n")
            fp.write(summary_md.strip())
            fp.write("\n\n")
        return note


def load_config(config_path: Path) -> AppConfig:
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fp:
            user_cfg = json.load(fp)
        deep_merge(merged, user_cfg)

    out = merged["output"]
    caption_cleanup = merged["caption_cleanup"]
    ollama = merged["ollama"]
    summary = merged["summary"]
    source = merged["source"]

    obsidian_raw = out.get("obsidian_vault", "")
    obsidian_vault = Path(obsidian_raw).expanduser().resolve() if obsidian_raw else None

    return AppConfig(
        source_type=str(source["type"]),
        source_window_class=str(source.get("window_class", "LiveCaptionsDesktopWindow")),
        log_dir=Path(merged["log_dir"]).expanduser().resolve(),
        glob_pattern=str(merged["glob_pattern"]),
        poll_seconds=float(merged["poll_seconds"]),
        start_from_end=bool(merged["start_from_end"]),
        ollama_base_url=str(ollama["base_url"]),
        ollama_model=str(ollama["model"]),
        ollama_timeout_seconds=int(ollama["timeout_seconds"]),
        ollama_disable_thinking=bool(ollama.get("disable_thinking", True)),
        ollama_max_output_tokens=int(ollama.get("max_output_tokens", 320)),
        interval_minutes=float(summary["interval_minutes"]),
        min_chars_per_summary=int(summary["min_chars_per_summary"]),
        max_chars_per_summary=int(summary.get("max_chars_per_summary", 900)),
        max_lines_per_summary=int(summary.get("max_lines_per_summary", 12)),
        summary_retry_backoff_seconds=int(summary.get("retry_backoff_seconds", 20)),
        output_root=Path(out["root_dir"]).expanduser().resolve(),
        obsidian_vault=obsidian_vault,
        note_prefix=str(out["note_prefix"]),
        transcript_subdir=str(out["transcript_subdir"]),
        notes_subdir=str(out["notes_subdir"]),
        stable_seconds=float(caption_cleanup["stable_seconds"]),
        extension_gap_seconds=float(caption_cleanup["extension_gap_seconds"]),
    )


def deep_merge(base: dict[str, Any], incoming: dict[str, Any]) -> None:
    for key, value in incoming.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            deep_merge(base[key], value)
        else:
            base[key] = value


def build_transcript_chunk(entries: list[CaptionEntry]) -> str:
    return "\n".join(f"[{entry.timestamp}] {entry.text}" for entry in entries)


def build_summary_batch(
    pending: list[CaptionEntry],
    max_chars: int,
    max_lines: int,
) -> list[CaptionEntry]:
    if not pending:
        return []

    capped_chars = max(1, max_chars)
    capped_lines = max(1, max_lines)
    batch: list[CaptionEntry] = []
    chars = 0

    for entry in pending:
        next_chars = chars + len(entry.text)
        if batch and (len(batch) >= capped_lines or next_chars > capped_chars):
            break
        batch.append(entry)
        chars = next_chars
        if len(batch) >= capped_lines or chars >= capped_chars:
            break

    if not batch:
        batch.append(pending[0])
    return batch


def maybe_summarize(
    pending: list[CaptionEntry],
    ollama: OllamaClient,
    store: MarkdownStore,
    now: datetime,
) -> bool:
    if not pending:
        return False
    chunk = build_transcript_chunk(pending)
    if not chunk.strip():
        return False

    start_ts = pending[0].timestamp
    end_ts = pending[-1].timestamp
    try:
        summary_md = ollama.summarize_transcript(chunk)
    except Exception as exc:  # noqa: BLE001
        print(
            f"[WARN] Summary failed ({exc}). Will retry with backoff and capped batch.",
            file=sys.stderr,
        )
        return False

    note_path = store.append_summary(
        now=now,
        start_ts=start_ts,
        end_ts=end_ts,
        source_line_count=len(pending),
        summary_md=summary_md,
    )
    print(f"[INFO] Wrote summary to: {note_path}")
    return True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Watch Win11 live captions logs and generate Markdown notes with Ollama."
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config.json",
        help="Path to config JSON file (default: ./config.json)",
    )
    return parser.parse_args()


def run_loop(config: AppConfig) -> None:
    print("[INFO] Starting live captions note pipeline...")
    print(f"[INFO] Source type: {config.source_type}")
    if config.source_type == "logger_files":
        print(f"[INFO] Caption log dir: {config.log_dir}")
    elif config.source_type == "live_captions_ui":
        print(f"[INFO] Live Captions window class: {config.source_window_class}")
    print(f"[INFO] Ollama model: {config.ollama_model}")
    print(f"[INFO] Ollama thinking disabled: {config.ollama_disable_thinking}")
    print(
        "[INFO] Summary policy: "
        f"every {config.interval_minutes} min, "
        f"{config.min_chars_per_summary}-{config.max_chars_per_summary} chars, "
        f"up to {config.max_lines_per_summary} lines per batch"
    )

    if config.source_type == "live_captions_ui":
        source: Any = LiveCaptionsUISource(
            poll_seconds=config.poll_seconds,
            window_class=config.source_window_class,
        )
    elif config.source_type == "logger_files":
        source = LiveCaptionsTailer(
            log_dir=config.log_dir,
            glob_pattern=config.glob_pattern,
            poll_seconds=config.poll_seconds,
            start_from_end=config.start_from_end,
        )
    else:
        raise ValueError(
            f"Unsupported source.type='{config.source_type}'. "
            "Use 'live_captions_ui' or 'logger_files'."
        )

    collapser = CaptionCollapser(
        stable_seconds=config.stable_seconds,
        extension_gap_seconds=config.extension_gap_seconds,
    )
    store = MarkdownStore(config)
    ollama = OllamaClient(
        base_url=config.ollama_base_url,
        model=config.ollama_model,
        timeout_seconds=config.ollama_timeout_seconds,
        disable_thinking=config.ollama_disable_thinking,
        max_output_tokens=config.ollama_max_output_tokens,
    )

    summary_interval_sec = max(5.0, config.interval_minutes * 60.0)
    summary_retry_backoff_sec = max(5, config.summary_retry_backoff_seconds)
    status_warn_every_sec = 20
    next_summary_at = time.monotonic() + summary_interval_sec
    active_char_cap = config.max_chars_per_summary
    pending: list[CaptionEntry] = []
    last_status_message = ""
    last_status_print_monotonic = 0.0
    announced_source_file: Optional[Path] = None

    try:
        while True:
            now = datetime.now()
            raw_lines = source.poll_lines()
            finalized: list[CaptionEntry] = []
            current_mono = time.monotonic()
            status_message = ""

            if isinstance(source, LiveCaptionsTailer):
                latest_source = source.latest_log_file()
                if latest_source and latest_source != announced_source_file:
                    announced_source_file = latest_source
                    print(f"[INFO] Captions source file: {latest_source}")

                if not config.log_dir.exists():
                    status_message = (
                        f"[WARN] Caption log dir not found: {config.log_dir}. "
                        "Win11 captions alone do not create logs; run LiveCaptionsLogger first."
                    )
                elif latest_source is None:
                    status_message = (
                        f"[WARN] No caption log files in: {config.log_dir}. "
                        "Expected .log/.txt files from LiveCaptionsLogger."
                    )
            elif isinstance(source, LiveCaptionsUISource):
                status_message = source.status_message()

            if not raw_lines and status_message and (
                status_message != last_status_message
                or (current_mono - last_status_print_monotonic) >= status_warn_every_sec
            ):
                print(status_message)
                last_status_message = status_message
                last_status_print_monotonic = current_mono

            for raw in raw_lines:
                parsed = parse_caption_line(raw, now)
                if not parsed:
                    continue
                finalized.extend(collapser.feed(parsed))

            finalized.extend(collapser.flush_stable(datetime.now()))
            if finalized:
                store.append_transcript(finalized)
                pending.extend(finalized)
                print(f"[INFO] +{len(finalized)} captions (pending {len(pending)})")
                last_status_message = ""

            pending_chars = sum(len(entry.text) for entry in pending)
            pending_lines = len(pending)
            time_due = time.monotonic() >= next_summary_at
            size_due = (
                pending_chars >= active_char_cap
                or pending_lines >= config.max_lines_per_summary
            )

            if pending and (time_due or size_due):
                batch = build_summary_batch(
                    pending=pending,
                    max_chars=active_char_cap,
                    max_lines=config.max_lines_per_summary,
                )
                batch_chars = sum(len(entry.text) for entry in batch)
                enough_text = (
                    batch_chars >= config.min_chars_per_summary
                    or (time_due and batch_chars > 0)
                )

                if enough_text:
                    print(
                        "[INFO] Summarizing batch: "
                        f"lines={len(batch)} chars={batch_chars} "
                        f"backlog_lines={pending_lines}"
                    )
                    if maybe_summarize(batch, ollama, store, datetime.now()):
                        del pending[: len(batch)]
                        active_char_cap = config.max_chars_per_summary
                        next_summary_at = time.monotonic() + summary_interval_sec
                    else:
                        if len(batch) > 1:
                            active_char_cap = max(
                                config.min_chars_per_summary,
                                active_char_cap // 2,
                            )
                            print(
                                f"[WARN] Shrinking summary batch char cap to {active_char_cap} "
                                "for next retry."
                            )
                        next_summary_at = time.monotonic() + summary_retry_backoff_sec
                elif time_due:
                    next_summary_at = time.monotonic() + summary_interval_sec

    except KeyboardInterrupt:
        print("\n[INFO] Stopping. Flushing pending captions...")
        pending.extend(collapser.flush_all())
        flush_round = 0
        while pending:
            flush_round += 1
            batch = build_summary_batch(
                pending=pending,
                max_chars=config.max_chars_per_summary,
                max_lines=config.max_lines_per_summary,
            )
            if not batch:
                break
            if not maybe_summarize(batch, ollama, store, datetime.now()):
                print(
                    f"[WARN] Final flush stopped at round {flush_round}; "
                    f"{len(pending)} lines remain unsummarized.",
                    file=sys.stderr,
                )
                break
            del pending[: len(batch)]
        print("[INFO] Exit complete.")


def main() -> int:
    args = parse_args()
    config_path = Path(args.config).expanduser().resolve()
    if not config_path.exists():
        print(f"[WARN] Config not found: {config_path}. Using defaults.")
        config = load_config(config_path)
    else:
        config = load_config(config_path)

    run_loop(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
