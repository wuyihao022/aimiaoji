# Win11 实时字幕 -> Ollama -> Markdown 学习笔记

本项目用于把 Win11 Live Captions（系统实时字幕）自动整理成学习笔记。

- 采集的是系统字幕，不是麦克风录音。
- 默认直接读取 Live Captions 窗口文本（不依赖 OCR）。
- 笔记输出为 Markdown，可直接用于 Obsidian。

## 功能

1. 实时抓取 Win11 字幕文本。
2. 去重/清洗增量字幕。
3. 落盘原文到 `transcripts/*.md`。
4. 按短周期把字幕批量发给本地 Ollama。
5. 生成“知识点式”笔记到 `notes/*.md`。
6. 提供网页工作台：左原文、右笔记、逐段对应、AI 改写、批注保存。

## 环境要求

- Windows 11（开启 Live Captions，快捷键 `Win + Ctrl + L`）。
- Python 3.10+。
- 本地 Ollama 已安装并运行。

## 安装

```powershell
pip install -r .\requirements.txt
```

复制配置文件：

```powershell
Copy-Item .\config.example.json .\config.json
```

## 关键配置（config.json）

- `source.type`: 推荐 `live_captions_ui`（直接读系统字幕窗口）。
- `source.window_class`: 默认 `LiveCaptionsDesktopWindow`。
- `ollama.model`: 例如 `qwen3.5:4b`。
- `ollama.disable_thinking`: 建议 `true`（更快）。
- `summary.interval_minutes`: 建议 1 分钟左右。
- `summary.min_chars_per_summary`: 最小触发字数。
- `summary.max_chars_per_summary`: 单次发送上限，过大易超时。
- `summary.max_lines_per_summary`: 单次行数上限。
- `output.root_dir`: 设为 `.` 时输出到当前项目目录。
- `output.obsidian_vault`: 可选，填入后直接写入 Obsidian 库。

## 启动

启动采集+整理：

```powershell
python -u .\live_captions_notes.py --config .\config.json
```

启动网页批注工作台（推荐）：

```powershell
python .\note_workspace_server.py --config .\config.json --host 127.0.0.1 --port 7861
```

浏览器打开：

`http://127.0.0.1:7861`

## 使用流程（推荐）

1. 打开 Win11 实时字幕。
2. 运行采集脚本并开始听课。
3. 打开工作台，选择当天 `transcript` 和 `note`。
4. 按行查看“原文-笔记”对应关系，点选段落后可改写和保存。
5. 可对选中文本做 AI 改写，再替换回编辑区。

## 输出文件

- 原文：`transcripts/YYYY-MM-DD_captions.md`
- 笔记：`notes/YYYY-MM-DD_学习笔记.md`

如果配置了 `output.obsidian_vault`，笔记会直接写入该目录。

## 常见问题

1. 运行后一直没笔记输出  
   通常是“累计文本还不够”或“还没到摘要周期”，看日志里的 `pending` 数字是否增长。

2. 出现 `Read timed out`  
   降低 `summary.max_chars_per_summary`，或换更小模型。

3. 显示找不到字幕窗口  
   先确认 Live Captions 已打开，窗口类名保持默认。

4. 原文和笔记感觉错位  
   工作台已按时间段+行数双重对齐，可在界面里看“匹配 x/y”和原文时间跨度。

## 仓库说明

`.gitignore` 默认排除了 `notes/`、`transcripts/`、`runtime/` 和 `tools/`，避免把个人学习内容和大体积依赖直接公开。
