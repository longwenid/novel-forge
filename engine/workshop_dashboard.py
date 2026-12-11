# -*- coding: utf-8 -*-
"""Novel Forge Three.js 工坊看板生成器与本地实时服务（零模型额度）。

支持两种形态（共用同一份自包含 Three.js 前端资产 `assets/workshop-dashboard.html`）：
1. 离线静态快照：将最新 `workshop-state.json` 注入 `<reports_dir>/workshop-dashboard.html`，双击即开；
2. 本地实时 HTTP 服务：`--serve [--port 0] [--bg]`，在 `http://127.0.0.1:<port>/` 提供实时 `/api/state` 轮询，
   并自动复用同项目已存活的服务进程（元数据写入 `<reports_dir>/workshop-server.json`）。
"""
import argparse
import http.server
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = ENGINE_DIR.parent
TEMPLATE_PATH = PLUGIN_ROOT / "assets" / "workshop-dashboard.html"
STATE_PLACEHOLDER = "/*__WORKSHOP_INITIAL_STATE__*/null"

sys.path.insert(0, str(ENGINE_DIR))
from config_loader import load_config  # noqa: E402
import workshop_telemetry as wt  # noqa: E402


def render_dashboard_html(cfg, state: dict = None) -> Path:
    """将最新状态注入离线自包含 Three.js 模板，写入 `<reports_dir>/workshop-dashboard.html`。"""
    if state is None:
        _, state = wt.load_or_scan_state(str(cfg.root))
    out_path = wt.dashboard_path_for(cfg)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not TEMPLATE_PATH.exists():
        raise FileNotFoundError(f"找不到看板前端模板：{TEMPLATE_PATH}")
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    # 防注入：所有 "<" 一律转义为 \u003c（覆盖 </script> 闭合、<!-- 注释及 script 双重转义吞页变体）
    payload = json.dumps(state, ensure_ascii=False).replace("<", "\\u003c")
    if STATE_PLACEHOLDER in tpl:
        html = tpl.replace(STATE_PLACEHOLDER, payload, 1)
    else:
        html = tpl
    wt.atomic_replace_text(out_path, html)
    return out_path


def _check_existing_server(meta_path: Path, expected_project: str = ""):
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if expected_project:
            # meta 缺 project 字段同样视为不可信（不可复用可能绑定旧项目的服务）
            mp = str(meta.get("project") or "").strip()
            if not mp or Path(mp).resolve() != Path(expected_project).resolve():
                return None
        url = meta.get("url", "").rstrip("/")
        if not url:
            return None
        with urllib.request.urlopen(url + "/api/health", timeout=0.8) as resp:
            if resp.status == 200:
                return meta
    except Exception:
        pass
    return None


def _pick_free_port(preferred: int = 0) -> int:
    if preferred and preferred > 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_background_server(cfg, port: int = 0) -> dict:
    """后台启动（或复用已存活的）本地实时看板服务并返回元数据。"""
    meta_path = wt.server_meta_path_for(cfg)
    alive = _check_existing_server(meta_path, expected_project=str(cfg.root))
    if alive:
        return alive

    chosen_port = _pick_free_port(port)
    cmd = [
        sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
        "--project", str(cfg.root), "--serve", "--port", str(chosen_port),
    ]
    kwargs = {
        "cwd": str(cfg.root),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        CREATE_NO_WINDOW = 0x08000000
        DETACHED_PROCESS = 0x00000008
        kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)

    # 等待就绪（至多 3 秒）
    for _ in range(30):
        time.sleep(0.1)
        alive = _check_existing_server(meta_path, expected_project=str(cfg.root))
        if alive:
            return alive
    return {"url": f"http://127.0.0.1:{chosen_port}/", "port": chosen_port, "pid": 0}


def serve_forever(cfg, port: int = 0):
    chosen_port = _pick_free_port(port)
    meta_path = wt.server_meta_path_for(cfg)
    state_file = wt.state_path_for(cfg)
    url = f"http://127.0.0.1:{chosen_port}/"

    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"url": url, "port": chosen_port, "pid": os.getpid(), "project": cfg.root.as_posix()}
    wt._atomic_write_json(meta_path, meta)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send(self, code, ctype, body_bytes):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body_bytes)))
            self.end_headers()
            self.wfile.write(body_bytes)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                try:
                    _, st = wt.read_live_state(str(cfg.root))
                    st["server_url"] = url
                    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
                    # 防注入：所有 "<" 一律转义为 \u003c（覆盖 </script> 闭合、<!-- 注释及 script 双重转义吞页变体）
                    payload = json.dumps(st, ensure_ascii=False).replace("<", "\\u003c")
                    html = tpl.replace(STATE_PLACEHOLDER, payload, 1) if STATE_PLACEHOLDER in tpl else tpl
                    self._send(200, "text/html; charset=utf-8", html.encode("utf-8"))
                except Exception as e:
                    self._send(500, "text/plain; charset=utf-8", str(e).encode("utf-8"))
                return
            if path == "/api/state":
                try:
                    if state_file.exists():
                        data = json.loads(state_file.read_text(encoding="utf-8"))
                        wt._refresh_running_elapsed(data)
                    else:
                        _, data = wt.load_or_scan_state(str(cfg.root))
                    data["server_url"] = url
                    self._send(200, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self._send(500, "application/json; charset=utf-8", json.dumps({"error": str(e)}).encode("utf-8"))
                return
            if path == "/api/chapter":
                try:
                    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    vol = int((qs.get("volume") or ["1"])[0])
                    ch = int((qs.get("chapter") or ["1"])[0])
                    data = wt.read_chapter_prose(str(cfg.root), vol, ch)
                    self._send(200, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self._send(500, "application/json; charset=utf-8", json.dumps({"ok": False, "error": str(e)}).encode("utf-8"))
                return
            if path == "/api/health":
                self._send(200, "application/json; charset=utf-8", json.dumps({"ok": True, **meta}).encode("utf-8"))
                return
            self._send(404, "text/plain; charset=utf-8", b"Not Found")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", chosen_port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


def main():
    ap = argparse.ArgumentParser(description="Novel Forge Three.js 工坊看板生成与实时服务")
    ap.add_argument("--project", default=None)
    ap.add_argument("--serve", action="store_true", help="启动本地实时看板 HTTP 服务")
    ap.add_argument("--bg", action="store_true", help="配合 --serve 在后台启动并立即返回 URL")
    ap.add_argument("--port", type=int, default=0, help="监听端口（0=自动分配空闲端口）")
    ap.add_argument("--open", action="store_true", help="自动在默认浏览器打开看板")
    ap.add_argument("--json", action="store_true", help="输出结构化 JSON")
    a = ap.parse_args()

    cfg = load_config(a.project)
    _, st = wt.load_or_scan_state(str(cfg.root))

    if a.serve and not a.bg:
        if a.open:
            chosen = _pick_free_port(a.port)
            threading.Timer(0.5, lambda: webbrowser.open(f"http://127.0.0.1:{chosen}/")).start()
            serve_forever(cfg, chosen)
        else:
            serve_forever(cfg, a.port)
        return

    server_info = None
    if a.serve and a.bg:
        server_info = start_background_server(cfg, a.port)
        st["server_url"] = server_info.get("url", "")
        # 与 MCP 端同款契约：工作流运行中严禁写回 state，避免读取时刻的旧快照覆盖 tracker 最新 flush
        if (st.get("active_run") or {}).get("status") != "running":
            wt._atomic_write_json(wt.state_path_for(cfg), st)

    html_path = render_dashboard_html(cfg, st)
    if a.open:
        target = server_info["url"] if server_info else html_path.as_uri()
        webbrowser.open(target)

    book = st.get("book") or {}
    tok = st.get("tokens") or {}
    out_obj = {
        "dashboard_html": html_path.as_posix(),
        "dashboard_rel": cfg.rel_posix(html_path),
        "state_json": wt.state_path_for(cfg).as_posix(),
        "server_url": server_info.get("url", "") if server_info else "",
        "overall_progress_pct": book.get("overall_progress_pct", 0.0),
        "completed_chapters": book.get("completed_chapters", 0),
        "planned_chapters": book.get("planned_chapters", 0),
        "accounting_mode": tok.get("accounting_mode", "deterministic_estimate"),
        "cumulative_tokens": tok.get("cumulative_total", 0),
        "cumulative_cache_read": tok.get("cumulative_cache_read", 0),
        "savings_pct": tok.get("savings_pct", 0.0),
    }
    sys.stdout.reconfigure(encoding="utf-8")
    if a.json:
        print(json.dumps(out_obj, ensure_ascii=False, indent=2))
    else:
        print(f"工坊看板快照：{html_path.as_posix()}")
        if out_obj["server_url"]:
            print(f"实时看板服务：{out_obj['server_url']}")
        print(
            f"整体进度：{out_obj['completed_chapters']}/{out_obj['planned_chapters']} 章"
            f"（{out_obj['overall_progress_pct']}%）｜累计 Token：{out_obj['cumulative_tokens']:,}｜省耗：{out_obj['savings_pct']}%"
        )


if __name__ == "__main__":
    main()
