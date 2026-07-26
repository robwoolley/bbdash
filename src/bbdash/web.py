"""Local web dashboard (R7): `bbdash serve` — a single auto-refreshing page
plus a JSON API, both reading the exact same bbdash.remote.collect_merged()
every other interface uses. Binds to localhost by default (R7.2) — this is a
passive read-only viewer, not meant to be exposed on a network.

Requires the optional `web` extra (`uv sync --extra web` /
`pip install bbdash[web]`); imported lazily by `bbdash serve` so the base
CLI never pays for FastAPI/uvicorn.
"""

from __future__ import annotations

import os

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from bbdash.remote import collect_merged

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

app = FastAPI(title="BitBake Dashboard")
app.state.default_roots: list[str] | None = None
app.state.default_no_procfs: bool = False


@app.get("/api/snapshot")
def api_snapshot(
    request: Request,
    root: list[str] | None = Query(None),
    level: int = 2,
    host: list[str] | None = Query(None),
    all_hosts: bool = False,
    no_procfs: bool | None = Query(None),
) -> JSONResponse:
    """Same Snapshot schema as `bbdash --json list`/the MCP tools, merged
    across any requested remote hosts (host_errors is attached only when
    non-empty, same convention as the MCP list_builds tool)."""
    roots = root or request.app.state.default_roots or [os.getcwd()]
    effective_no_procfs = (
        no_procfs if no_procfs is not None else request.app.state.default_no_procfs
    )
    snap, host_errors = collect_merged(
        roots, level=level, no_procfs=effective_no_procfs, host_names=host, all_hosts=all_hosts,
    )
    doc = snap.to_dict()
    if host_errors:
        doc["host_errors"] = host_errors
    return JSONResponse(doc)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return _INDEX_HTML


def run(
    roots: list[str] | None = None,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    no_procfs: bool = False,
) -> None:
    import uvicorn

    if roots:
        app.state.default_roots = roots
    app.state.default_no_procfs = no_procfs
    uvicorn.run(app, host=host, port=port, log_level="warning")


_INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>BitBake Dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root {
    color-scheme: light dark;
    --bg: #ffffff; --fg: #1a1a1a; --muted: #6b6b6b; --border: #e2e2e2;
    --row-hover: #f5f5f5; --mono: ui-monospace, "SF Mono", Consolas, monospace;
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #14181f; --fg: #e8e8e8; --muted: #9a9a9a; --border: #2b313c;
            --row-hover: #1c212a; }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--fg);
    font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
  }
  header { padding: 16px 20px; border-bottom: 1px solid var(--border);
           display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  header h1 { font-size: 16px; margin: 0; font-weight: 600; }
  header .meta { color: var(--muted); font-size: 12px; margin-left: auto; }
  main { padding: 0 20px 40px; }
  table { border-collapse: collapse; width: 100%; margin-top: 16px; }
  th { text-align: left; font-size: 11px; text-transform: uppercase; letter-spacing: .04em;
       color: var(--muted); padding: 6px 10px; border-bottom: 1px solid var(--border); }
  td { padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
  tr.build-row { cursor: pointer; }
  tr.build-row:hover { background: var(--row-hover); }
  .mono { font-family: var(--mono); font-size: 12.5px; }
  .state { font-weight: 600; padding: 1px 8px; border-radius: 10px; font-size: 12px; }
  .state-running, .state-parsing { background: #1f8a3a22; color: #1f8a3a; }
  .state-finished { background: #2563eb22; color: #2563eb; }
  .state-failed { background: #dc262622; color: #dc2626; }
  .state-stale-lock { background: #d9770622; color: #d97706; }
  .state-idle-server { background: #0891b222; color: #0891b2; }
  .state-unknown { background: #6b728022; color: #6b7280; }
  .shared-marker { color: var(--muted); cursor: help; }
  .detail { display: none; background: var(--row-hover); }
  .detail.open { display: table-row; }
  .detail td { padding: 14px 18px 20px; }
  .detail dl { display: grid; grid-template-columns: max-content 1fr; gap: 4px 12px; margin: 0 0 12px; }
  .detail dt { color: var(--muted); }
  .detail dd { margin: 0; }
  .section-title { font-size: 11px; text-transform: uppercase; letter-spacing: .04em;
                   color: var(--muted); margin: 14px 0 6px; }
  .empty { color: var(--muted); padding: 24px 10px; }
  .gap { color: var(--muted); }
  code.err { color: #dc2626; display: block; font-family: var(--mono); font-size: 12px; }
  #error-banner { display: none; background: #dc262622; color: #dc2626;
                  padding: 8px 20px; font-size: 13px; }
</style>
</head>
<body>
<header>
  <h1>BitBake Dashboard</h1>
  <span class="meta" id="meta">loading…</span>
</header>
<div id="error-banner"></div>
<main>
  <table id="builds-table">
    <thead><tr id="head-row"></tr></thead>
    <tbody id="builds-body"></tbody>
  </table>
</main>
<script>
const REFRESH_MS = 3000;
let expanded = new Set();

function esc(s) {
  const d = document.createElement('div');
  d.textContent = s ?? '';
  return d.innerHTML;
}

function stateClass(state) { return 'state state-' + state; }

function renderConfig(cfg) {
  const rows = [
    ['MACHINE', cfg.machine], ['DISTRO', cfg.distro],
    ['BB_NUMBER_THREADS', cfg.bb_number_threads], ['PARALLEL_MAKE', cfg.parallel_make],
    ['TMPDIR', cfg.tmpdir], ['SSTATE_DIR', cfg.sstate_dir], ['DL_DIR', cfg.dl_dir],
  ];
  return rows.map(([k, v]) =>
    `<dt>${k}</dt><dd class="mono">${v ? esc(v) : '<span class="gap">n/a</span>'}</dd>`
  ).join('');
}

function renderWorkers(workers) {
  if (!workers || !workers.length) return '';
  const rows = workers.map(w => {
    const tasks = (w.tasks || []).map(t => `${esc(t.recipe)}:${esc(t.task)}`).join(', ') || '-';
    return `<tr><td class="mono">${w.pid}</td><td>${w.cpu_pct ?? '-'}</td><td class="mono">${tasks}</td></tr>`;
  }).join('');
  return `<div class="section-title">Workers</div>
    <table><thead><tr><th>PID</th><th>CPU%</th><th>Task</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
}

function renderRecentTasks(tasks) {
  if (!tasks || !tasks.length) return '';
  const rows = tasks.map(t =>
    `<tr><td class="mono">${esc(t.recipe)}</td><td class="mono">${esc(t.task)}</td>
     <td>${esc(t.outcome)}</td><td>${t.duration_s != null ? t.duration_s.toFixed(2) + 's' : '-'}</td></tr>`
  ).join('');
  return `<div class="section-title">Recent tasks</div>
    <table><thead><tr><th>Recipe</th><th>Task</th><th>Outcome</th><th>Duration</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
}

function renderGaps(sources) {
  const gaps = Object.entries(sources || {}).filter(([, v]) => v !== 'ok');
  if (!gaps.length) return '';
  return `<div class="section-title">Data gaps</div>` +
    gaps.map(([k, v]) => `<div class="gap mono">${k}: ${v}</div>`).join('');
}

function renderErrors(errors) {
  if (!errors || !errors.length) return '';
  return `<div class="section-title">Errors</div>` + errors.map(e => `<code class="err">${esc(e)}</code>`).join('');
}

function renderDetail(build) {
  return `
    <dl>${renderConfig(build.config)}</dl>
    ${renderWorkers(build.workers)}
    ${renderRecentTasks(build.recent_tasks)}
    ${renderErrors(build.errors)}
    ${renderGaps(build.sources)}
  `;
}

function render(snapshot) {
  const showHost = snapshot.builds.some(b => b.host);
  const sharedDirs = new Set((snapshot.shared || []).flatMap(s => s.builds));

  const head = document.getElementById('head-row');
  head.innerHTML = (showHost ? '<th>Host</th>' : '') +
    '<th>Build dir</th><th>State</th><th>Targets</th><th>Progress</th><th>Workers</th>';

  const body = document.getElementById('builds-body');
  if (!snapshot.builds.length) {
    body.innerHTML = `<tr><td colspan="6" class="empty">No builds found.</td></tr>`;
  } else {
    body.innerHTML = snapshot.builds.map((b, i) => {
      const shared = sharedDirs.has(b.build_dir) ? ' <span class="shared-marker" title="shares an sstate/downloads dir with another build">&dagger;</span>' : '';
      const progress = b.progress ? `${b.progress.current}/${b.progress.total}` : '-';
      const isOpen = expanded.has(b.build_dir);
      return `
        <tr class="build-row" data-dir="${esc(b.build_dir)}">
          ${showHost ? `<td>${esc(b.host || '-')}</td>` : ''}
          <td class="mono">${esc(b.build_dir)}${shared}</td>
          <td><span class="${stateClass(b.state)}">${esc(b.state)}</span></td>
          <td class="mono">${esc((b.targets || []).join(', ')) || '-'}</td>
          <td>${progress}</td>
          <td>${(b.workers || []).length || '-'}</td>
        </tr>
        <tr class="detail ${isOpen ? 'open' : ''}" data-detail-for="${esc(b.build_dir)}">
          <td colspan="${showHost ? 6 : 5}">${isOpen ? renderDetail(b) : ''}</td>
        </tr>`;
    }).join('');

    body.querySelectorAll('tr.build-row').forEach(row => {
      row.addEventListener('click', () => {
        const dir = row.dataset.dir;
        if (expanded.has(dir)) expanded.delete(dir); else expanded.add(dir);
        render(snapshot);
      });
    });
  }

  document.getElementById('meta').textContent =
    `${snapshot.host} · ${snapshot.builds.length} build(s) · updated ${new Date(snapshot.collected_at).toLocaleTimeString()}`;
}

async function refresh() {
  const banner = document.getElementById('error-banner');
  try {
    const resp = await fetch('/api/snapshot');
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const snapshot = await resp.json();
    banner.style.display = 'none';
    render(snapshot);
  } catch (e) {
    banner.style.display = 'block';
    banner.textContent = 'Could not refresh: ' + e.message;
  }
}

refresh();
setInterval(refresh, REFRESH_MS);
</script>
</body>
</html>
"""
