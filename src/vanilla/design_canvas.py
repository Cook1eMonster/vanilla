"""Vanilla Studio Visual Canvas: Design Inspiration (<=3 sites), Image-Sequence Animations,
Interactive Figma-Style Browser Mockup & Annotation Server, and Kanban Roadmap Board.

Zero external JS/CDN dependencies — pure self-contained HTML5/CSS/Canvas served locally
on 127.0.0.1 so the user can reflect at their own pace, drag/resize blocks, draw sketches,
drop numbered comment pins, preview 01/02/03... animation sequences, and click "Save for Agent".
"""

from __future__ import annotations

import base64
import html
import json
import mimetypes
import re
import threading
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from vanilla.config import VanillaConfig, vanilla_home
from vanilla.lanes import parse_queue
from vanilla.tools.clock import clock_now

MAX_INSPIRATION_SITES = 3
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
SEQ_NUM_RE = re.compile(r"(\d+)")

INSPIRATION_CATALOG: dict[str, list[dict[str, str]]] = {
    "default": [
        {"name": "Dribbble", "url": "https://dribbble.com", "why": "Visual style, palettes, typography & modern UI polish"},
        {"name": "Mobbin", "url": "https://mobbin.com", "why": "Real shipped web & mobile user flows screen-by-screen"},
        {"name": "Awwwards", "url": "https://www.awwwards.com", "why": "Modern layouts, micro-interactions & motion inspiration"},
    ],
    "dashboard": [
        {"name": "Dribbble", "url": "https://dribbble.com/tags/dashboard", "why": "Clean data hierarchy, cards & status visuals"},
        {"name": "Mobbin", "url": "https://mobbin.com", "why": "Proven SaaS navigation, tables & filter flows"},
        {"name": "Refero", "url": "https://refero.design", "why": "Real production web app screens & layout patterns"},
    ],
    "mobile": [
        {"name": "Dribbble", "url": "https://dribbble.com/tags/mobile", "why": "Fresh mobile visual craft & component ideas"},
        {"name": "Mobbin", "url": "https://mobbin.com", "why": "Complete iOS & Android flows from top apps"},
        {"name": "Screenlane", "url": "https://screenlane.com", "why": "Focused mobile UI patterns (onboarding, modals, nav)"},
    ],
    "animation": [
        {"name": "Dribbble", "url": "https://dribbble.com/tags/animation", "why": "Micro-interactions, transitions & motion timing"},
        {"name": "Awwwards", "url": "https://www.awwwards.com/websites/animation/", "why": "High-craft web motion & scroll choreography"},
        {"name": "LottieFiles", "url": "https://lottiefiles.com/featured", "why": "Lightweight vector UI animations & timing curves"},
    ],
}


def recommend_design_sites(topic: str = "") -> list[dict[str, str]]:
    """Return at most 3 high-signal UI inspiration sites (Dribbble first + 2 topic-matched)."""
    low = (topic or "").lower()
    if any(w in low for w in ("animat", "motion", "transition", "scroll", "parallax", "micro")):
        picks = INSPIRATION_CATALOG["animation"]
    elif any(w in low for w in ("mobile", "ios", "android", "phone", "app")):
        picks = INSPIRATION_CATALOG["mobile"]
    elif any(w in low for w in ("dashboard", "table", "admin", "saas", "hospital", "schedule", "kanban")):
        picks = INSPIRATION_CATALOG["dashboard"]
    else:
        picks = INSPIRATION_CATALOG["default"]
    return list(picks[:MAX_INSPIRATION_SITES])


@dataclass
class AnimationSequence:
    folder: str
    frames: list[str]
    motion_description: str
    fps: int = 4
    effect: str = "fade"  # none | fade | slide | zoom | spring
    loop: bool = True


def detect_animation_sequence(
    folder: Path,
    *,
    motion_description: str = "",
    fps: int = 4,
    effect: str = "fade",
) -> AnimationSequence:
    """Scan a folder of numbered frames (01.png, 02.png, 03.png...) in natural numeric order."""
    resolved = folder.expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Animation folder does not exist: {resolved}")

    def _sort_key(p: Path) -> tuple[int, str]:
        m = SEQ_NUM_RE.search(p.stem)
        return (int(m.group(1)) if m else 999_999, p.name.lower())

    frames = [
        p
        for p in sorted(resolved.iterdir(), key=_sort_key)
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    ]
    if not frames:
        raise ValueError(
            f"No image frames ({', '.join(sorted(IMAGE_EXTS))}) found in {resolved}. "
            "Name frames in sequence like 01.png, 02.png, 03.png."
        )
    return AnimationSequence(
        folder=str(resolved),
        frames=[str(p) for p in frames],
        motion_description=motion_description.strip() or "Smooth transition between sequential frames.",
        fps=max(1, min(60, fps)),
        effect=effect,
    )


@dataclass
class MockupBlock:
    id: str
    label: str
    kind: str = "card"  # header | sidebar | card | button | table | chart
    x: int = 40
    y: int = 40
    w: int = 240
    h: int = 120


@dataclass
class MockupSpec:
    slug: str
    title: str
    goal: str
    screens: list[str] = field(default_factory=lambda: ["Home"])
    blocks: list[MockupBlock] = field(default_factory=list)
    animation: AnimationSequence | None = None
    inspiration_sites: list[dict[str, str]] = field(default_factory=list)


def studio_mockups_dir(
    home: Path | None = None, *, project_slug: str | None = None
) -> Path:
    base = home or vanilla_home()
    d = (
        base / "projects" / project_slug / "studio" / "mockups"
        if project_slug
        else base / "studio" / "mockups"
    )
    d.mkdir(parents=True, exist_ok=True)
    return d


def _default_blocks(title: str) -> list[MockupBlock]:
    return [
        MockupBlock("b-nav", f"{title} — Top Bar", "header", 24, 20, 792, 56),
        MockupBlock("b-side", "Navigation / Filters", "sidebar", 24, 92, 180, 380),
        MockupBlock("b-main", "Primary Workspace Card", "card", 220, 92, 596, 220),
        MockupBlock("b-sec", "Secondary Details / List", "table", 220, 328, 390, 144),
        MockupBlock("b-cta", "Primary Action Button", "button", 626, 328, 190, 64),
    ]


def _encode_frame_data_uri(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    mime = mime or "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def render_figma_canvas_html(spec: MockupSpec, *, save_endpoint: str = "/api/save") -> str:
    """Render a self-contained Figma-style interactive HTML mockup & animation canvas."""
    blocks = spec.blocks or _default_blocks(spec.title)
    sites = spec.inspiration_sites or recommend_design_sites(spec.title + " " + spec.goal)
    blocks_json = json.dumps([asdict(b) for b in blocks])

    anim_payload: dict[str, Any] | None = None
    if spec.animation:
        encoded_frames = []
        for fpath in spec.animation.frames[:30]:
            p = Path(fpath)
            if p.is_file() and p.stat().st_size <= 2_500_000:
                encoded_frames.append({"name": p.name, "src": _encode_frame_data_uri(p)})
        anim_payload = {
            "motion": spec.animation.motion_description,
            "fps": spec.animation.fps,
            "effect": spec.animation.effect,
            "frames": encoded_frames,
        }
    anim_json = json.dumps(anim_payload)
    sites_html = "".join(
        f'<a class="chip" href="{html.escape(s["url"])}" target="_blank" rel="noopener">'
        f'{html.escape(s["name"])} — {html.escape(s["why"])}</a>'
        for s in sites[:MAX_INSPIRATION_SITES]
    )

    safe_title = html.escape(spec.title)
    safe_goal = html.escape(spec.goal)
    safe_slug = html.escape(spec.slug)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Vanilla Studio Canvas — {safe_title}</title>
<style>
  :root {{ color-scheme: light dark; --bg: #0f172a; --panel: #1e293b; --border: #334155; --fg: #f8fafc; --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e; }}
  * {{ box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }}
  body {{ margin: 0; background: var(--bg); color: var(--fg); display: grid; grid-template-rows: auto 1fr; height: 100vh; }}
  header {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; padding: 10px 16px; background: var(--panel); border-bottom: 1px solid var(--border); }}
  header h1 {{ font-size: 16px; margin: 0 12px 0 0; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
  button, select {{ background: #0f172a; color: var(--fg); border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; cursor: pointer; font-size: 13px; }}
  button.active {{ border-color: var(--accent); background: #0c4a6e; }}
  button.primary {{ background: var(--ok); color: #052e16; font-weight: 600; border-color: var(--ok); }}
  main {{ display: grid; grid-template-columns: 1fr 320px; overflow: hidden; }}
  .stage-wrap {{ position: relative; overflow: auto; padding: 20px; display: flex; flex-direction: column; gap: 14px; align-items: center; }}
  .canvas-board {{ position: relative; width: 840px; height: 520px; background: #111827; border: 1px solid var(--border); border-radius: 12px; box-shadow: 0 12px 32px rgba(0,0,0,.35); overflow: hidden; }}
  .block {{ position: absolute; border: 1.5px solid #475569; border-radius: 8px; background: rgba(30,41,59,.88); padding: 8px 10px; cursor: move; user-select: none; }}
  .block:hover {{ border-color: var(--accent); }}
  .block .lbl {{ font-size: 13px; font-weight: 600; }}
  .block .kind {{ font-size: 11px; color: var(--muted); }}
  .resize-handle {{ position: absolute; right: 2px; bottom: 2px; width: 12px; height: 12px; cursor: nwse-resize; background: var(--accent); border-radius: 2px; opacity: .7; }}
  #drawLayer {{ position: absolute; inset: 0; pointer-events: none; }}
  #drawLayer.drawing {{ pointer-events: auto; cursor: crosshair; }}
  .pin {{ position: absolute; width: 24px; height: 24px; border-radius: 50%; background: #f59e0b; color: #111; font-weight: 700; font-size: 12px; display: grid; place-items: center; transform: translate(-50%,-50%); cursor: pointer; box-shadow: 0 2px 8px rgba(0,0,0,.5); }}
  aside {{ background: var(--panel); border-left: 1px solid var(--border); padding: 14px; overflow-y: auto; display: flex; flex-direction: column; gap: 12px; }}
  aside h2 {{ font-size: 13px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin: 0; }}
  .chip {{ display: block; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; color: var(--accent); text-decoration: none; font-size: 12px; margin-bottom: 6px; }}
  textarea {{ width: 100%; min-height: 76px; background: #0f172a; color: var(--fg); border: 1px solid var(--border); border-radius: 6px; padding: 8px; font-size: 13px; }}
  .anim-box {{ width: 840px; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px; }}
  .anim-frame {{ width: 100%; max-height: 300px; object-fit: contain; border-radius: 6px; transition: opacity .25s ease, transform .25s ease; }}
  .status {{ font-size: 12px; color: var(--ok); }}
</style>
</head>
<body>
<header>
  <h1>Vanilla Studio — {safe_title}</h1>
  <div class="toolbar">
    <button id="modeSelect" class="active">Move / Resize</button>
    <button id="modePin">Drop Pin</button>
    <button id="modeDraw">Draw Sketch</button>
    <button id="addBlock">+ Add Block</button>
    <button id="clearDraw">Clear Sketch</button>
    <button id="saveBtn" class="primary">Save Feedback for Agent</button>
    <span id="statusMsg" class="status"></span>
  </div>
</header>
<main>
  <section class="stage-wrap">
    <div style="width:840px;font-size:13px;color:var(--muted);"><strong>Goal:</strong> {safe_goal} — Take your time reflecting, dragging blocks, drawing, and pinning notes. Click <em>Save Feedback for Agent</em> when ready.</div>
    <div id="board" class="canvas-board">
      <canvas id="drawLayer" width="840" height="520"></canvas>
    </div>
    <div id="animSection" class="anim-box" style="display:none;"></div>
  </section>
  <aside>
    <div>
      <h2>Inspiration (Max 3 Sites)</h2>
      {sites_html}
    </div>
    <div>
      <h2>Pinned Annotations</h2>
      <div id="pinList" style="font-size:12px;color:var(--muted);">Click "Drop Pin" then click anywhere on the canvas.</div>
    </div>
    <div>
      <h2>Reflection & Motion Notes</h2>
      <textarea id="notes" placeholder="Describe layout tweaks, feel, or desired animation motion/effects..."></textarea>
    </div>
  </aside>
</main>
<script>
const SLUG = {json.dumps(safe_slug)};
const SAVE_URL = {json.dumps(save_endpoint)};
let blocks = {blocks_json};
let pins = [];
let mode = "select";
const board = document.getElementById("board");
const canvas = document.getElementById("drawLayer");
const ctx = canvas.getContext("2d");
ctx.strokeStyle = "#38bdf8"; ctx.lineWidth = 2.5; ctx.lineCap = "round";

function setMode(m) {{
  mode = m;
  ["Select","Pin","Draw"].forEach(k => document.getElementById("mode"+k).classList.toggle("active", k.toLowerCase()===m));
  canvas.classList.toggle("drawing", m === "draw");
}}
document.getElementById("modeSelect").onclick = () => setMode("select");
document.getElementById("modePin").onclick = () => setMode("pin");
document.getElementById("modeDraw").onclick = () => setMode("draw");
document.getElementById("clearDraw").onclick = () => ctx.clearRect(0,0,canvas.width,canvas.height);
document.getElementById("addBlock").onclick = () => {{
  const lbl = prompt("Block label (e.g. Search Bar, Pricing Card):", "New Component");
  if (!lbl) return;
  blocks.push({{id: "b-"+Date.now(), label: lbl, kind: "card", x: 60, y: 60, w: 220, h: 100}});
  renderBlocks();
}};

function renderBlocks() {{
  board.querySelectorAll(".block").forEach(el => el.remove());
  blocks.forEach((b, idx) => {{
    const el = document.createElement("div");
    el.className = "block";
    el.style.cssText = `left:${{b.x}}px;top:${{b.y}}px;width:${{b.w}}px;height:${{b.h}}px;`;
    el.innerHTML = `<div class="lbl"></div><div class="kind">${{b.kind}}</div><div class="resize-handle"></div>`;
    el.querySelector(".lbl").textContent = b.label;
    el.ondblclick = () => {{
      const next = prompt("Rename block:", b.label);
      if (next) {{ b.label = next; renderBlocks(); }}
    }};
    el.onmousedown = (e) => {{
      if (mode !== "select") return;
      const resizing = e.target.classList.contains("resize-handle");
      const sx = e.clientX, sy = e.clientY, ox = b.x, oy = b.y, ow = b.w, oh = b.h;
      const onMove = (ev) => {{
        if (resizing) {{ b.w = Math.max(80, ow + ev.clientX - sx); b.h = Math.max(40, oh + ev.clientY - sy); }}
        else {{ b.x = Math.max(0, ox + ev.clientX - sx); b.y = Math.max(0, oy + ev.clientY - sy); }}
        el.style.left = b.x+"px"; el.style.top = b.y+"px"; el.style.width = b.w+"px"; el.style.height = b.h+"px";
      }};
      const onUp = () => {{ window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", onUp); }};
      window.addEventListener("mousemove", onMove); window.addEventListener("mouseup", onUp);
    }};
    board.insertBefore(el, canvas);
  }});
}}

function renderPins() {{
  board.querySelectorAll(".pin").forEach(el => el.remove());
  const list = document.getElementById("pinList");
  list.innerHTML = "";
  pins.forEach((p, idx) => {{
    const dot = document.createElement("div");
    dot.className = "pin"; dot.style.left = p.x+"px"; dot.style.top = p.y+"px"; dot.textContent = String(idx+1);
    dot.title = p.comment; board.appendChild(dot);
    const row = document.createElement("div");
    row.style.marginBottom = "6px";
    row.textContent = `#${{idx+1}} (${{Math.round(p.x)}},${{Math.round(p.y)}}): ${{p.comment}}`;
    list.appendChild(row);
  }});
}}

board.addEventListener("click", (e) => {{
  if (mode !== "pin") return;
  const rect = board.getBoundingClientRect();
  const comment = prompt("Annotation note for this spot:");
  if (!comment) return;
  pins.push({{x: e.clientX - rect.left, y: e.clientY - rect.top, comment}});
  renderPins();
}});

let drawing = false;
canvas.addEventListener("mousedown", (e) => {{ if (mode !== "draw") return; drawing = true; const r = canvas.getBoundingClientRect(); ctx.beginPath(); ctx.moveTo(e.clientX-r.left, e.clientY-r.top); }});
canvas.addEventListener("mousemove", (e) => {{ if (!drawing) return; const r = canvas.getBoundingClientRect(); ctx.lineTo(e.clientX-r.left, e.clientY-r.top); ctx.stroke(); }});
window.addEventListener("mouseup", () => {{ drawing = false; }});

document.getElementById("saveBtn").onclick = async () => {{
  const payload = {{
    slug: SLUG,
    blocks,
    pins,
    notes: document.getElementById("notes").value,
    sketch_png: canvas.toDataURL("image/png"),
  }};
  const st = document.getElementById("statusMsg");
  try {{
    const res = await fetch(SAVE_URL, {{method: "POST", headers: {{"Content-Type": "application/json"}}, body: JSON.stringify(payload)}});
    st.textContent = res.ok ? "Saved for Vanilla agent!" : "Save failed ("+res.status+")";
  }} catch (err) {{
    st.textContent = "Offline file mode — copy notes into terminal.";
  }}
}};

const anim = {anim_json};
if (anim && anim.frames && anim.frames.length) {{
  const box = document.getElementById("animSection");
  box.style.display = "block";
  box.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
    <strong>Animation Preview (${{anim.frames.length}} frames • effect: ${{anim.effect}})</strong>
    <div><button id="playAnim">Play / Pause</button> <label style="font-size:12px;">FPS: <input id="fpsSlider" type="range" min="1" max="24" value="${{anim.fps}}" /></label></div>
  </div>
  <div style="font-size:12px;color:var(--muted);margin-bottom:8px;">Motion spec: ${{anim.motion}}</div>
  <img id="animImg" class="anim-frame" src="${{anim.frames[0].src}}" alt="frame" />
  <div id="frameCap" style="font-size:12px;color:var(--muted);margin-top:6px;"></div>`;
  let idx = 0, playing = true, timer = null;
  const img = document.getElementById("animImg"), cap = document.getElementById("frameCap");
  const show = () => {{ img.src = anim.frames[idx].src; cap.textContent = `Frame ${{idx+1}}/${{anim.frames.length}}: ${{anim.frames[idx].name}}`; }};
  const tick = () => {{ if (timer) clearInterval(timer); const fps = Number(document.getElementById("fpsSlider").value)||4; timer = setInterval(() => {{ if (!playing) return; idx = (idx+1)%anim.frames.length; show(); }}, 1000/fps); }};
  document.getElementById("playAnim").onclick = () => {{ playing = !playing; }};
  document.getElementById("fpsSlider").oninput = tick;
  show(); tick();
}}
renderBlocks();
</script>
</body>
</html>
"""


def write_mockup_artifact(
    spec: MockupSpec, *, home: Path | None = None, project_slug: str | None = None
) -> dict[str, str]:
    """Write the interactive mockup HTML + JSON spec into the project's isolated Studio mockups folder."""
    slug = re.sub(r"[^a-z0-9-]+", "-", spec.slug.lower()).strip("-") or "mockup"
    spec.slug = slug
    out_dir = studio_mockups_dir(home, project_slug=project_slug) / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "index.html"
    spec_path = out_dir / "spec.json"
    html_path.write_text(render_figma_canvas_html(spec), encoding="utf-8")
    spec_path.write_text(json.dumps(asdict(spec), indent=2) + "\n", encoding="utf-8")
    return {"dir": str(out_dir), "html": str(html_path), "spec": str(spec_path)}


def start_canvas_server(
    mockup_dir: Path, *, host: str = "127.0.0.1", port: int = 0
) -> tuple[ThreadingHTTPServer, str, threading.Thread]:
    """Serve the interactive Figma-style mockup page locally and capture user annotations on POST /api/save."""
    html_file = mockup_dir / "index.html"
    feedback_file = mockup_dir / "feedback.json"

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # keep terminal clean

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                body = html_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/feedback":
                data = feedback_file.read_bytes() if feedback_file.exists() else b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            if self.path != "/api/save":
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 10_000_000))
            try:
                payload = json.loads(raw.decode("utf-8"))
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return
            payload["saved_at"] = clock_now()["local_iso"]
            feedback_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    server = ThreadingHTTPServer((host, port), _Handler)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, url, thread


def read_mockup_feedback(
    slug: str, *, home: Path | None = None, project_slug: str | None = None
) -> dict[str, Any]:
    """Read saved user feedback (blocks, numbered pins, notes, sketch) for a mockup slug."""
    clean_slug = re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-") or "mockup"
    mdir = studio_mockups_dir(home, project_slug=project_slug) / clean_slug
    fb_file = mdir / "feedback.json"
    if not fb_file.exists():
        return {
            "slug": clean_slug,
            "has_feedback": False,
            "message": (
                f"No saved feedback yet for '{clean_slug}'. "
                "The user may still be reflecting in the browser — wait until they click 'Save Feedback for Agent'."
            ),
        }
    data = json.loads(fb_file.read_text(encoding="utf-8"))
    # Omit huge base64 PNG from concise agent summaries while noting whether a sketch exists.
    has_sketch = bool(data.get("sketch_png"))
    summary = {k: v for k, v in data.items() if k != "sketch_png"}
    summary["has_feedback"] = True
    summary["has_sketch"] = has_sketch
    summary["feedback_file"] = str(fb_file)
    return summary


def start_html_file_server(
    html_file: Path, *, host: str = "127.0.0.1", port: int = 0
) -> tuple[ThreadingHTTPServer, str, threading.Thread]:
    """Serve a single self-contained HTML artifact (e.g. Kanban board) on a local URL."""

    class _StaticHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html", f"/{html_file.name}"):
                body = html_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    server = ThreadingHTTPServer((host, port), _StaticHandler)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, url, thread


def render_kanban_board_html(cfg: VanillaConfig, *, home: Path | None = None) -> Path:
    """Generate a live visual Kanban Board HTML showing lane queues, Coordinator inbox, and done counts."""
    from vanilla.studio import list_coordinator_inbox

    resolved_home = home or vanilla_home()
    pslug = cfg.project_slug()
    inbox = list_coordinator_inbox(project_slug=pslug, home=resolved_home)
    backlog_cards = [
        f'<div class="card"><strong>{html.escape(t["title"])}</strong><div class="meta">OpenSpec: {html.escape(t["slug"])} ({len(t.get("tasks") or [])} tasks)</div></div>'
        for t in inbox
        if t.get("status") == "pending"
    ]
    ready_cards: list[str] = []
    done_total = 0
    for lane in cfg.lanes:
        qpath = Path(lane.folder).expanduser() / lane.queue_file
        items, done_count, _mal = parse_queue(qpath)
        done_total += done_count
        for it in items[:15]:
            ready_cards.append(
                f'<div class="card"><strong>[{html.escape(lane.name)}] {html.escape(it.item_id)}</strong>'
                f'<div class="meta">{html.escape(it.kind)} • {html.escape(it.model or "default")}</div>'
                f'<div class="desc">{html.escape(it.description[:140])}</div></div>'
            )

    proj_name = html.escape(cfg.project.name if cfg.project else "Vanilla Factory")
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Vanilla Kanban — {proj_name}</title>
<style>
  body {{ margin:0; font-family: system-ui, sans-serif; background:#0f172a; color:#f8fafc; padding:20px; }}
  h1 {{ margin:0 0 16px; font-size:20px; }}
  .cols {{ display:grid; grid-template-columns:repeat(3,1fr); gap:16px; }}
  .col {{ background:#1e293b; border:1px solid #334155; border-radius:10px; padding:12px; min-height:360px; }}
  .col h2 {{ margin:0 0 12px; font-size:14px; text-transform:uppercase; color:#94a3b8; }}
  .card {{ background:#0f172a; border:1px solid #334155; border-radius:8px; padding:10px; margin-bottom:10px; }}
  .meta {{ font-size:11px; color:#38bdf8; margin-top:4px; }}
  .desc {{ font-size:12px; color:#cbd5e1; margin-top:4px; }}
</style></head><body>
<h1>Vanilla Roadmap & Kanban Board — {proj_name}</h1>
<div class="cols">
  <div class="col"><h2>Studio OpenSpec Inbox ({len(backlog_cards)})</h2>{''.join(backlog_cards) or '<div class="desc">No pending OpenSpec handoffs.</div>'}</div>
  <div class="col"><h2>Atomic Lane Queues ({len(ready_cards)})</h2>{''.join(ready_cards) or '<div class="desc">All lane queues clear.</div>'}</div>
  <div class="col"><h2>Shipped / Done ({done_total})</h2><div class="card"><strong>{done_total} completed queue item(s)</strong><div class="meta">Each passed Code Simplification → Code Review → CI.</div></div></div>
</div></body></html>
"""
    out = (
        resolved_home / "projects" / pslug / "studio" / "kanban.html"
        if pslug
        else resolved_home / "studio" / "kanban.html"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out
