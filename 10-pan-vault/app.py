# -*- coding: utf-8 -*-
"""
10-pan-vault · 云盘研习台 本地服务与原卷直读引擎（纯 Python 标准库，零第三方依赖）
支持功能：
  1. 静态托管云盘研习台与上级备考指挥中心
  2. /api/local-file?path=... 直接内嵌流式预览本机任意磁盘上的 PDF / MP4 / MP3 / 图片，
     并自动将 .docx Word 试卷/讲义实时排版为防剧透网页阅读视图
  3. /api/scan-folder 一键扫描本地百度网盘下载文件夹，批量挂载全部资料
"""

from __future__ import annotations

import argparse
import functools
import html
import http.server
import json
import mimetypes
import os
import re
import socket
import socketserver
import threading
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE_ROOT = HERE.parent
DATA_DIR = HERE / "data"
WORKSPACE_STATE_FILE = DATA_DIR / "user_workspace.json"
DEFAULT_PORT = 8110
TARGET_PATH = "/10-pan-vault/index.html"

SUPPORTED_EXTS = {
    ".pdf": "pdf",
    ".docx": "pdf",
    ".txt": "pdf",
    ".md": "pdf",
    ".mp4": "video",
    ".mkv": "video",
    ".webm": "video",
    ".mov": "video",
    ".mp3": "video",
    ".m4a": "video",
    ".wav": "video",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".gif": "image",
    ".svg": "image",
}

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def render_docx_to_html(docx_path: Path) -> bytes:
    """Convert a .docx exam paper / handout into a clean scholarly HTML reader using stdlib only."""
    blocks: list[str] = []
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        body = root.find(f"{W_NS}body")
        items = list(body) if body is not None else []

        opt_idx = 0
        q_counters: dict[str, int] = {}

        for elem in items:
            if elem.tag == f"{W_NS}p":
                text = "".join(elem.itertext()).strip()
                if not text:
                    continue
                pPr = elem.find(f"{W_NS}pPr")
                numPr = pPr.find(f"{W_NS}numPr") if pPr is not None else None
                ilvl = None
                num_id = None
                if numPr is not None:
                    ilvl_el = numPr.find(f"{W_NS}ilvl")
                    num_el = numPr.find(f"{W_NS}numId")
                    ilvl = ilvl_el.attrib.get(f"{W_NS}val") if ilvl_el is not None else "0"
                    num_id = num_el.attrib.get(f"{W_NS}val") if num_el is not None else "1"

                esc = html.escape(text)
                if re.match(r"^(20\d{2}\s*年.*(试题|真题|试卷)|第[一二三四五六七八]部分)", text):
                    opt_idx = 0
                    blocks.append(f"<h2>{esc}</h2>")
                elif re.match(r"^([一二三四五六七八九十]+、|模块[一二三四五六]|参考答案)", text):
                    opt_idx = 0
                    if "参考答案" in text:
                        blocks.append("<!-- ANSWER_SPLIT -->")
                    blocks.append(f"<h3>{esc}</h3>")
                elif num_id is not None and ilvl == "0":
                    opt_idx = 0
                    q_counters[num_id] = q_counters.get(num_id, 0) + 1
                    n = q_counters[num_id]
                    blocks.append(f'<p class="q-line"><span class="q-no">{n}.</span> {esc}</p>')
                elif num_id is not None and ilvl == "1":
                    letter = "ABCDEFGH"[opt_idx % 8]
                    opt_idx += 1
                    blocks.append(f'<p class="opt-line"><span class="opt-k">{letter}.</span> {esc}</p>')
                else:
                    blocks.append(f"<p>{esc}</p>")
            elif elem.tag == f"{W_NS}tbl":
                rows_html = []
                for tr in elem.findall(f"{W_NS}tr"):
                    cells = []
                    for tc in tr.findall(f"{W_NS}tc"):
                        cell_txt = " ".join(
                            "".join(p.itertext()).strip()
                            for p in tc.findall(f".//{W_NS}p")
                            if "".join(p.itertext()).strip()
                        )
                        cells.append(f"<td>{html.escape(cell_txt)}</td>")
                    if cells:
                        rows_html.append("<tr>" + "".join(cells) + "</tr>")
                if rows_html:
                    blocks.append("<table>" + "".join(rows_html) + "</table>")
    except Exception as exc:
        blocks.append(f"<p>读取 Word 文档出错：{html.escape(str(exc))}</p>")

    joined = "\n".join(blocks)
    if "<!-- ANSWER_SPLIT -->" in joined:
        front, back = joined.split("<!-- ANSWER_SPLIT -->", 1)
        content_html = (
            front
            + '<div class="ans-box">'
            + '<button class="ans-btn" onclick="var el=document.getElementById(\'ansBody\');'
            + 'var open=el.style.display===\'block\';el.style.display=open?\'none\':\'block\';'
            + 'this.textContent=open?\'👁️ 点击展开原卷文末参考答案与解析\':\'🙈 收起原卷文末参考答案与解析\';">'
            + "👁️ 点击展开原卷文末参考答案与解析</button>"
            + f'<div id="ansBody" style="display:none;margin-top:14px">{back}</div></div>'
        )
    else:
        content_html = joined

    page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>{html.escape(docx_path.name)}</title>
<style>
  body {{
    margin: 0; padding: 24px 30px 60px;
    background: #fcfaf5; color: #1c1917;
    font-family: "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
    line-height: 1.75; font-size: 14.5px;
  }}
  .paper {{ max-width: 820px; margin: 0 auto; background: #fff; border: 1px solid #e5dfd3; border-radius: 12px; padding: 28px 34px; box-shadow: 0 4px 18px rgba(28,25,23,0.05); }}
  .doc-badge {{ display: inline-block; font-size: 11.5px; font-weight: 700; color: #0f766e; background: #ccfbf1; padding: 3px 9px; border-radius: 999px; margin-bottom: 8px; }}
  h2 {{ font-family: "Noto Serif SC", "Songti SC", serif; font-size: 20px; margin: 14px 0 10px; color: #0f172a; border-bottom: 2px solid #0f766e; padding-bottom: 8px; }}
  h3 {{ font-size: 15.5px; margin: 20px 0 8px; color: #0f766e; background: #f4f1ea; padding: 6px 12px; border-radius: 7px; }}
  p {{ margin: 7px 0; }}
  .q-line {{ margin-top: 14px; font-weight: 600; color: #1c1917; }}
  .q-no {{ color: #0f766e; font-family: Consolas, monospace; margin-right: 4px; }}
  .opt-line {{ margin: 3px 0 3px 20px; color: #44403c; }}
  .opt-k {{ display: inline-block; width: 20px; font-weight: 700; color: #b45309; font-family: Consolas, monospace; }}
  table {{ width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13.5px; }}
  td {{ border: 1px solid #e5dfd3; padding: 7px 10px; }}
  .ans-box {{ margin-top: 26px; padding-top: 18px; border-top: 2px dashed #d6cfc2; }}
  .ans-btn {{ width: 100%; padding: 12px 16px; border-radius: 10px; border: 1px dashed #d97706; background: #fef3c7; color: #92400e; font-weight: 700; font-size: 14px; cursor: pointer; }}
  .ans-btn:hover {{ background: #fde68a; }}
</style>
</head>
<body>
  <div class="paper">
    <span class="doc-badge">Word 原卷排版伴读 · {html.escape(docx_path.name)}</span>
    {content_html}
  </div>
</body>
</html>"""
    return page.encode("utf-8")


class PanVaultRequestHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".pdf": "application/pdf",
    }

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _is_loopback(self) -> bool:
        host = (self.client_address[0] or "").strip()
        return host in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _is_lan_allowed_file(self, fpath: Path) -> bool:
        """LAN 设备仅允许访问工作区目录内文件，或在 user_workspace.json 中已明确挂载的本地资料。"""
        try:
            resolved = fpath.resolve()
        except Exception:
            return False
        try:
            resolved.relative_to(WORKSPACE_ROOT.resolve())
            return True
        except ValueError:
            pass
        if WORKSPACE_STATE_FILE.exists():
            try:
                saved = json.loads(WORKSPACE_STATE_FILE.read_text(encoding="utf-8"))
                for item in saved.get("materials") or []:
                    lp = (item.get("localFilePath") or "").strip()
                    if lp and Path(lp).resolve() == resolved:
                        return True
            except Exception:
                pass
        return False

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/ping":
            self._send_json(200, {"ok": True, "service": "10-pan-vault"})
            return
        if parsed.path == "/api/lan-info":
            lan_ip = get_primary_lan_ip()
            port = self.server.server_address[1]
            self._send_json(200, {
                "ok": True,
                "lanIp": lan_ip,
                "port": port,
                "mobileUrl": f"http://{lan_ip}:{port}{TARGET_PATH}",
                "hubUrl": f"http://{lan_ip}:{port}/index.html",
            })
            return
        if parsed.path == "/api/workspace-state":
            if WORKSPACE_STATE_FILE.exists():
                try:
                    saved = json.loads(WORKSPACE_STATE_FILE.read_text(encoding="utf-8"))
                    self._send_json(200, {"ok": True, "hasState": True, "state": saved})
                    return
                except Exception:
                    pass
            self._send_json(200, {"ok": True, "hasState": False, "state": None})
            return
        if parsed.path == "/api/local-file":
            self._handle_local_file(parsed.query)
            return
        super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/workspace-state":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_body.decode("utf-8"))
                if isinstance(payload, dict) and isinstance(payload.get("materials"), list):
                    DATA_DIR.mkdir(parents=True, exist_ok=True)
                    tmp = WORKSPACE_STATE_FILE.with_suffix(".tmp")
                    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                    tmp.replace(WORKSPACE_STATE_FILE)
                    self._send_json(200, {"ok": True})
                    return
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
                return
            self._send_json(400, {"ok": False, "error": "Invalid state payload"})
            return
        if parsed.path == "/api/scan-folder":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw_body.decode("utf-8"))
            except Exception:
                data = {}
            self._handle_scan_folder(data)
            return
        self._send_json(404, {"ok": False, "error": "Unknown endpoint"})

    def _handle_local_file(self, query_str: str) -> None:
        qs = urllib.parse.parse_qs(query_str)
        raw_path = (qs.get("path") or [""])[0].strip().strip('"').strip("'")
        if not raw_path:
            self._send_json(400, {"ok": False, "error": "缺少文件路径参数 path"})
            return

        fpath = Path(raw_path)
        if not fpath.exists() or not fpath.is_file():
            self._send_json(404, {"ok": False, "error": f"找不到本地文件：{raw_path}"})
            return

        ext = fpath.suffix.lower()
        if ext not in SUPPORTED_EXTS:
            self._send_json(403, {"ok": False, "error": f"暂不支持直读该后缀：{ext}"})
            return

        if not self._is_loopback() and not self._is_lan_allowed_file(fpath):
            self._send_json(403, {"ok": False, "error": "安全策略：局域网设备仅允许读取已挂载到研习台的文件"})
            return

        if ext == ".docx":
            html_bytes = render_docx_to_html(fpath)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if ext in (".txt", ".md"):
            try:
                txt = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                txt = fpath.read_text(encoding="gb18030", errors="replace")
            body = (
                "<!DOCTYPE html><meta charset='utf-8'><body style='margin:0;padding:24px 32px;"
                "background:#fcfaf5;color:#1c1917;font:14.5px/1.8 \"Microsoft YaHei\",sans-serif;"
                f"white-space:pre-wrap;max-width:860px;margin:0 auto'>{html.escape(txt)}</body>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        mime, _ = mimetypes.guess_type(str(fpath))
        if ext == ".pdf":
            mime = "application/pdf"
        mime = mime or "application/octet-stream"

        file_size = fpath.stat().st_size
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            m = re.match(r"bytes=(\d+)-(\d*)", range_header)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else file_size - 1
                end = min(end, file_size - 1)
                if start <= end:
                    chunk_len = end - start + 1
                    self.send_response(206)
                    self.send_header("Content-Type", mime)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                    self.send_header("Content-Length", str(chunk_len))
                    self.send_header("Content-Disposition", "inline")
                    self.end_headers()
                    with open(fpath, "rb") as fp:
                        fp.seek(start)
                        self.wfile.write(fp.read(chunk_len))
                    return

        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(file_size))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", "inline")
        self.end_headers()
        with open(fpath, "rb") as fp:
            while True:
                buf = fp.read(65536)
                if not buf:
                    break
                self.wfile.write(buf)

    def _handle_scan_folder(self, data: dict) -> None:
        if not self._is_loopback():
            self._send_json(403, {"ok": False, "error": "安全策略：仅允许本机扫描本地磁盘目录"})
            return
        raw_dir = str(data.get("folderPath") or "").strip().strip('"').strip("'")
        if not raw_dir:
            self._send_json(400, {"ok": False, "error": "请输入本地文件夹路径"})
            return
        dpath = Path(raw_dir)
        if not dpath.exists():
            self._send_json(404, {"ok": False, "error": f"路径不存在：{raw_dir}"})
            return
        if dpath.is_file():
            dpath = dpath.parent

        found = []
        for root, _, files in os.walk(dpath):
            rel_root = Path(root).relative_to(dpath)
            if len(rel_root.parts) > 5:
                continue
            for fname in sorted(files):
                fp = Path(root) / fname
                ext = fp.suffix.lower()
                if ext not in SUPPORTED_EXTS:
                    continue
                rel_str = str(fp.relative_to(dpath)).replace("\\", "/")
                found.append({
                    "title": fp.name,
                    "localFilePath": str(fp.resolve()),
                    "innerPath": rel_str,
                    "resourceType": SUPPORTED_EXTS[ext],
                    "ext": ext,
                    "sizeBytes": fp.stat().st_size,
                })
                if len(found) >= 200:
                    break
            if len(found) >= 200:
                break

        self._send_json(200, {
            "ok": True,
            "folderName": dpath.name,
            "folderPath": str(dpath.resolve()),
            "files": found,
        })


class ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def get_primary_lan_ip() -> str:
    """Detect primary Wi-Fi / LAN IPv4 (avoids VMware/virtual adapters)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("223.5.5.5", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith(("127.", "198.18.")):
                return ip
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith(("192.168.", "10.", "172.")) and not ip.endswith(".1"):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def is_already_serving(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            pass
    except OSError:
        return False
    url = f"http://127.0.0.1:{port}/api/ping"
    try:
        with urllib.request.urlopen(url, timeout=0.6) as resp:
            return resp.status == 200
    except Exception:
        return False


def pick_port(preferred: int) -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("0.0.0.0", preferred))
            return preferred
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    parser = argparse.ArgumentParser(description="启动 10-pan-vault 云盘研习台")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本地服务端口 (默认 8110)")
    parser.add_argument("--no-open", action="store_true", help="仅启动服务，不自动弹开浏览器")
    parser.add_argument("--local-only", action="store_true", help="仅监听本机 127.0.0.1，不向局域网开放")
    args = parser.parse_args()

    if is_already_serving(args.port):
        url = f"http://127.0.0.1:{args.port}{TARGET_PATH}"
        print(f"[云盘研习台] 服务已在运行：{url}")
        if not args.no_open:
            webbrowser.open(url)
        return

    port = pick_port(args.port)
    bind_host = "127.0.0.1" if args.local_only else "0.0.0.0"
    lan_ip = get_primary_lan_ip()
    url = f"http://127.0.0.1:{port}{TARGET_PATH}"
    lan_url = f"http://{lan_ip}:{port}{TARGET_PATH}"
    hub_url = f"http://127.0.0.1:{port}/index.html"

    handler = functools.partial(PanVaultRequestHandler, directory=str(WORKSPACE_ROOT))
    server = ReusableTCPServer((bind_host, port), handler)

    print("=" * 64)
    print("  10-pan-vault · 云盘研习台（支持电脑 + 手机 + iPad 实时同步）")
    print(f"  本机访问地址     : {url}")
    print(f"  手机/iPad 局域网 : {lan_url}  (连同一 Wi-Fi 直接打开)")
    print(f"  备考指挥中心     : {hub_url}")
    print("  关闭本窗口或按 Ctrl+C 即可停止本地服务")
    print("=" * 64)

    if not args.no_open:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[云盘研习台] 已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
