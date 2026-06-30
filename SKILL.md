---
name: generating-pdf-bookmarks
description: Use when the user wants to add bookmarks, an outline, a table of contents, or navigation to a PDF that has none — especially scanned books (no text layer) where the TOC must be read visually. Covers page-offset mapping and the MediaBox jump-position gotcha.
---

# 给 PDF 生成书签（大纲/目录导航）

## 概述

给没有书签的 PDF（尤其扫描版书籍）生成多级书签。核心难点有三个，本 skill 全部覆盖：
1. **扫描版没有文字层** —— 目录得靠渲染成图片后视觉读取，程序无法直接抽取。
2. **页码偏移** —— 书内印刷页码 ≠ PDF 物理页号，必须确定并多点验证偏移量。
3. **MediaBox 偏移陷阱** —— 很多扫描 PDF 的 MediaBox 不从 (0,0) 起算，若不按 MediaBox 顶边写目标点，跳转会落在页面中部而非顶端。

工具：`pdf_bookmarks.py`（与本文件同目录），依赖 `pymupdf`（`pip install pymupdf`）。

> Windows 控制台默认 GBK，中文输出会乱码 —— 运行前设 `PYTHONIOENCODING=utf-8`（不影响功能，仅为可读）。

## 工作流程

**1. 探查**：`python pdf_bookmarks.py info <pdf>`
报告页数、有无文字层、MediaBox 是否非零起点、现有书签数。

**2. 找并读目录**：
- 有文字层 → `python pdf_bookmarks.py extract <pdf> 5-20` 抽文本（仍需校对）。
- 无文字层（扫描版）→ `python pdf_bookmarks.py render <pdf> 1-20`，再用 Read 工具**逐张看图**，转录章/节/小节标题及其**印刷页码**。

**3. 确定页码偏移（必做，多点验证）**：
- 找一个已知章节起点：例如某图片显示"第1章"且印刷页码为 1，而它在 PDF 物理页索引 16（0 基）→ `offset = 16 - 1 = 15`。
- **务必在全书 ≥3 个分散位置再验证一次**（用 render 看 `printed+offset` 处是否正确），扫描书偶有插页会使偏移中途改变。

**4. 写目录文件**：每行 `层级|标题|印刷页码`（详见脚本头注释）。
- 层级 1=章、2=节、3=小节；层级每次最多 +1。
- 封面/版权/目录等无印刷页码的前置页：页码写 `@N`（绝对 1 基物理页，忽略 offset）。

**5. 生成**：`python pdf_bookmarks.py apply <pdf> <toc.txt> --offset 15`
- 默认输出 `*_bookmarked.pdf`；`--in-place` 覆盖原文件；`--out` 指定路径。
- 脚本自动按每页 MediaBox 顶边写目标点，并校验首条 `to.y == MediaBox.y1`。

## 关键陷阱

| 现象 | 原因 | 处理 |
|------|------|------|
| `extract`/`get_text` 全空 | 扫描版无文字层 | 改用 `render` + 视觉读图，不要硬抽文本 |
| 点书签跳到页面**中部/下部**而非顶端 | MediaBox 非零起点（如 `[0 495 515 1224]`），目标点未按顶边算 | `apply` 已自动处理：目标写成 `/XYZ x0 y1 0`；切勿只给页码让 PyMuPDF 用默认坐标 |
| 部分章节页码全错 | offset 中途变了（插页）或填了印刷页号当物理页 | 多点验证 offset；必要时把那段用 `@绝对页` 修正 |
| `apply` 报页码越界 | offset 填错 | 按报错提示调 `--offset` |

## 精确定位到标题行（可选，需 OCR）

默认 `apply` 只能定位到页顶。若要让小节书签点击后直达**标题那一行**（扫描版无文字坐标）：

- 对已有书签的 PDF：`python pdf_bookmarks.py refine <pdf> --out 精确版.pdf --cache ocr.json`
- 生成时一并做：`python pdf_bookmarks.py apply <pdf> <toc> --offset N --ocr --cache ocr.json`

原理：对每个带编号（`X.Y`/`X.Y.Z`）书签的目标页 OCR，按编号匹配到标题行，把目标点设到那一行；章/附录/无编号者保持页顶。`--cache` 把 OCR 结果落盘，**中断可续跑**。

性能要点（实测，很重要）：
- 线程数敏感：`--threads 4` 最优（~7–20s/页）；线程过多（20）反而慢一个数量级。**勿把 `OMP_NUM_THREADS` 设为 1**，否则 onnx 矩阵运算被掐成单线程。
- 受 CPU 配额限制的环境里**多进程并行不会更快**（总吞吐恒定），别折腾并行，单进程跑即可。后台任务实测可持续运行远超 10 分钟直至完成。
- 命中率约 99%。漏网的多是「X.Y节的练习」这类（OCR 把 `1.3.3 1.3节的练习` 粘成 `1.3.31.3节的练习`，编号后紧跟数字——匹配逻辑已用「编号+标题前缀」兼容）；少数标题印在上一页底部或整页 OCR 偏弱者回退页顶，属正常。

## 校验

打开输出 PDF，确认书签数正确，点击书签跳到对应位置（页顶或标题行）。脚本完成时会打印统计与首条目标坐标供核对。
