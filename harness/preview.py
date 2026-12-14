"""UI preview: serves the UI built from the checked commit so an approver can try it before the PR.

Works for static sites and single-page apps (Angular, React, Vue):
- The build folder is found automatically (`dist/<app>/browser`, `dist`, `build`, `out`, ...) or set in
  `.buildroom/preview.json`.
- Unknown paths without a file extension fall back to `index.html`, so client-side routes deep-link.
- `<base href>` is rewritten to the preview link, so a build made for `/` still loads its assets.
- The page runs in a sandbox (opaque origin). A small script injected first gives it in-memory
  `localStorage`/`sessionStorage` (optionally seeded, e.g. a demo login) and answers API calls from
  demo data (mocks), so dashboards show realistic dummy data without a backend.
- Only the build's own pages are listed: a page whose file, or any file in its folder, changed between the
  base commit and the checked commit. No match means no preview; if the diff cannot be read, all pages are listed.
  Built apps (changes in `src/`, pages in `dist/`) list their routes with `only_routes`.

`.buildroom/preview.json` (optional, committed on the run branch, synthetic data only):
{
  "root": "dist/my-app/browser",          # build folder, relative to the repo
  "entry": "/dashboard",                   # route opened first
  "routes": ["/dashboard", "/employees"],  # routes listed in the page picker
  "only_routes": true,                     # list just these routes (skips page scan and diff matching)
  "storage": {"localStorage": {"token": "demo"}},
  "mocks": [{"method": "GET", "url": "*/api/employees*", "status": 200, "delay_ms": 300, "body": [...]}]
}
Mock `url` is a glob (`*` = anything) matched against the full URL, path+query or path.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from .policy import HarnessError
from .repo import capture_changed_files, head_sha

LINK_TTL_SECONDS = 3600
HEAD_CHECK_SECONDS = 5
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_CONFIG_BYTES = 2 * 1024 * 1024
MAX_PAGES = 50
MAX_MOCKS = 500
MAX_LINKS = 200
CONFIG_PATH = ".buildroom/preview.json"
ROOT_CANDIDATES = ("dist", "build", "out", "public", "www", ".")
SKIP_DIRS = {"node_modules", ".git", "src", "tests", "test", "coverage", ".venv", "venv"}

# Opaque-origin sandbox: no access to the dashboard origin, session or API. CORS is open because module
# scripts and fetches from an opaque origin are cross-origin; the content is read-only and token-gated.
HEADERS = {
    "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-modals allow-popups",
    "Access-Control-Allow-Origin": "*",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

# Explicit types: the OS registry (Windows) can map .js to text/plain, which browsers refuse for modules.
MEDIA_TYPES = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json", ".map": "application/json",
    ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml", ".png": "image/png",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".avif": "image/avif", ".ico": "image/x-icon", ".woff": "font/woff", ".woff2": "font/woff2",
    ".ttf": "font/ttf", ".otf": "font/otf", ".txt": "text/plain; charset=utf-8", ".xml": "application/xml",
    ".wasm": "application/wasm", ".mp4": "video/mp4", ".webm": "video/webm",
}

BASE_TAG = re.compile(r"<base\b[^>]*>", re.IGNORECASE)
HEAD_TAG = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
PREVIEW_PATH = re.compile(r"^/preview/([A-Za-z0-9_-]+)(/.*)?$")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

SHIM = """(function(){var C=%s;
function mem(seed){var d={};Object.keys(seed||{}).forEach(function(k){d[k]=String(seed[k])});return{
getItem:function(k){return Object.prototype.hasOwnProperty.call(d,k)?d[k]:null},
setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},clear:function(){d={}},
key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}}
["localStorage","sessionStorage"].forEach(function(n){var seed=(C.storage||{})[n]||{},s=null;
try{s=window[n];s.getItem("x")}catch(e){s=null}
if(!s){Object.defineProperty(window,n,{value:mem(seed),configurable:true})}
else{Object.keys(seed).forEach(function(k){s.setItem(k,String(seed[k]))})}});
var M=(C.mocks||[]).map(function(m){var re=new RegExp("^"+String(m.url).split("*").map(function(p){
return p.replace(/[.+?^${}()|[\\]\\\\]/g,"\\\\$&")}).join(".*")+"$");return{m:m,re:re}});
function find(method,url){var u;try{u=new URL(url,document.baseURI)}catch(e){return null}
var keys=[u.href,u.pathname+u.search,u.pathname];for(var i=0;i<M.length;i++){var x=M[i];
if(String(x.m.method||"GET").toUpperCase()!==String(method||"GET").toUpperCase())continue;
for(var j=0;j<keys.length;j++){if(x.re.test(keys[j]))return x.m}}return null}
function text(m){return typeof m.body==="string"?m.body:JSON.stringify(m.body===undefined?null:m.body)}
var of=window.fetch;if(of){window.fetch=function(input,init){var isReq=typeof Request!=="undefined"&&input instanceof Request;
var method=(init&&init.method)||(isReq?input.method:"GET"),url=isReq?input.url:String(input),m=find(method,url);
if(!m)return of.apply(this,arguments);return new Promise(function(res){setTimeout(function(){
res(new Response(text(m),{status:m.status||200,headers:{"Content-Type":"application/json"}}))},m.delay_ms||0)})}}
var X=XMLHttpRequest.prototype,oo=X.open,os=X.send;
function def(o,k,v){Object.defineProperty(o,k,{value:v,configurable:true})}
X.open=function(method,url){this.__brm=find(method,url);this.__bru=url;return oo.apply(this,arguments)};
X.send=function(){var m=this.__brm;if(!m)return os.apply(this,arguments);var x=this,b=text(m);
setTimeout(function(){def(x,"readyState",4);def(x,"status",m.status||200);def(x,"statusText","OK");
def(x,"responseURL",new URL(x.__bru,document.baseURI).href);def(x,"responseText",b);
def(x,"response",x.responseType==="json"?JSON.parse(b):b);
x.getAllResponseHeaders=function(){return"content-type: application/json\\r\\n"};
x.getResponseHeader=function(h){return String(h).toLowerCase()==="content-type"?"application/json":null};
x.dispatchEvent(new Event("readystatechange"));x.dispatchEvent(new ProgressEvent("load"));
x.dispatchEvent(new ProgressEvent("loadend"))},m.delay_ms||0)};})();"""


class PreviewNotFound(Exception):
    """The link is unknown/expired, the workspace moved, or the file is not servable."""


@dataclass
class _Link:
    run_id: str
    sha: str
    workspace: Path
    root: Path
    config: dict[str, Any]
    expires: float
    head_checked: float = field(default=0.0)


def _load_config(workspace: Path) -> tuple[dict[str, Any], str | None]:
    path = workspace / CONFIG_PATH
    if not path.is_file():
        return {}, None
    if path.stat().st_size > MAX_CONFIG_BYTES:
        return {}, f"{CONFIG_PATH} is larger than {MAX_CONFIG_BYTES // 1024} KB."
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {}, f"{CONFIG_PATH} is not valid JSON: {e}"
    if not isinstance(raw, dict):
        return {}, f"{CONFIG_PATH} must be a JSON object."
    mocks = [m for m in raw.get("mocks") or [] if isinstance(m, dict) and isinstance(m.get("url"), str)][:MAX_MOCKS]
    storage = raw.get("storage") if isinstance(raw.get("storage"), dict) else {}
    storage = {k: v for k, v in storage.items() if k in ("localStorage", "sessionStorage") and isinstance(v, dict)}
    routes = [r for r in raw.get("routes") or [] if isinstance(r, str)][:MAX_PAGES]
    config = {"mocks": mocks, "storage": storage, "routes": routes}
    for key in ("root", "entry"):
        if isinstance(raw.get(key), str):
            config[key] = raw[key]
    if isinstance(raw.get("only_routes"), bool):
        config["only_routes"] = raw["only_routes"]
    return config, None


def _inside(base: Path, rel: str) -> Path | None:
    """Resolve `rel` under `base`, refusing traversal, absolute paths and dot files/folders."""
    if not rel or "\\" in rel or "\x00" in rel:
        return None
    parts = PurePosixPath(rel).parts
    if not parts or PurePosixPath(rel).is_absolute() or any(p.startswith(".") for p in parts):
        return None
    target = (base / Path(*parts)).resolve()
    return target if target.is_relative_to(base.resolve()) else None


def _find_root(workspace: Path) -> Path | None:
    """The build folder: the shallowest index.html under the usual output folders (newest wins on ties).
    Without a build folder the repo root is used, so static pages in several app folders are all listed."""
    for name in ROOT_CANDIDATES:
        top = workspace if name == "." else workspace / name
        if not top.is_dir():
            continue
        if (top / "index.html").is_file():
            return top
        found: list[tuple[int, float, Path]] = []
        for depth_glob in ("*/index.html", "*/*/index.html"):
            for f in top.glob(depth_glob):
                rel = f.relative_to(workspace).parts
                if any(p in SKIP_DIRS or p.startswith(".") for p in rel[:-1]):
                    continue
                found.append((len(rel), -f.stat().st_mtime, f.parent))
            if found:
                break
        if found:
            return workspace if name == "." else sorted(found)[0][2]
    return None


def _routes(config: dict[str, Any]) -> list[str]:
    return list(dict.fromkeys(r.strip("/") or "index.html" for r in config.get("routes", [])))


def _pages(root: Path, config: dict[str, Any], keep: Callable[[str], bool] | None = None) -> list[str]:
    pages = [p for p in _routes(config) if keep is None or keep(p)]
    for f in sorted(root.rglob("*.html")):
        if len(pages) >= MAX_PAGES:
            break
        rel = f.relative_to(root).as_posix()
        if (not any(p.startswith(".") or p in SKIP_DIRS for p in rel.split("/")) and rel not in pages
                and (keep is None or keep(rel))):
            pages.append(rel)
    return pages[:MAX_PAGES]


def _changed_paths(workspace: Path, run: dict[str, Any], sha: str) -> set[str] | None:
    """Repo paths the build changed (base...sha), or None when the diff cannot be read."""
    base = ((run.get("data") or {}).get("repo_profile") or {}).get("base_sha")
    if not base and run.get("base_branch"):
        base = f"origin/{run['base_branch']}"
    if not base:
        return None
    try:
        files = capture_changed_files(workspace, base, sha)
    except HarnessError:
        return None
    return {p for f in files for p in (f["path"], f.get("from")) if p}


def _in_build(page: str, prefix: str, changed: set[str]) -> bool:
    """The page file changed, or a file in its folder did (pages at the repo root need their own file)."""
    path = prefix + page
    folder = PurePosixPath(path).parent.as_posix()
    return path in changed or (folder != "." and any(c.startswith(folder + "/") for c in changed))


# Scales fixed-width pages (e.g. a 1440px design) down to the frame width; only vertical scrolling remains.
FIT_STYLE = "<style>html{overflow-x:hidden!important}</style>"
FIT_SCRIPT = """(function(){var d=document.documentElement,t=0;
function fit(){d.style.zoom="";var b=document.body,w=Math.max(d.scrollWidth,b?b.scrollWidth:0),c=d.clientWidth;
if(c&&w>c+1)d.style.zoom=String(c/w)}
function later(){clearTimeout(t);t=setTimeout(fit,100)}
addEventListener("load",fit);addEventListener("resize",later);
document.addEventListener("DOMContentLoaded",function(){fit();
new MutationObserver(later).observe(document.body,{childList:true,subtree:true})})})();"""


def _inject(html: str, base_href: str, config: dict[str, Any]) -> str:
    payload = json.dumps({"storage": config.get("storage", {}), "mocks": config.get("mocks", [])})
    payload = payload.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    head = f'<base href="{base_href}">{FIT_STYLE}<script>{SHIM % payload}</script><script>{FIT_SCRIPT}</script>'
    html = BASE_TAG.sub("", html)
    match = HEAD_TAG.search(html)
    if match:
        return html[:match.end()] + head + html[match.end():]
    return head + html


class PreviewServer:
    def __init__(self, workspaces_dir: Path) -> None:
        self.workspaces_dir = workspaces_dir
        self._links: dict[str, _Link] = {}
        self._lock = threading.Lock()

    def info(self, run: dict[str, Any], checks: dict[str, Any] | None) -> dict[str, Any]:
        if not checks or not checks.get("passed") or not checks.get("sha"):
            return {"available": False, "reason": "The quality checks have not passed for this build yet."}
        sha = str(checks["sha"])
        workspace = self.workspaces_dir / run["id"]
        if head_sha(workspace) != sha:
            return {"available": False, "sha": sha,
                    "reason": "The workspace is no longer on the checked commit. Run the quality checks again."}
        config, problem = _load_config(workspace)
        if problem:
            return {"available": False, "sha": sha, "reason": problem}
        if "root" in config:
            wanted = config["root"].strip("/")
            root = workspace if wanted in ("", ".") else _inside(workspace, wanted)
            if root is None or not (root / "index.html").is_file():
                return {"available": False, "sha": sha, "reason": f"No index.html in '{config['root']}'."}
        else:
            root = _find_root(workspace)
            if root is None:
                return {"available": False, "sha": sha,
                        "reason": "No built UI found (no index.html in dist, build or out). Make sure the "
                                  "repo has a build script, or set \"root\" in " + CONFIG_PATH + "."}
        if config.get("only_routes") and config["routes"]:
            pages, scoped = _routes(config), True
        else:
            changed = _changed_paths(workspace, run, sha)
            scoped = changed is not None
            rel = root.relative_to(workspace).as_posix()
            prefix = "" if rel == "." else rel + "/"
            pages = _pages(root, config, None if changed is None else lambda p: _in_build(p, prefix, changed))
            if scoped and not pages:
                reason = "This build did not change any UI pages."
                if prefix:
                    reason += f' For a built app, list its routes with "only_routes": true in {CONFIG_PATH}.'
                return {"available": False, "sha": sha, "reason": reason}
        wanted = (config.get("entry") or "").strip("/")
        entry = wanted if wanted in pages else ("index.html" if "index.html" in pages or not pages else pages[0])
        token = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            self._links = {k: v for k, v in self._links.items() if v.expires > now}
            if len(self._links) >= MAX_LINKS:
                oldest = min(self._links, key=lambda k: self._links[k].expires)
                del self._links[oldest]
            self._links[token] = _Link(run["id"], sha, workspace, root.resolve(), config,
                                       now + LINK_TTL_SECONDS, now)
        return {
            "available": True, "sha": sha, "root": root.relative_to(workspace).as_posix() or ".",
            "pages": pages, "entry": entry, "url": f"/preview/{token}/", "expires_in": LINK_TTL_SECONDS,
            "mocks": len(config.get("mocks", [])), "scoped": scoped,
        }

    def evidence_url(self, url: str, run_id: str, sha: str | None) -> tuple[str, str]:
        """Where a UI criterion was observed: ('preview', url with the token redacted) for a preview link of this
        run on the checked commit, or ('local', url) for a server on the reviewer's machine."""
        parts = urlsplit(url.strip())
        try:
            host, port = parts.hostname, parts.port
        except ValueError:
            host, port = None, None
        if parts.scheme not in ("http", "https") or not host:
            raise HarnessError(f"ui_evidence url '{url[:120]}' is not an http(s) URL.")
        netloc = (f"[{host}]" if ":" in host else host) + (f":{port}" if port else "")
        match = PREVIEW_PATH.match(parts.path)
        if match:
            with self._lock:
                link = self._links.get(match.group(1))
            if link is None or link.run_id != run_id:
                raise HarnessError("Unknown or expired preview link in ui_evidence. Call get_ui_preview again and "
                                   "check the criterion in the new link.")
            if not sha or link.sha != sha:
                raise HarnessError("The preview link shows another commit than the one that passed the checks. "
                                   "Call get_ui_preview again.")
            # The token is a live read grant: never store it in events or the dashboard.
            path = "/preview/<redacted>" + (match.group(2) or "/")
            return "preview", urlunsplit((parts.scheme, netloc, path, parts.query, parts.fragment))
        if host in LOCAL_HOSTS:
            return "local", urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        raise HarnessError("ui_evidence url must be the get_ui_preview link (or a page under it), or a "
                           "localhost URL when no preview is available.")

    def _link(self, token: str) -> _Link:
        now = time.time()
        with self._lock:
            link = self._links.get(token)
            if link is None or link.expires <= now:
                self._links.pop(token, None)
                raise PreviewNotFound("This preview link has expired. Reopen the preview from the dashboard.")
            if now - link.head_checked < HEAD_CHECK_SECONDS:
                return link
        if head_sha(link.workspace) != link.sha:
            with self._lock:
                self._links.pop(token, None)
            raise PreviewNotFound("The workspace moved to another commit. Reopen the preview from the dashboard.")
        link.head_checked = now
        return link

    def file(self, token: str, path: str) -> tuple[bytes, str]:
        link = self._link(token)
        rel = path.strip("/") or "index.html"
        target = _inside(link.root, rel)
        if target is None:
            raise PreviewNotFound("File not found.")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file() and not PurePosixPath(rel).suffix:
            target = link.root / "index.html"  # client-side route: let the app's router handle it
        if not target.is_file() or target.stat().st_size > MAX_FILE_BYTES:
            raise PreviewNotFound("File not found.")
        suffix = target.suffix.lower()
        media_type = MEDIA_TYPES.get(suffix, "application/octet-stream")
        data = target.read_bytes()
        if suffix in (".html", ".htm"):
            html = data.decode("utf-8", errors="replace")
            folder = target.parent.relative_to(link.root).as_posix()
            # Apps that set <base href> expect the build root; plain pages resolve links from their own folder.
            sub = "" if folder == "." or BASE_TAG.search(html) else quote(folder) + "/"
            data = _inject(html, f"/preview/{token}/{sub}", link.config).encode("utf-8")
        return data, media_type
