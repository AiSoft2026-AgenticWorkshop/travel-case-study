"""Shared lightweight HTML console shell for all isolated microservice Inspector UIs.

Matches the Coordinator dashboard's visual design palette without introducing any extra
Python dependencies or separate frontend build step.
"""

from __future__ import annotations

import html


def render_service_console(
    *,
    title: str,
    subtitle: str,
    service_name: str,
    port: int,
    pillar_badge: str,
    body_html: str,
    script_js: str,
) -> str:
    """Render a self-contained, auto-refreshing HTML Inspector UI for a microservice."""
    safe_title = html.escape(title)
    safe_subtitle = html.escape(subtitle)
    safe_service = html.escape(service_name)
    safe_badge = html.escape(pillar_badge)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title} — Service Inspector (:{port})</title>
  <style>
    :root {{
      --paper: #F8F7F3;
      --surface: #FCFBF8;
      --ink: #1C2229;
      --muted: #5C6672;
      --navy: #0E254E;
      --gold: #DBB001;
      --border: #DCD9CF;
      --ok: #1E7A4A;
      --warn: #B7791F;
      --err: #B83232;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Inter", "Fira Sans", system-ui, -apple-system, sans-serif;
      background: var(--paper);
      color: var(--ink);
      line-height: 1.45;
    }}
    header {{
      background: var(--navy);
      color: #fff;
      padding: 14px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
      border-bottom: 3px solid var(--gold);
    }}
    header h1 {{ margin: 0; font-size: 18px; font-weight: 600; }}
    header .sub {{ font-size: 12px; color: #D4DCE8; margin-top: 2px; }}
    .dock {{
      background: #132F63;
      border-bottom: 1px solid rgba(255,255,255,0.14);
      padding: 8px 24px;
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      align-items: center;
      font-size: 12px;
    }}
    .dock-label {{ color: #B9C7DC; font-weight: 600; margin-right: 4px; }}
    .dock a {{
      color: #E8EEF7;
      text-decoration: none;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(255,255,255,0.08);
      border: 1px solid rgba(255,255,255,0.16);
    }}
    .dock a:hover {{ background: rgba(255,255,255,0.18); }}
    .dock a.active {{
      background: var(--gold);
      color: var(--ink);
      border-color: var(--gold);
      font-weight: 700;
    }}
    .badges {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
    .badge {{
      font-size: 11px;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(255,255,255,0.12);
      border: 1px solid rgba(255,255,255,0.22);
      color: #fff;
      text-decoration: none;
    }}
    .badge.gold {{ background: var(--gold); color: var(--ink); font-weight: 600; border-color: var(--gold); }}
    main {{
      max-width: 1320px;
      margin: 0 auto;
      padding: 18px 20px 40px;
    }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }}
    .kpi {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-top: 3px solid var(--navy);
      border-radius: 10px;
      padding: 12px 14px;
    }}
    .kpi .kpi-label {{ font-size: 11px; text-transform: uppercase; color: var(--muted); font-weight: 600; }}
    .kpi .kpi-val {{ font-size: 22px; font-weight: 700; color: var(--navy); margin-top: 2px; }}
    .grid-2 {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
    }}
    @media (max-width: 920px) {{ .grid-2 {{ grid-template-columns: 1fr; }} }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
      margin-bottom: 16px;
    }}
    .card h2 {{
      margin: 0 0 10px;
      font-size: 14px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--navy);
      border-bottom: 1px solid var(--border);
      padding-bottom: 6px;
    }}
    .mono {{ font-family: "Fira Code", ui-monospace, monospace; font-size: 12px; }}
    .muted {{ color: var(--muted); font-size: 12.5px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; margin-top: 6px; }}
    th, td {{ text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ color: var(--navy); font-weight: 600; background: #F2EFE6; }}
    .pill {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 600;
    }}
    .pill.ok {{ background: #E3F5EC; color: var(--ok); }}
    .pill.wait {{ background: #FFF3C4; color: #8A6100; }}
    .pill.err {{ background: #FDE8E8; color: var(--err); }}
    .pill.edit {{ background: #E6EFFC; color: var(--navy); }}
    button {{
      cursor: pointer;
      border: 1px solid var(--navy);
      border-radius: 6px;
      padding: 7px 12px;
      font-size: 12.5px;
      font-weight: 600;
      background: var(--navy);
      color: #fff;
    }}
    button.secondary {{ background: #fff; color: var(--navy); }}
    button.gold {{ background: var(--gold); color: var(--ink); border-color: #B89300; }}
    .btn-row {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 8px; }}
    input[type="text"], select {{
      padding: 7px 9px;
      border: 1px solid var(--border);
      border-radius: 6px;
      font-size: 13px;
      background: #fff;
      color: var(--ink);
    }}
    pre {{ background: #F2EFE6; padding: 10px; border-radius: 6px; overflow-x: auto; font-size: 12px; margin: 8px 0 0; }}
    .controls {{ display: flex; gap: 10px; align-items: center; font-size: 12px; }}
    .controls label {{ display: flex; align-items: center; gap: 5px; cursor: pointer; }}
  </style>
</head>
<body>
  <header>
    <div>
      <h1>{safe_title} <span class="mono" style="font-size:13px;opacity:0.8;">({safe_service} :{port})</span></h1>
      <div class="sub">{safe_subtitle}</div>
    </div>
    <div class="badges">
      <span class="badge gold">{safe_badge}</span>
      <span id="status-pill" class="badge">Connecting...</span>
      <div class="controls">
        <label><input id="auto-refresh" type="checkbox" checked /> Auto-refresh (2s)</label>
        <button class="secondary" style="padding:4px 10px;font-size:11.5px;" onclick="refreshInspector()">Refresh Now</button>
        <a class="badge" href="/docs" target="_blank" rel="noreferrer">Swagger /docs</a>
      </div>
    </div>
  </header>

  <nav class="dock" id="service-dock">
    <span class="dock-label">Mission Control:</span>
    <a data-port="8000" href="http://localhost:8000">Coordinator (:8000)</a>
    <a data-port="8001" href="http://localhost:8001" class="{'active' if port == 8001 else ''}">Flight &amp; A2A (:8001)</a>
    <a data-port="8002" href="http://localhost:8002" class="{'active' if port == 8002 else ''}">Hotel &amp; Rollback (:8002)</a>
    <a data-port="8003" href="http://localhost:8003" class="{'active' if port == 8003 else ''}">Guide / RAG / MCP (:8003)</a>
    <a data-port="8081" href="http://localhost:8081" target="_blank" rel="noreferrer">Redis UI (:8081)</a>
    <a data-port="16686" href="http://localhost:16686" target="_blank" rel="noreferrer">Jaeger (:16686)</a>
    <a data-port="6006" href="http://localhost:6006" target="_blank" rel="noreferrer">Arize Phoenix (:6006)</a>
  </nav>

  <main>
    {body_html}
  </main>

  <script>
    function escapeHtml(value) {{
      return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }}

    (function hydrateDockHosts() {{
      const host = window.location.hostname || 'localhost';
      document.querySelectorAll('#service-dock a[data-port]').forEach(a => {{
        const p = a.getAttribute('data-port');
        a.href = `http://${{host}}:${{p}}`;
      }});
    }})();

    {script_js}

    refreshInspector();
    setInterval(() => {{
      if (document.getElementById('auto-refresh').checked) {{
        refreshInspector();
      }}
    }}, 2000);
  </script>
</body>
</html>"""
