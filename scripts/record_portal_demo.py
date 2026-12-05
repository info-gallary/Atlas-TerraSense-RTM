"""Record the TerraSense portal part of the software demo.

    python scripts/record_portal_demo.py FRAMES_DIR      (record_gui_demo.py calls this for you)

1. Starts the TerraSense workspace on a free local port. The workspace starts its own MCP server,
   so the portal is driven exactly as a user would run it.
2. Opens it in headless Chrome or Edge (RTM_BROWSER to choose) through the DevTools protocol and
   drives it with real mouse and keyboard input: the MCP tools dialog, the terrain layers, site
   placement, the decision brief with its evidence trail, the MCP activity log and the 3D view.
3. After every step the browser captures the page, so every pixel of the portal is real output.
   Frames and meta.jsonl use the same format as the QGIS capture, and record_gui_demo.py adds the
   pointer, captions and zooms to both parts in one pass.

Needs the TerraSense requirements plus `websockets` (installed with uvicorn[standard]).
"""
import asyncio
import base64
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

LW, LH, DPR, FPS = 1536, 864, 1.5, 30   # same logical size and scale as the QGIS capture
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_FRAMES = 3000
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_browser():
    for path in [os.environ.get("RTM_BROWSER")] + BROWSERS + [shutil.which("chrome"), shutil.which("msedge")]:
        if path and os.path.exists(path):
            return path
    sys.exit("no Chrome or Edge found - set RTM_BROWSER to the browser executable")


def wait_http(url, timeout=60.0):
    t = time.time()
    while time.time() - t < timeout:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                return json.loads(r.read())
        except Exception:  # noqa: BLE001 - not up yet
            time.sleep(0.25)
    raise RuntimeError("timed out waiting for " + url)


class CDP:
    """The few DevTools protocol calls the recording needs, over one page websocket."""

    def __init__(self, ws):
        self.ws, self.n, self.pending = ws, 0, {}
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            fut = self.pending.pop(msg.get("id"), None)
            if fut is None:
                continue
            if "error" in msg:
                fut.set_exception(RuntimeError("{}: {}".format(msg["error"].get("message"), msg["error"].get("data", ""))))
            else:
                fut.set_result(msg.get("result", {}))

    async def send(self, method, **params):
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        return await fut

    async def js(self, expression):
        r = await self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError("page script failed: {}\n{}".format(expression[:120], r["exceptionDetails"]))
        return r["result"].get("value")


def ease(t):
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def focus(r, pad=22, minw=1060, bottom=0.17):
    """A 16:9 zoom box around r (logical px), kept inside the frame; None when it would be the full frame."""
    x, y, w, h = r
    x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
    h *= 1 + bottom
    ww = max(w, h * 16 / 9, minw)
    hh = ww * 9 / 16
    if ww >= LW - 1:
        return None
    cx, cy = x + w / 2, y + h / 2
    return [round(min(max(cx - ww / 2, 0), LW - ww), 1), round(min(max(cy - hh / 2, 0), LH - hh), 1),
            round(ww, 1), round(hh, 1)]


def union(*rs):
    x0, y0 = min(r[0] for r in rs), min(r[1] for r in rs)
    x1, y1 = max(r[0] + r[2] for r in rs), max(r[1] + r[3] for r in rs)
    return [x0, y0, x1 - x0, y1 - y0]


async def record(cdp, out, log):
    S = {"cursor": (LW * 0.46, LH * 0.56), "click": 0, "cap": None, "zoom": None, "mark": None,
         "n": 0, "buttons": 0}
    meta = open(os.path.join(out, "meta.jsonl"), "w", encoding="utf-8")
    meta.write(json.dumps({"head": {"lw": LW, "lh": LH, "dpr": DPR, "w": round(LW * DPR), "h": round(LH * DPR)}}) + "\n")

    async def shoot():
        shot = await cdp.send("Page.captureScreenshot", format="jpeg", quality=93, optimizeForSpeed=True)
        with open(os.path.join(out, "f%05d.jpg" % S["n"]), "wb") as f:
            f.write(base64.b64decode(shot["data"]))
        meta.write(json.dumps({"f": S["n"], "c": [round(S["cursor"][0], 1), round(S["cursor"][1], 1)],
                               "k": S["click"], "cap": S["cap"], "z": S["zoom"], "m": S["mark"]}) + "\n")
        S["click"], S["mark"] = 0, None
        S["n"] += 1
        if S["n"] >= MAX_FRAMES:
            raise RuntimeError("frame limit reached")

    async def mouse(kind, **extra):
        x, y = S["cursor"]
        await cdp.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, modifiers=0, **extra)

    async def hold(sec):
        for _ in range(max(1, int(round(sec * FPS)))):
            await shoot()

    async def move(to, frames=24, arc=True):
        x0, y0 = S["cursor"]
        x1, y1 = to
        lift = min(36.0, math.hypot(x1 - x0, y1 - y0) * 0.08) if arc else 0.0
        for i in range(1, frames + 1):
            t = ease(i / frames)
            S["cursor"] = (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t - math.sin(math.pi * t) * lift)
            if S["buttons"]:
                await mouse("mouseMoved", button="left", buttons=1)
            else:
                await mouse("mouseMoved", button="none", buttons=0)
            await shoot()

    async def click():
        await mouse("mousePressed", button="left", buttons=1, clickCount=1)
        await mouse("mouseReleased", button="left", buttons=0, clickCount=1)
        S["click"] = 1

    async def key(name, code):
        for kind in ("rawKeyDown", "keyUp"):
            await cdp.send("Input.dispatchKeyEvent", type=kind, key=name, code=name,
                           windowsVirtualKeyCode=code, nativeVirtualKeyCode=code)

    async def until(expression, limit=8.0):
        frames = 0
        while not await cdp.js(expression):
            await shoot()
            frames += 1
            if frames > limit * FPS:
                log("gave up waiting for", expression)
                return False
        return True

    async def rect(selector):
        return await cdp.js("(() => { const r = document.querySelector(%s).getBoundingClientRect();"
                            " return [r.left, r.top, r.width, r.height]; })()" % json.dumps(selector))

    async def at(selector, fx=0.5, fy=0.5):
        x, y, w, h = await rect(selector)
        return (x + w * fx, y + h * fy)

    async def scroll_panel(top_js, frames=30):
        """Glide the decision panel's own scrollbar to `top_js` (an expression for the target)."""
        start = await cdp.js("document.getElementById('decision').scrollTop")
        target = await cdp.js("(() => { const p = document.getElementById('decision');"
                              " return Math.max(0, Math.min(p.scrollHeight - p.clientHeight, %s)); })()" % top_js)
        for i in range(1, frames + 1):
            await cdp.js("document.getElementById('decision').scrollTop = %f" % (start + (target - start) * ease(i / frames)))
            await shoot()

    async def scroll_page(top_js, frames=30):
        """Glide the page itself, e.g. far enough for the sticky decision panel to pin to the top."""
        start = await cdp.js("document.scrollingElement.scrollTop")
        target = await cdp.js("(() => { const e = document.scrollingElement;"
                              " return Math.max(0, Math.min(e.scrollHeight - innerHeight, %s)); })()" % top_js)
        for i in range(1, frames + 1):
            await cdp.js("document.scrollingElement.scrollTop = %f" % (start + (target - start) * ease(i / frames)))
            await shoot()

    def into_view(selector, margin=24):
        """Scroll target that brings `selector` fully inside the decision panel."""
        return ("(() => { const p = document.getElementById('decision'), e = document.querySelector(%s);"
                " const pr = p.getBoundingClientRect(), er = e.getBoundingClientRect();"
                " const bottom = Math.min(pr.bottom, innerHeight), top = Math.max(pr.top, 0);"
                " if (er.bottom + %d > bottom) return p.scrollTop + er.bottom + %d - bottom;"
                " if (er.top - %d < top) return p.scrollTop + er.top - %d - top;"
                " return p.scrollTop; })()" % (json.dumps(selector), margin, margin, margin, margin))

    def cap(kicker, text, top=False):
        """Lower-third caption; top=True moves it up when the scene's controls sit low on screen."""
        S["cap"] = [kicker, text] + (["top"] if top else [])

    def site_count():
        return "document.querySelectorAll('#site-list .site-row').length"

    # 1 ---- the portal
    await mouse("mouseMoved", button="none", buttons=0)
    cap("TERRASENSE PORTAL", "The plugin's terrain engine as a local web portal - no QGIS needed")
    await hold(1.2)
    await move(await at("#map", 0.56, 0.48), 46)
    await hold(0.9)
    cap("TERRASENSE PORTAL", "Bundled synthetic Ladakh DEM (225 km², 25 m) - or point it at your own GeoTIFFs")
    await move(await at("#map", 0.36, 0.66), 40)
    await hold(1.4)

    # 2 ---- it is an MCP client
    conn, nav = await rect(".connection"), await rect("#tools-nav")
    cap("MCP CONNECTED", "The portal is an MCP client: every map, figure and brief is a tool call to the TerraSense server",
        top=True)
    # from just above the MCP Tools item down to the connection status, leaving room for the caption
    S["zoom"] = focus([0, nav[1] - 120, conn[0] + conn[2], conn[1] + conn[3] - nav[1] + 120], bottom=0)
    await move((conn[0] + 26, conn[1] + conn[3] / 2), 40)
    await hold(1.4)
    await move(await at("#call-count"), 30)
    await hold(1.3)

    # 3 ---- the MCP tools
    await move(await at("#tools-nav", 0.35), 14)
    await click()
    await until("document.getElementById('tools-dialog').open")
    S["zoom"] = focus(await rect("#tools-dialog"), bottom=0.22)
    S["mark"] = "mcp_tools"
    cap("7 MCP TOOLS", "Inspect, profile, screen and render terrain - the same tools any MCP-capable AI agent can call")
    await hold(0.6)
    n_tools = await cdp.js("document.querySelectorAll('#tool-list summary').length")
    for i in range(n_tools):
        await move(await at("#tool-list details:nth-child(%d) summary" % (i + 1), 0.18), 9, arc=False)
        await hold(0.12)
    screen_i = await cdp.js("[...document.querySelectorAll('#tool-list summary')].findIndex((s) => /screening/i.test(s.textContent)) + 1")
    if screen_i:
        await move(await at("#tool-list details:nth-child(%d) summary" % screen_i, 0.2), 14)
        await click()
        await hold(1.8)

    # 4 ---- connecting an agent
    await move(await at("#tab-connect"), 22)
    await click()
    cap("CONNECT AN AGENT", "Add the server to any MCP client and its agent gets the same seven tools, on your machine")
    await until("!document.getElementById('connect').hidden")
    await move(await at("#connect-config", 0.4, 0.45), 26)
    await hold(2.2)
    await move(await at("#tools-dialog [data-close]"), 26)
    await click()
    await until("!document.getElementById('tools-dialog').open")
    S["zoom"] = None

    # 5 ---- terrain layers
    cap("TERRAIN LAYERS", "Slope, then the screening mask - each one rendered by the render_terrain_layer tool", top=True)
    for layer in ("slope", "screening"):
        await move(await at("[data-layer=%s]" % layer), 30)
        await click()
        await until("document.querySelector('[data-layer=%s]').getAttribute('aria-pressed') === 'true'" % layer)
        await move(await at("#map", 0.5, 0.42), 30)
        await hold(1.1)

    # 6 ---- candidate sites
    cap("CANDIDATE SITES", "Place sites on the map - screen_survey_sites checks each against both limits", top=True)
    for fx, fy in ((0.3, 0.62), (0.63, 0.4)):
        await scroll_panel(into_view("#add-site"), 18)
        await move(await at("#add-site"), 28)
        before = await cdp.js(site_count())
        await click()
        await until("document.getElementById('add-site').classList.contains('armed')")
        await hold(0.3)
        await move(await at("#map-world", fx, fy), 34)
        await click()
        await until("%s > %d" % (site_count(), before))
        await hold(1.0)

    # 7 ---- the decision brief
    await scroll_panel("0", 24)
    S["zoom"] = focus(union(await rect("#objective"), await rect("#generate"), await rect(".result-heading")),
                      minw=1000, bottom=0.3)
    cap("AGENTIC DECISION SUPPORT", "Generate the brief: the portal gathers the evidence through MCP tool calls and drafts a recommendation")
    await move(await at("#objective", 0.4), 30)
    await click()
    await cdp.js("document.getElementById('objective').focus()")
    await key("ArrowDown", 40)
    await hold(0.7)
    await move(await at("#generate", 0.35), 24)
    await click()
    await until("!document.getElementById('export').hidden")
    await hold(1.2)

    # 8 ---- the evidence trail
    cap("EVIDENCE TRAIL", "The brief cites the MCP calls behind each figure - TerraSense recommends, you decide",
        top=True)
    await scroll_page("document.getElementById('decision').getBoundingClientRect().top + scrollY - 16", 30)
    await scroll_panel(into_view("#trail", 70), 40)
    S["zoom"] = focus(await rect("#trail"), minw=1000, bottom=0)
    S["mark"] = "evidence_trail"
    rows = await cdp.js("document.querySelectorAll('#trail li').length")
    for i in range(rows):
        await move(await at("#trail li:nth-child(%d)" % (i + 1), 0.55), 22)
        await hold(0.7)
    await move(await at(".trail-note", 0.5), 22)
    await hold(1.6)

    # 9 ---- the activity log
    S["zoom"] = None
    await scroll_page("0", 30)
    await move(await at("#tools-nav", 0.35), 36)
    await click()
    await until("document.getElementById('tools-dialog').open")
    await move(await at("#tab-activity"), 22)
    await click()
    await until("document.querySelectorAll('#activity-list li').length > 0")
    S["zoom"] = focus(await rect("#tools-dialog"), bottom=0.22)
    cap("MCP ACTIVITY LOG", "Every tool call with its inputs and run time: an auditable record, like any agent run")
    S["mark"] = "mcp_activity"
    for i in (1, 2, 3, 5):
        await move(await at("#activity-list li:nth-child(%d)" % i, 0.6), 16)
        await hold(0.45)
    await hold(1.2)
    await move(await at("#tools-dialog [data-close]"), 26)
    await click()
    await until("!document.getElementById('tools-dialog').open")
    S["zoom"] = None

    # 10 ---- 3D terrain
    cap("3D TERRAIN", "The sample_terrain_mesh tool feeds the perspective view - drag to rotate")
    await move(await at("#perspective"), 34)
    await click()
    await until("(() => { const c = document.getElementById('mesh'); if (c.hidden || !c.width) return false;"
                " return c.getContext('2d').getImageData(c.width / 2 | 0, c.height / 2 | 0, 1, 1).data[3] > 0; })()", 10)
    await move(await at("#map", 0.42, 0.55), 26)
    await hold(0.5)
    await mouse("mousePressed", button="left", buttons=1, clickCount=1)
    S["buttons"] = 1
    x0, y0 = S["cursor"]
    await move((x0 + 300, y0 - 10), 96, arc=False)
    await mouse("mouseReleased", button="left", buttons=0, clickCount=1)
    S["buttons"] = 0
    await hold(1.8)

    meta.close()
    log("portal frames", S["n"])


async def main_async(out):
    import websockets

    log_f = open(os.path.join(out, "portal.log"), "w", encoding="utf-8")

    def log(*a):
        log_f.write(" ".join(str(x) for x in a) + "\n")
        log_f.flush()

    port = free_port()
    app = subprocess.Popen([sys.executable, "-m", "terrasense.app", "--port", str(port)], cwd=ROOT,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = tempfile.mkdtemp(prefix="rtm_portal_browser_")
    browser = None
    try:
        wait_http("http://127.0.0.1:%d/api/session" % port)
        browser = subprocess.Popen([find_browser(), "--headless=new", "--remote-debugging-port=0",
                                    "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check",
                                    "--hide-scrollbars", "--force-color-profile=srgb", "--mute-audio",
                                    "--window-size=%d,%d" % (LW, LH), "about:blank"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        marker = os.path.join(profile, "DevToolsActivePort")
        t = time.time()
        while not os.path.exists(marker) or os.path.getsize(marker) == 0:
            if time.time() - t > 30:
                raise RuntimeError("the browser did not open its DevTools port")
            time.sleep(0.1)
        debug_port = int(open(marker).read().split()[0])
        pages = [p for p in wait_http("http://127.0.0.1:%d/json/list" % debug_port) if p["type"] == "page"]
        async with websockets.connect(pages[0]["webSocketDebuggerUrl"], max_size=None) as ws:
            cdp = CDP(ws)
            await cdp.send("Page.enable")
            await cdp.send("Runtime.enable")
            await cdp.send("Emulation.setDeviceMetricsOverride", width=LW, height=LH, deviceScaleFactor=DPR,
                           mobile=False)
            await cdp.send("Page.navigate", url="http://127.0.0.1:%d/" % port)
            t = time.time()
            ready = ("document.readyState === 'complete' && document.fonts.status === 'loaded'"
                     " && !document.getElementById('generate').disabled"
                     " && document.getElementById('map-image').complete"
                     " && document.getElementById('map-image').naturalWidth > 0"
                     " && document.querySelector('#profile-chart svg') !== null")
            while not await cdp.js("(() => { try { return %s; } catch (e) { return false; } })()" % ready):
                if time.time() - t > 60:
                    raise RuntimeError("the portal did not finish loading")
                await asyncio.sleep(0.2)
            await asyncio.sleep(1.8)  # let the activity counter pick up the start-up calls
            t = time.time()
            await record(cdp, out, log)
            log("wall", round(time.time() - t, 1), "s")
            cdp.reader.cancel()
    finally:
        log_f.close()
        if browser is not None:
            browser.terminate()
        app.terminate()
        for proc in (browser, app):
            if proc is not None:
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out = os.path.abspath(sys.argv[1])
    os.makedirs(out, exist_ok=True)
    asyncio.run(main_async(out))
    print("portal capture:", open(os.path.join(out, "portal.log"), encoding="utf-8").read().strip())


if __name__ == "__main__":
    main()
