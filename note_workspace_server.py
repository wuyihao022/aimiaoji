#!/usr/bin/env python3
"""
Interactive note workspace:
- Row-based source/note alignment
- Click-to-highlight
- Comment thread per row
- Local Ollama rewrite for selected note content
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

from live_captions_notes import OllamaClient, load_config


TIME_RANGE_RE = re.compile(r"(?m)^##\s+(\d{1,2}:\d{2}:\d{2})\s*-\s*(\d{1,2}:\d{2}:\d{2})\s*$")
TRANSCRIPT_LINE_RE = re.compile(r"^\s*-\s*\[(\d{1,2}:\d{2}:\d{2})\]\s*(.+)$")
SOURCE_LINES_RE = re.compile(r"(?mi)^_Source lines:\s*(\d+)_\s*$")


def parse_hhmmss_to_seconds(value: str) -> int | None:
    try:
        hh, mm, ss = value.split(":")
        return int(hh) * 3600 + int(mm) * 60 + int(ss)
    except Exception:  # noqa: BLE001
        return None


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def list_md_files(dir_path: Path) -> list[str]:
    if not dir_path.exists():
        return []
    files = [p for p in dir_path.glob("*.md") if p.is_file()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [p.name for p in files]


def safe_resolve_file(base_dir: Path, file_name: str) -> Path:
    if not file_name or "/" in file_name or "\\" in file_name:
        raise ValueError("Invalid file name.")
    path = (base_dir / file_name).resolve()
    if base_dir.resolve() not in path.parents:
        raise ValueError("File escapes base directory.")
    if not path.exists() or not path.is_file():
        raise ValueError("File not found.")
    return path


def parse_transcript_entries(transcript_text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush_current() -> None:
        nonlocal current
        if not current:
            return
        ts = str(current.get("timestamp", ""))
        txt = str(current.get("text", "")).strip()
        sec = parse_hhmmss_to_seconds(ts)
        if txt and sec is not None:
            entries.append({"timestamp": ts, "text": txt, "sec": sec})
        current = None

    for raw_line in transcript_text.splitlines():
        stripped = raw_line.strip()
        m = TRANSCRIPT_LINE_RE.match(stripped)
        if m:
            flush_current()
            current = {"timestamp": m.group(1), "text": m.group(2).strip()}
            continue

        if current and stripped and not stripped.startswith("#"):
            current["text"] = f"{current['text']}\n{stripped}"
            continue

        if current and not stripped:
            continue

    flush_current()
    return entries


def parse_note_sections(note_text: str) -> list[dict[str, Any]]:
    matches = list(TIME_RANGE_RE.finditer(note_text))
    sections: list[dict[str, Any]] = []

    if not matches:
        body = note_text.strip()
        if body:
            source_match = SOURCE_LINES_RE.search(body)
            source_count = int(source_match.group(1)) if source_match else None
            meta_line = source_match.group(0).strip() if source_match else ""
            editable_body = SOURCE_LINES_RE.sub("", body, count=1).strip("\n") if source_match else body
            sections.append(
                {
                    "id": "0:全文",
                    "start_idx": 0,
                    "end_idx": len(note_text),
                    "start_ts": "",
                    "end_ts": "",
                    "heading": "## 全文",
                    "body": editable_body.strip("\n"),
                    "source_line_count": source_count,
                    "meta_line": meta_line,
                }
            )
        return sections

    for idx, match in enumerate(matches):
        start_idx = match.start()
        end_idx = matches[idx + 1].start() if idx + 1 < len(matches) else len(note_text)
        raw = note_text[start_idx:end_idx].strip("\n")
        lines = raw.splitlines()
        if not lines:
            continue

        start_ts = match.group(1)
        end_ts = match.group(2)
        heading = lines[0].strip()
        body = "\n".join(lines[1:]).strip("\n")
        source_match = SOURCE_LINES_RE.search(body)
        source_count = int(source_match.group(1)) if source_match else None
        meta_line = source_match.group(0).strip() if source_match else ""
        editable_body = SOURCE_LINES_RE.sub("", body, count=1).strip("\n") if source_match else body

        sections.append(
            {
                "id": f"{idx}:{start_ts}-{end_ts}",
                "start_idx": start_idx,
                "end_idx": end_idx,
                "start_ts": start_ts,
                "end_ts": end_ts,
                "heading": heading,
                "body": editable_body,
                "source_line_count": source_count,
                "meta_line": meta_line,
            }
        )
    return sections


def _find_start_index(
    entries: list[dict[str, Any]],
    cursor: int,
    start_sec: int | None,
) -> int:
    if not entries:
        return 0
    cursor = max(0, min(cursor, len(entries) - 1))
    if start_sec is None:
        return cursor
    for i in range(cursor, len(entries)):
        if entries[i]["sec"] >= start_sec:
            return i
    for i, entry in enumerate(entries):
        if entry["sec"] >= start_sec:
            return i
    return cursor


def _pick_entries_for_section(
    entries: list[dict[str, Any]],
    cursor: int,
    start_sec: int | None,
    end_sec: int | None,
    source_line_count: int | None,
) -> tuple[list[dict[str, Any]], int]:
    if not entries:
        return [], cursor
    if cursor >= len(entries):
        return [], cursor

    start_idx = _find_start_index(entries, cursor, start_sec)
    selected: list[dict[str, Any]] = []
    next_cursor = cursor

    if start_sec is not None and end_sec is not None:
        lo = min(start_sec, end_sec)
        hi = max(start_sec, end_sec)
        last_i = None
        for i in range(start_idx, len(entries)):
            sec = entries[i]["sec"]
            if lo <= sec <= hi:
                selected.append(entries[i])
                last_i = i
            elif sec > hi and selected:
                break
        if selected:
            if source_line_count and source_line_count > len(selected):
                end_idx = min(len(entries), start_idx + source_line_count)
                selected = entries[start_idx:end_idx]
                next_cursor = max(cursor, end_idx)
                return selected, next_cursor
            if last_i is not None:
                next_cursor = max(cursor, last_i + 1)
            return selected, next_cursor

    if source_line_count and source_line_count > 0:
        end_idx = min(len(entries), start_idx + source_line_count)
        selected = entries[start_idx:end_idx]
        next_cursor = max(cursor, end_idx)
        return selected, next_cursor

    selected = [entries[start_idx]]
    next_cursor = max(cursor, start_idx + 1)
    return selected, next_cursor


def build_pairs(
    transcript_entries: list[dict[str, Any]],
    note_sections: list[dict[str, Any]],
    comments_map: dict[str, list[dict[str, str]]],
) -> list[dict[str, Any]]:
    pairs: list[dict[str, Any]] = []
    if not note_sections:
        return pairs

    cursor = 0
    for sec in note_sections:
        start_sec = parse_hhmmss_to_seconds(sec["start_ts"]) if sec["start_ts"] else None
        end_sec = parse_hhmmss_to_seconds(sec["end_ts"]) if sec["end_ts"] else None
        source_count = sec.get("source_line_count")
        picked, cursor = _pick_entries_for_section(
            entries=transcript_entries,
            cursor=cursor,
            start_sec=start_sec,
            end_sec=end_sec,
            source_line_count=source_count,
        )
        range_count = 0
        if start_sec is not None and end_sec is not None:
            lo = min(start_sec, end_sec)
            hi = max(start_sec, end_sec)
            range_count = sum(1 for e in transcript_entries if lo <= e["sec"] <= hi)

        source_lines = [f"[{e['timestamp']}] {e['text']}" for e in picked]
        if not source_lines:
            source_lines = ["(该时间段暂无可匹配原文)"]

        thread = comments_map.get(sec["id"], [])
        matched = len(picked)
        expected = int(source_count) if source_count else 0
        expected = max(expected, range_count)
        if expected == 0:
            expected = matched
        alignment_ok = matched >= expected if expected > 0 else matched > 0
        source_ts_first = picked[0]["timestamp"] if picked else ""
        source_ts_last = picked[-1]["timestamp"] if picked else ""
        pairs.append(
            {
                "id": sec["id"],
                "time_range": f"{sec['start_ts']} - {sec['end_ts']}" if sec["start_ts"] else "全文",
                "source_text": "\n".join(source_lines),
                "note_text": sec["body"],
                "heading": sec["heading"],
                "comment_count": len(thread),
                "comments": thread,
                "source_lines_expected": expected,
                "source_lines_matched": matched,
                "source_lines_in_time_range": range_count,
                "alignment_ok": alignment_ok,
                "source_ts_first": source_ts_first,
                "source_ts_last": source_ts_last,
            }
        )
    return pairs


def comments_store_path(runtime_dir: Path, note_file_name: str) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", note_file_name)
    comments_dir = runtime_dir / "comments"
    comments_dir.mkdir(parents=True, exist_ok=True)
    return comments_dir / f"{safe_name}.json"


def load_comments(runtime_dir: Path, note_file_name: str) -> dict[str, list[dict[str, str]]]:
    path = comments_store_path(runtime_dir, note_file_name)
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[dict[str, str]]] = {}
    for key, value in raw.items():
        if isinstance(value, list):
            out[key] = [
                {"ts": str(item.get("ts", "")), "text": str(item.get("text", ""))}
                for item in value
                if isinstance(item, dict)
            ]
    return out


def save_comments(
    runtime_dir: Path,
    note_file_name: str,
    comments_map: dict[str, list[dict[str, str]]],
) -> None:
    path = comments_store_path(runtime_dir, note_file_name)
    path.write_text(
        json.dumps(comments_map, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def build_ollama_client(config_path: Path) -> OllamaClient:
    cfg = load_config(config_path)
    return OllamaClient(
        base_url=cfg.ollama_base_url,
        model=cfg.ollama_model,
        timeout_seconds=cfg.ollama_timeout_seconds,
        disable_thinking=cfg.ollama_disable_thinking,
        max_output_tokens=cfg.ollama_max_output_tokens,
    )


def create_app(config_path: Path) -> Flask:
    cfg = load_config(config_path)
    transcript_dir = (cfg.output_root / cfg.transcript_subdir).resolve()
    note_dir = cfg.obsidian_vault.resolve() if cfg.obsidian_vault else (cfg.output_root / cfg.notes_subdir).resolve()
    runtime_dir = (cfg.output_root / "runtime").resolve()
    runtime_dir.mkdir(parents=True, exist_ok=True)

    app = Flask(
        __name__,
        template_folder=str((Path(__file__).parent / "web" / "templates").resolve()),
        static_folder=str((Path(__file__).parent / "web" / "static").resolve()),
    )

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/files")
    def api_files() -> Any:
        transcript_files = list_md_files(transcript_dir)
        note_files = list_md_files(note_dir)
        return jsonify(
            {
                "transcript_dir": str(transcript_dir),
                "note_dir": str(note_dir),
                "transcript_files": transcript_files,
                "note_files": note_files,
                "default_transcript": transcript_files[0] if transcript_files else "",
                "default_note": note_files[0] if note_files else "",
            }
        )

    @app.get("/api/pairs")
    def api_pairs() -> Any:
        transcript_name = request.args.get("transcript", "").strip()
        note_name = request.args.get("note", "").strip()
        if not transcript_name or not note_name:
            return jsonify({"error": "transcript and note are required"}), 400

        try:
            transcript_path = safe_resolve_file(transcript_dir, transcript_name)
            note_path = safe_resolve_file(note_dir, note_name)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        transcript_entries = parse_transcript_entries(read_text(transcript_path))
        note_text = read_text(note_path)
        note_sections = parse_note_sections(note_text)
        comments_map = load_comments(runtime_dir, note_name)
        pairs = build_pairs(transcript_entries, note_sections, comments_map)

        return jsonify(
            {
                "transcript_file": transcript_name,
                "note_file": note_name,
                "pair_count": len(pairs),
                "pairs": pairs,
            }
        )

    @app.post("/api/rewrite")
    def api_rewrite() -> Any:
        data = request.get_json(silent=True) or {}
        selected_text = str(data.get("selected_text", "")).strip()
        instruction = str(data.get("instruction", "")).strip()
        if not selected_text:
            return jsonify({"error": "selected_text is required"}), 400
        if not instruction:
            instruction = "请改写成更清晰、简洁的知识点笔记。"

        try:
            ollama = build_ollama_client(config_path)
            rewritten = ollama.rewrite_note(selected_text, instruction)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": f"rewrite failed: {exc}"}), 500
        return jsonify({"rewritten_text": rewritten})

    @app.post("/api/save-section")
    def api_save_section() -> Any:
        data = request.get_json(silent=True) or {}
        note_name = str(data.get("note_file", "")).strip()
        section_id = str(data.get("section_id", "")).strip()
        body = str(data.get("body", ""))
        if not note_name or not section_id:
            return jsonify({"error": "note_file and section_id are required"}), 400

        try:
            note_path = safe_resolve_file(note_dir, note_name)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        note_text = read_text(note_path)
        sections = parse_note_sections(note_text)
        target = next((s for s in sections if s["id"] == section_id), None)
        if not target:
            return jsonify({"error": "section_id not found, please refresh and retry"}), 400

        chunks = [target["heading"], ""]
        if target.get("meta_line"):
            chunks.append(target["meta_line"])
            chunks.append("")
        chunks.append(body.strip())
        replacement = "\n".join(chunks).rstrip() + "\n\n"
        new_text = note_text[: target["start_idx"]] + replacement + note_text[target["end_idx"] :]
        note_path.write_text(new_text, encoding="utf-8")
        return jsonify({"ok": True, "message": "saved"})

    @app.post("/api/comments")
    def api_comments() -> Any:
        data = request.get_json(silent=True) or {}
        note_name = str(data.get("note_file", "")).strip()
        section_id = str(data.get("section_id", "")).strip()
        text = str(data.get("text", "")).strip()
        if not note_name or not section_id or not text:
            return jsonify({"error": "note_file, section_id, text are required"}), 400

        comments_map = load_comments(runtime_dir, note_name)
        comments_map.setdefault(section_id, []).append(
            {
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "text": text,
            }
        )
        save_comments(runtime_dir, note_name, comments_map)
        return jsonify({"ok": True, "comments": comments_map.get(section_id, [])})

    return app


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Interactive note workspace server.")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind")
    parser.add_argument("--port", default=7860, type=int, help="Port to bind")
    parser.add_argument("--debug", action="store_true", help="Enable Flask debug mode")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config_path = Path(args.config).expanduser().resolve()
    app = create_app(config_path)
    app.run(host=args.host, port=args.port, debug=args.debug)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
