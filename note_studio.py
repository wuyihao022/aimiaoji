#!/usr/bin/env python3
"""
Local note studio:
- Left: transcript
- Right: note
- Select a note section and ask Ollama to rewrite it
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import streamlit as st

from live_captions_notes import OllamaClient, load_config


def list_md_files(dir_path: Path) -> list[Path]:
    if not dir_path.exists():
        return []
    return sorted(
        [p for p in dir_path.glob("*.md") if p.is_file()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


def read_text(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="ignore")


def split_note_sections(note_text: str) -> list[dict[str, Any]]:
    matches = list(re.finditer(r"(?m)^##\s+.*$", note_text))
    if not matches:
        return [
            {
                "title": "全文",
                "content": note_text,
                "start": 0,
                "end": len(note_text),
            }
        ]

    sections: list[dict[str, Any]] = []
    for i, match in enumerate(matches):
        start = match.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(note_text)
        line_end = note_text.find("\n", start)
        if line_end == -1:
            line_end = end
        title = note_text[start:line_end].strip().lstrip("#").strip()
        sections.append(
            {
                "title": title or f"Section {i + 1}",
                "content": note_text[start:end].strip(),
                "start": start,
                "end": end,
            }
        )
    return sections


def build_ollama_client(config_path: Path) -> OllamaClient:
    cfg = load_config(config_path)
    return OllamaClient(
        base_url=cfg.ollama_base_url,
        model=cfg.ollama_model,
        timeout_seconds=cfg.ollama_timeout_seconds,
        disable_thinking=cfg.ollama_disable_thinking,
        max_output_tokens=cfg.ollama_max_output_tokens,
    )


def apply_rewrite_to_file(
    note_path: Path,
    section_index: int,
    rewritten_text: str,
) -> tuple[bool, str]:
    note_text = read_text(note_path)
    sections = split_note_sections(note_text)
    if section_index < 0 or section_index >= len(sections):
        return False, "选中段落索引已过期，请刷新后重试。"

    target = sections[section_index]
    rewritten = rewritten_text.strip()
    if not rewritten:
        return False, "改写结果为空，未应用。"

    new_text = note_text[: target["start"]] + rewritten + "\n\n" + note_text[target["end"] :]
    note_path.write_text(new_text, encoding="utf-8")
    return True, "已写回笔记文件。"


def main() -> None:
    st.set_page_config(page_title="课堂笔记工作台", layout="wide")
    st.title("课堂笔记工作台")
    st.caption("左侧原文，右侧笔记。可选中笔记段落并用本地 Ollama 二次改写。")

    default_config = Path("config.json").resolve()
    config_path_str = st.sidebar.text_input("配置文件", str(default_config))
    config_path = Path(config_path_str).expanduser().resolve()

    if not config_path.exists():
        st.error(f"配置文件不存在: {config_path}")
        return

    try:
        cfg = load_config(config_path)
    except Exception as exc:  # noqa: BLE001
        st.error(f"读取配置失败: {exc}")
        return

    transcript_dir = cfg.output_root / cfg.transcript_subdir
    note_dir = cfg.obsidian_vault if cfg.obsidian_vault else (cfg.output_root / cfg.notes_subdir)

    transcript_files = list_md_files(transcript_dir)
    note_files = list_md_files(note_dir)

    if not transcript_files:
        st.warning(f"未找到原文文件: {transcript_dir}")
    if not note_files:
        st.warning(f"未找到笔记文件: {note_dir}")
    if not transcript_files or not note_files:
        return

    transcript_choice = st.sidebar.selectbox(
        "原文文件",
        options=transcript_files,
        format_func=lambda p: p.name,
        index=0,
    )
    note_choice = st.sidebar.selectbox(
        "笔记文件",
        options=note_files,
        format_func=lambda p: p.name,
        index=0,
    )

    transcript_text = read_text(transcript_choice)
    note_text = read_text(note_choice)
    sections = split_note_sections(note_text)
    section_titles = [s["title"] for s in sections]
    if not sections:
        st.warning("当前笔记无可改写段落。")
        return

    left, right = st.columns(2)

    with left:
        st.subheader("原文")
        st.text_area(
            "Transcript",
            value=transcript_text,
            height=700,
            label_visibility="collapsed",
            disabled=True,
        )

    with right:
        st.subheader("笔记")
        st.text_area(
            "Note",
            value=note_text,
            height=400,
            label_visibility="collapsed",
            disabled=True,
        )

        selected_idx = st.selectbox(
            "选择要改写的笔记段落",
            options=list(range(len(section_titles))),
            format_func=lambda idx: section_titles[idx],
            index=max(0, len(section_titles) - 1) if section_titles else 0,
        )

        selected_section = sections[selected_idx] if sections else {"content": ""}
        st.text_area("选中段落内容", selected_section["content"], height=180, disabled=True)

        instruction = st.text_area(
            "改写要求",
            value="请精简成更清晰的知识点笔记，保留关键参数和术语。",
            height=90,
        )

        col_rewrite, col_apply = st.columns(2)
        rewritten_key = "rewritten_text"

        with col_rewrite:
            if st.button("AI 改写选中段落", use_container_width=True):
                try:
                    client = build_ollama_client(config_path)
                    rewritten = client.rewrite_note(
                        selected_note_text=selected_section["content"],
                        instruction=instruction,
                    )
                    st.session_state[rewritten_key] = rewritten
                    st.success("改写完成，可预览后再应用。")
                except Exception as exc:  # noqa: BLE001
                    st.error(f"改写失败: {exc}")

        rewritten_text = st.session_state.get(rewritten_key, "")
        st.text_area("改写预览", rewritten_text, height=220)

        with col_apply:
            if st.button("应用改写到文件", use_container_width=True):
                ok, msg = apply_rewrite_to_file(
                    note_path=note_choice,
                    section_index=selected_idx,
                    rewritten_text=rewritten_text,
                )
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)


if __name__ == "__main__":
    main()
