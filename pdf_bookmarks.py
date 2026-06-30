#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PDF 书签（大纲）生成工具 —— generating-pdf-bookmarks skill 的核心脚本。

子命令：
  info    查看 PDF 基本信息：页数、是否有文字层、MediaBox、现有书签数。
  render  把指定页渲染成 PNG，供肉眼/视觉读取目录（扫描版必用）。
  extract 从有文字层的 PDF 中尝试自动提取目录文本（仅供参考，需人工校对）。
  apply   读取目录文件，生成多级书签并写入 PDF（核心命令）。
  refine  对已有书签的 PDF，用 OCR 把带小节号的书签重新定位到标题所在行（精确定位）。

目录文件格式（apply 用）：每行 `层级|标题|页码`，例如：
    1|第1章 引论|1
    2|1.1 语言处理器|1
    3|1.2.1 词法分析|3
  - 层级：1=章, 2=节, 3=小节 …（任意深度）
  - 页码：书内印刷页码；脚本按 --offset 换算成 PDF 物理页。
  - 页码写成 `@7` 表示「绝对 PDF 物理页（1 基），忽略 offset」，用于封面/目录等无印刷页码的部分。
  - 以 # 开头的行和空行被忽略。

两个关键陷阱（本脚本已处理）：
  1. MediaBox 非零起点：很多扫描 PDF 的 MediaBox 不是 (0,0) 起算（如 [0 495 515 1224]）。
     目标点必须按该页 MediaBox 顶边计算，否则跳转落在页面中部。apply/refine 均已处理。
  2. 默认定位到「页顶」：扫描版无文字坐标，普通 apply 只能定位到页顶。若要精确定位到
     某小节标题那一行，用 --ocr（apply）或 refine：对目标页 OCR，按小节号找到标题行坐标。
     需要 `pip install rapidocr_onnxruntime`（自带模型、离线、支持中文）。
"""
import argparse
import os
import re
import shutil
import sys

try:
    import fitz  # PyMuPDF
except ImportError:
    sys.exit("缺少依赖 PyMuPDF，请先执行： pip install pymupdf")


def _open(path):
    if not os.path.isfile(path):
        sys.exit(f"找不到文件: {path}")
    return fitz.open(path)


# ----------------------------- OCR 精确定位 -----------------------------

class _Locator:
    """对页面 OCR，按小节号定位标题行的 PDF 顶端 y 坐标。

    OCR 结果（每页 [文本, 距页顶pt] 列表）可落盘到 cache_path（JSON），
    实现断点续跑：被中断后用同一 cache 重跑会跳过已识别的页。
    """

    def __init__(self, zoom=2.0, tmp_dir=None, cache_path=None, threads=4):
        # 线程数对速度影响极大：实测单进程 4 线程最优（~10s/页）；20 线程因调度开销
        # 反而慢一个数量级。注意不要把 OMP_NUM_THREADS 设成 1，否则 onnx 矩阵运算被
        # 掐成单线程，会慢得多。
        os.environ.setdefault("OMP_NUM_THREADS", str(threads))
        os.environ.setdefault("ORT_LOGGING_LEVEL", "4")
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError:
            sys.exit("精确定位需要 OCR：请先执行  pip install rapidocr_onnxruntime")
        self.engine = RapidOCR(intra_op_num_threads=threads, inter_op_num_threads=1)
        self.zoom = zoom
        self.tmp = tmp_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "_ocr_tmp")
        os.makedirs(self.tmp, exist_ok=True)
        self.cache_path = cache_path
        self.cache = {}        # pno(int) -> [[text, top_pt], ...]
        self._dirty = 0
        if cache_path and os.path.isfile(cache_path):
            import json
            with open(cache_path, encoding="utf-8") as f:
                self.cache = {int(k): v for k, v in json.load(f).items()}
            print(f"  载入 OCR 缓存：{len(self.cache)} 页已识别（断点续跑）", flush=True)

    def _flush(self, force=False):
        if not self.cache_path:
            return
        if force or self._dirty >= 10:
            import json
            tmp = self.cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, ensure_ascii=False)
            shutil.move(tmp, self.cache_path)
            self._dirty = 0

    def _ocr(self, doc, pno):
        if pno not in self.cache:
            pix = doc[pno].get_pixmap(matrix=fitz.Matrix(self.zoom, self.zoom))
            fp = os.path.join(self.tmp, f"_p{pno}.png")
            pix.save(fp)
            res, _ = self.engine(fp)
            try:
                os.remove(fp)
            except OSError:
                pass
            self.cache[pno] = [[text, min(p[1] for p in box) / self.zoom]
                               for box, text, _s in (res or [])]
            self._dirty += 1
            self._flush()
        return self.cache[pno]

    @staticmethod
    def _norm(s):
        return re.sub(r"\s+", "", s)

    def top_y(self, doc, pno, title):
        """返回标题行的 /XYZ 顶端 y（PDF 底部原点坐标）；定位失败返回 None。"""
        m = re.match(r"^(\d+(?:\.\d+)+)", title)   # 仅处理带点号的小节/节，如 1.2 / 1.2.1
        if not m:
            return None
        num = m.group(1)
        rest = self._norm(title[m.end():])          # 编号之后的标题文字（去空白）
        # 编号后紧跟数字时，用“编号+标题前缀”确认确实是本标题。这能正确处理
        # “1.3.3 1.3节的练习”（OCR 粘成 1.3.31.3节的练习，编号后紧跟数字 1）这类，
        # 同时仍排除把 1.3.1 误当成节 1.3 的情况。
        hint = (num + rest)[:len(num) + 3]
        cand = []
        for text, top_pt in self._ocr(doc, pno):
            nt = self._norm(text)
            if not nt.startswith(num):
                continue
            after = nt[len(num):]
            if re.match(r"\.?\d", after) and not nt.startswith(hint):
                continue                            # 编号后是更深的别的编号 -> 跳过
            cand.append((top_pt, bool(rest) and rest[:1] in nt))
        if not cand:
            return None
        preferred = [c for c in cand if c[1]]
        top_pt, _ = min(preferred or cand, key=lambda c: c[0])
        return doc[pno].mediabox.y1 - top_pt


def _write_destinations(doc, locator=None, progress=False):
    """把每个书签目标点改写为该页顶端；若提供 locator，则带小节号者精确定位到标题行。"""
    full = doc.get_toc(simple=False)
    refined = 0
    total = len(full)
    for i, t in enumerate(full):
        info = t[3]
        if info.get("kind") != fitz.LINK_GOTO:
            continue
        pno = info["page"]
        xref = info["xref"]
        mb = doc[pno].mediabox
        top = mb.y1                       # 默认：页面真实顶端
        if locator is not None:
            y = locator.top_y(doc, pno, t[1])
            if y is not None:
                top = y
                refined += 1
        doc.xref_set_key(xref, "A/D", f"[ {doc.page_xref(pno)} 0 R /XYZ {mb.x0:g} {top:g} 0 ]")
        if progress and (i + 1) % 25 == 0:
            print(f"  …已处理 {i + 1}/{total} 条", flush=True)
    if locator is not None:
        locator._flush(force=True)
    return refined


def _save(doc, src, out, in_place):
    if in_place:
        out = src
    if not out:
        base, ext = os.path.splitext(src)
        out = f"{base}_bookmarked{ext}"
    if os.path.abspath(out) == os.path.abspath(src):
        tmp = src + ".tmp"
        doc.save(tmp, deflate=True, garbage=3)
        doc.close()
        shutil.move(tmp, src)
        return src
    doc.save(out, deflate=True, garbage=3)
    doc.close()
    return out


# ----------------------------- 子命令 -----------------------------

def cmd_info(args):
    doc = _open(args.pdf)
    n = doc.page_count
    chars = sum(len(doc[i].get_text().strip()) for i in range(n))
    toc = doc.get_toc()
    print(f"文件: {args.pdf}")
    print(f"总页数: {n}")
    print(f"文字层: {'有' if chars else '无（扫描版，需 render 后视觉读目录）'}  (非空白字符约 {chars})")
    print(f"现有书签条目: {len(toc)}")
    print(f"第1页 MediaBox: {doc[0].mediabox}  rect: {doc[0].rect}")
    for i in sorted({0, n // 2, n - 1}):
        mb = doc[i].mediabox
        if (mb.x0, mb.y0) != (0, 0):
            print(f"  注意: 第{i}页 MediaBox 非零起点 {mb} —— apply/refine 会自动处理顶端定位。")
            break
    doc.close()


def _parse_pages(spec, n):
    out = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return sorted(p for p in out if 0 <= p < n)


def cmd_render(args):
    doc = _open(args.pdf)
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.pdf)), "_bookmark_render")
    os.makedirs(out, exist_ok=True)
    pages = _parse_pages(args.pages, doc.page_count)
    mat = fitz.Matrix(args.zoom, args.zoom)
    for i in pages:
        fp = os.path.join(out, f"p{i:04d}.png")
        doc[i].get_pixmap(matrix=mat).save(fp)
        print(fp)
    print(f"已渲染 {len(pages)} 页到 {out}")
    doc.close()


def cmd_extract(args):
    doc = _open(args.pdf)
    for i in _parse_pages(args.pages, doc.page_count):
        print(f"==== PDF 物理页 {i} (0基) ====")
        print(doc[i].get_text())
    doc.close()


def _parse_toc_file(path, offset):
    entries = []
    with open(path, encoding="utf-8") as f:
        for ln, raw in enumerate(f, 1):
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split("|")
            if len(parts) != 3:
                sys.exit(f"第{ln}行格式错误（应为 层级|标题|页码）: {raw.rstrip()}")
            lvl_s, title, page_s = (p.strip() for p in parts)
            try:
                lvl = int(lvl_s)
            except ValueError:
                sys.exit(f"第{ln}行层级非整数: {raw.rstrip()}")
            pdf_page = int(page_s[1:]) if page_s.startswith("@") else int(page_s) + offset + 1
            entries.append([lvl, title, pdf_page])
    return entries


def cmd_apply(args):
    doc = _open(args.pdf)
    n = doc.page_count
    toc = _parse_toc_file(args.toc, args.offset)
    if not toc:
        sys.exit("目录文件为空。")
    bad = [t for t in toc if not (1 <= t[2] <= n)]
    if bad:
        msg = "\n".join(f"  {t[1]} -> PDF页 {t[2]}" for t in bad[:10])
        sys.exit(f"以下条目页码超出范围(1..{n})，请检查 --offset：\n{msg}")
    prev = 0
    for lvl, title, _ in toc:
        if lvl > prev + 1:
            sys.exit(f"层级跳增（{prev}->{lvl}）于「{title}」。层级每次最多 +1。")
        prev = lvl

    doc.set_toc(toc)
    locator = _Locator(zoom=args.zoom, cache_path=args.cache, threads=args.threads) if args.ocr else None
    if locator:
        print("已启用 OCR 精确定位（较慢，逐页识别中）…")
    refined = _write_destinations(doc, locator, progress=bool(locator))

    out = _save(doc, args.pdf, args.out, args.in_place)
    d = fitz.open(out)
    written = d.get_toc(simple=False)
    s = written[0]
    d.close()
    print(f"成功写入 {len(written)} 条书签 -> {out}")
    if locator:
        print(f"其中 {refined} 条通过 OCR 精确定位到标题行，其余定位到页顶。")
    print(f"校验首条: 「{s[1]}」-> PDF页 {s[2]} , to={s[3].get('to')}")


def cmd_refine(args):
    """对已有书签的 PDF，用 OCR 把带小节号的书签精确定位到标题行。"""
    doc = _open(args.pdf)
    if not doc.get_toc():
        sys.exit("该 PDF 没有现成书签，请先用 apply 生成。")
    locator = _Locator(zoom=args.zoom, cache_path=args.cache, threads=args.threads)
    print("OCR 精确定位中（逐页识别，扫描书可能需数分钟）…")
    refined = _write_destinations(doc, locator, progress=True)
    out = _save(doc, args.pdf, args.out, args.in_place)
    print(f"完成：{refined} 条带小节号的书签已精确定位到标题行 -> {out}")
    print("（未带小节号的章/附录/前置页保持定位到页顶。）")


def main():
    p = argparse.ArgumentParser(description="PDF 书签生成工具")
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("info", help="查看 PDF 基本信息")
    pi.add_argument("pdf")
    pi.set_defaults(func=cmd_info)

    pr = sub.add_parser("render", help="渲染指定页为 PNG 供视觉读目录")
    pr.add_argument("pdf")
    pr.add_argument("pages", help="如 1-15,39,100（0 基物理页）")
    pr.add_argument("--out")
    pr.add_argument("--zoom", type=float, default=1.6)
    pr.set_defaults(func=cmd_render)

    pe = sub.add_parser("extract", help="提取有文字层 PDF 的页面文本")
    pe.add_argument("pdf")
    pe.add_argument("pages")
    pe.set_defaults(func=cmd_extract)

    pa = sub.add_parser("apply", help="读取目录文件并写入书签")
    pa.add_argument("pdf")
    pa.add_argument("toc", help="目录文件路径（层级|标题|页码）")
    pa.add_argument("--offset", type=int, default=0, help="印刷页码 + offset = PDF 0基物理页索引")
    pa.add_argument("--out")
    pa.add_argument("--in-place", action="store_true", help="直接覆盖原文件")
    pa.add_argument("--ocr", action="store_true", help="用 OCR 把带小节号的书签精确定位到标题行")
    pa.add_argument("--zoom", type=float, default=2.0, help="OCR 渲染缩放（默认2.0）")
    pa.add_argument("--cache", help="OCR 结果缓存文件(JSON)，用于断点续跑")
    pa.add_argument("--threads", type=int, default=4, help="onnx 线程数（默认4，实测最优）")
    pa.set_defaults(func=cmd_apply)

    pf = sub.add_parser("refine", help="对已有书签用 OCR 精确定位到标题行")
    pf.add_argument("pdf")
    pf.add_argument("--out")
    pf.add_argument("--in-place", action="store_true", help="直接覆盖原文件")
    pf.add_argument("--zoom", type=float, default=2.0, help="OCR 渲染缩放（默认2.0）")
    pf.add_argument("--cache", help="OCR 结果缓存文件(JSON)，用于断点续跑")
    pf.add_argument("--threads", type=int, default=4, help="onnx 线程数（默认4，实测最优）")
    pf.set_defaults(func=cmd_refine)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
