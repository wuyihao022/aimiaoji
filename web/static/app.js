const state = {
  files: null,
  pairData: null,
  selectedPairId: null,
  lastSelection: null,
};

const el = {
  transcriptSelect: document.getElementById("transcriptSelect"),
  noteSelect: document.getElementById("noteSelect"),
  reloadBtn: document.getElementById("reloadBtn"),
  pairList: document.getElementById("pairList"),
  pairCount: document.getElementById("pairCount"),
  selectedRange: document.getElementById("selectedRange"),
  selectedMeta: document.getElementById("selectedMeta"),
  sourceView: document.getElementById("sourceView"),
  noteEditor: document.getElementById("noteEditor"),
  instruction: document.getElementById("instruction"),
  rewriteBtn: document.getElementById("rewriteBtn"),
  rewritePreview: document.getElementById("rewritePreview"),
  replaceBtn: document.getElementById("replaceBtn"),
  saveBtn: document.getElementById("saveBtn"),
  commentList: document.getElementById("commentList"),
  commentInput: document.getElementById("commentInput"),
  addCommentBtn: document.getElementById("addCommentBtn"),
  toast: document.getElementById("toast"),
};

function toast(message, isError = false) {
  el.toast.textContent = message;
  el.toast.style.background = isError ? "#d92d20" : "#0f6dff";
  el.toast.classList.add("show");
  setTimeout(() => el.toast.classList.remove("show"), 2000);
}

function escapeHtml(text) {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function getSelectedPair() {
  if (!state.pairData || !state.selectedPairId) return null;
  return state.pairData.pairs.find((p) => p.id === state.selectedPairId) || null;
}

function fitTextareaHeight(textarea, maxHeight = 560) {
  if (!textarea) return;
  textarea.style.height = "auto";
  const next = Math.min(textarea.scrollHeight + 4, maxHeight);
  textarea.style.height = `${Math.max(140, next)}px`;
}

function renderCommentList(pair) {
  const comments = pair?.comments || [];
  if (!comments.length) {
    el.commentList.innerHTML = `<div class="empty">暂无批注。选中条目后可添加。</div>`;
    return;
  }
  el.commentList.innerHTML = comments
    .map(
      (item) => `
        <div class="comment-item">
          <div class="comment-ts">${escapeHtml(item.ts || "")}</div>
          <p class="comment-text">${escapeHtml(item.text || "")}</p>
        </div>
      `
    )
    .join("");
}

function renderInspector(pair) {
  if (!pair) {
    el.selectedRange.textContent = "未选择条目";
    el.selectedMeta.textContent = "";
    el.sourceView.value = "";
    fitTextareaHeight(el.sourceView, 260);
    el.noteEditor.value = "";
    el.rewritePreview.value = "";
    renderCommentList(null);
    return;
  }
  el.selectedRange.textContent = pair.time_range || pair.id;
  const tsSpan =
    pair.source_ts_first && pair.source_ts_last
      ? `${pair.source_ts_first} - ${pair.source_ts_last}`
      : "--";
  const matched = Number(pair.source_lines_matched || 0);
  const expected = Number(pair.source_lines_expected || 0);
  const inRange = Number(pair.source_lines_in_time_range || 0);
  const expectedText = expected > 0 ? `${matched}/${expected}` : `${matched}`;
  const rangeText = inRange > 0 ? `时间段内 ${inRange} 条` : "时间段内 0 条";
  el.selectedMeta.textContent = `原文时间 ${tsSpan} | 匹配 ${expectedText} | ${rangeText}`;
  el.sourceView.value = pair.source_text || "";
  fitTextareaHeight(el.sourceView, 620);
  el.noteEditor.value = pair.note_text || "";
  el.rewritePreview.value = "";
  renderCommentList(pair);
}

function renderPairs() {
  const pairs = state.pairData?.pairs || [];
  el.pairCount.textContent = `${pairs.length} 条`;
  if (!pairs.length) {
    el.pairList.innerHTML = `<div class="empty">当前文件暂无可对照条目。</div>`;
    renderInspector(null);
    return;
  }

  if (!pairs.some((p) => p.id === state.selectedPairId)) {
    state.selectedPairId = pairs[0].id;
  }

  el.pairList.innerHTML = pairs
    .map((pair, idx) => {
      const active = pair.id === state.selectedPairId ? "active" : "";
      const matched = Number(pair.source_lines_matched || 0);
      const expected = Number(pair.source_lines_expected || 0);
      const matchText = expected > 0 ? `${matched}/${expected}` : `${matched}`;
      const matchClass = pair.alignment_ok ? "ok" : "warn";
      const sourceSpan =
        pair.source_ts_first && pair.source_ts_last
          ? `${pair.source_ts_first}-${pair.source_ts_last}`
          : "--";
      return `
        <article class="pair-row ${active}" data-id="${pair.id}">
          <section class="card source-card">
            <header class="card-head">
              <span><b class="seg-id">#${idx + 1}</b> 原文 ${escapeHtml(pair.time_range || "")}</span>
              <span class="match-pill ${matchClass}">匹配 ${matchText}</span>
            </header>
            <div class="card-subhead">原文时间: ${escapeHtml(sourceSpan)}</div>
            <pre class="card-text">${escapeHtml(pair.source_text || "")}</pre>
          </section>
          <section class="card note-card">
            <header class="card-head">
              <span><b class="seg-id">#${idx + 1}</b> 笔记 ${escapeHtml(pair.time_range || "")}</span>
              <span class="badge">💬 ${pair.comment_count || 0}</span>
            </header>
            <pre class="card-text">${escapeHtml(pair.note_text || "")}</pre>
          </section>
        </article>
      `;
    })
    .join("");

  document.querySelectorAll(".pair-row").forEach((node) => {
    node.addEventListener("click", () => {
      state.selectedPairId = node.dataset.id;
      renderPairs();
      renderInspector(getSelectedPair());
      const activeNode = el.pairList.querySelector(`.pair-row[data-id="${state.selectedPairId}"]`);
      if (activeNode) {
        activeNode.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    });
  });

  renderInspector(getSelectedPair());
}

async function loadFiles() {
  const res = await fetch("/api/files");
  if (!res.ok) throw new Error(await res.text());
  state.files = await res.json();

  el.transcriptSelect.innerHTML = state.files.transcript_files
    .map((name) => `<option value="${name}">${name}</option>`)
    .join("");
  el.noteSelect.innerHTML = state.files.note_files
    .map((name) => `<option value="${name}">${name}</option>`)
    .join("");

  if (state.files.default_transcript) {
    el.transcriptSelect.value = state.files.default_transcript;
  }
  if (state.files.default_note) {
    el.noteSelect.value = state.files.default_note;
  }
}

async function loadPairs() {
  const transcript = el.transcriptSelect.value;
  const note = el.noteSelect.value;
  if (!transcript || !note) {
    toast("请先选择原文和笔记文件", true);
    return;
  }
  const q = new URLSearchParams({ transcript, note });
  const res = await fetch(`/api/pairs?${q.toString()}`);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "加载失败");
  state.pairData = data;
  state.selectedPairId = data.pairs?.[0]?.id || null;
  renderPairs();
}

function getSelectionFromNoteEditor() {
  const start = el.noteEditor.selectionStart;
  const end = el.noteEditor.selectionEnd;
  if (start == null || end == null || start === end) return null;
  const selected = el.noteEditor.value.slice(start, end);
  if (!selected.trim()) return null;
  return { start, end, text: selected };
}

async function rewriteSelected() {
  const pair = getSelectedPair();
  if (!pair) {
    toast("请先选择一条对应内容", true);
    return;
  }

  const selection = getSelectionFromNoteEditor();
  state.lastSelection = selection;
  const payload = {
    selected_text: selection ? selection.text : el.noteEditor.value,
    instruction: el.instruction.value.trim(),
  };
  if (!payload.selected_text.trim()) {
    toast("当前笔记为空，无法改写", true);
    return;
  }

  el.rewriteBtn.disabled = true;
  el.rewriteBtn.textContent = "改写中...";
  try {
    const res = await fetch("/api/rewrite", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "改写失败");
    el.rewritePreview.value = data.rewritten_text || "";
    toast("改写完成，可点击“替换到编辑区”");
  } catch (err) {
    toast(`改写失败: ${err.message}`, true);
  } finally {
    el.rewriteBtn.disabled = false;
    el.rewriteBtn.textContent = "AI 改写选中内容";
  }
}

function replaceToEditor() {
  const rewritten = el.rewritePreview.value.trim();
  if (!rewritten) {
    toast("没有可替换的改写结果", true);
    return;
  }

  const sel = state.lastSelection;
  if (!sel) {
    el.noteEditor.value = rewritten;
    toast("已替换全文");
    return;
  }
  const before = el.noteEditor.value.slice(0, sel.start);
  const after = el.noteEditor.value.slice(sel.end);
  el.noteEditor.value = `${before}${rewritten}${after}`;
  toast("已替换选中片段");
}

async function saveSection() {
  const pair = getSelectedPair();
  if (!pair) {
    toast("请先选择一条对应内容", true);
    return;
  }
  const payload = {
    note_file: el.noteSelect.value,
    section_id: pair.id,
    body: el.noteEditor.value,
  };
  const res = await fetch("/api/save-section", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    toast(data.error || "保存失败", true);
    return;
  }
  toast("已保存当前条目");
  await loadPairs();
  state.selectedPairId = pair.id;
  renderPairs();
}

async function addComment() {
  const pair = getSelectedPair();
  const text = el.commentInput.value.trim();
  if (!pair) {
    toast("请先选择一条对应内容", true);
    return;
  }
  if (!text) {
    toast("请输入批注内容", true);
    return;
  }

  const payload = {
    note_file: el.noteSelect.value,
    section_id: pair.id,
    text,
  };
  const res = await fetch("/api/comments", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    toast(data.error || "添加批注失败", true);
    return;
  }
  el.commentInput.value = "";
  toast("批注已添加");
  await loadPairs();
  state.selectedPairId = pair.id;
  renderPairs();
}

async function init() {
  try {
    await loadFiles();
    await loadPairs();
  } catch (err) {
    toast(`初始化失败: ${err.message}`, true);
  }
}

el.reloadBtn.addEventListener("click", () => {
  loadPairs().catch((err) => toast(`加载失败: ${err.message}`, true));
});
el.rewriteBtn.addEventListener("click", () => {
  rewriteSelected().catch((err) => toast(`改写失败: ${err.message}`, true));
});
el.replaceBtn.addEventListener("click", replaceToEditor);
el.saveBtn.addEventListener("click", () => {
  saveSection().catch((err) => toast(`保存失败: ${err.message}`, true));
});
el.addCommentBtn.addEventListener("click", () => {
  addComment().catch((err) => toast(`批注失败: ${err.message}`, true));
});

init();
