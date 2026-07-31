"""Self-contained HTML dashboard.

Plotly is inlined rather than loaded from a CDN so the file works offline and
can be emailed or committed as an artefact of a pipeline run.
"""

from __future__ import annotations

import logging
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio

from .aqi import CATEGORY_COLOURS, CATEGORY_ORDER
from .config import REPORT_DIR
from .warehouse import query

log = logging.getLogger(__name__)

ACCENT = "#0f766e"
INK = "#0f172a"
MUTED = "#64748b"

PLOT_LAYOUT = dict(
    template="plotly_white",
    font=dict(family="Inter, -apple-system, Segoe UI, sans-serif", size=12, color=INK),
    margin=dict(l=60, r=24, t=56, b=52),
    height=420,
    paper_bgcolor="rgba(0,0,0,0)",
    plot_bgcolor="rgba(0,0,0,0)",
)


def _layout(**overrides) -> dict:
    """Base layout with per-chart overrides merged in, so callers can change
    height or axes without colliding with the shared defaults."""
    return {**PLOT_LAYOUT, **overrides}


def _fig_html(fig: go.Figure, first: bool) -> str:
    return pio.to_html(
        fig,
        include_plotlyjs="inline" if first else False,
        full_html=False,
        config={"displayModeBar": False, "responsive": True},
    )


def _table(df: pd.DataFrame, highlight: str | None = None) -> str:
    if df.empty:
        return "<p class='muted'>No data.</p>"
    head = "".join(f"<th>{c}</th>" for c in df.columns)
    rows = []
    for _, r in df.iterrows():
        cells = []
        for c in df.columns:
            v = r[c]
            cls = ""
            if highlight and c == highlight and pd.notna(v):
                cls = f" class='cat' style='background:{CATEGORY_COLOURS.get(str(v), '#eee')}22;color:{CATEGORY_COLOURS.get(str(v), INK)}'"
            txt = "—" if pd.isna(v) else (f"{v:,.2f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v))
            cells.append(f"<td{cls}>{txt}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return f"<div class='tw'><table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"


# --------------------------------------------------------------------------- #
# charts
# --------------------------------------------------------------------------- #

def _chart_city_league() -> go.Figure:
    df = query("""
        SELECT city_name, ROUND(AVG(pm25_avg), 1) AS pm25
        FROM fct_aqi_daily f JOIN dim_city c USING (city_id)
        GROUP BY 1 ORDER BY pm25 DESC
    """)
    fig = go.Figure(
        go.Bar(
            x=df.pm25, y=df.city_name, orientation="h",
            marker_color=[("#b91c1c" if v > 40 else "#ea580c" if v > 15 else "#0f766e") for v in df.pm25],
            text=[f"{v:.0f}" for v in df.pm25], textposition="outside",
            hovertemplate="%{y}: %{x:.1f} µg/m³<extra></extra>",
        )
    )
    for x, label, colour in ((5, "WHO annual 5", "#0f766e"), (40, "India NAAQS 40", "#b91c1c")):
        fig.add_vline(x=x, line_dash="dot", line_color=colour, line_width=1.5,
                      annotation_text=label, annotation_position="top",
                      annotation_font_size=10, annotation_font_color=colour)
    fig.update_layout(**_layout(height=460), title="Mean PM2.5 by city, full record (µg/m³)",
                      xaxis_title="PM2.5 (µg/m³)", yaxis=dict(autorange="reversed"))
    return fig


def _chart_seasonal_heatmap() -> go.Figure:
    df = query("""
        SELECT c.city_name, d.month, ROUND(AVG(f.aqi), 0) AS aqi
        FROM fct_aqi_daily f
        JOIN dim_city c USING (city_id)
        JOIN dim_date d ON d.date_key = f.obs_date
        GROUP BY 1, 2
    """)
    p = df.pivot(index="city_name", columns="month", values="aqi")
    p = p.reindex(p.mean(axis=1).sort_values(ascending=False).index)
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    fig = go.Figure(
        go.Heatmap(
            z=p.values, x=[months[int(m) - 1] for m in p.columns], y=p.index,
            colorscale=[[0, "#ecfdf5"], [0.25, "#fef9c3"], [0.5, "#fdba74"], [0.75, "#ef4444"], [1, "#7e22ce"]],
            colorbar=dict(title="AQI"), hovertemplate="%{y}, %{x}: AQI %{z}<extra></extra>",
        )
    )
    fig.update_layout(**_layout(height=460), title="Mean daily NAQI by city and month")
    return fig


def _chart_dust_decomposition() -> go.Figure:
    df = query("""
        SELECT d.month,
               ROUND(AVG(f.aqi), 0)         AS with_pm10,
               ROUND(AVG(f.aqi_ex_pm10), 0) AS without_pm10
        FROM fct_aqi_daily f
        JOIN dim_date d ON d.date_key = f.obs_date
        WHERE f.city_id = 'DEL'
        GROUP BY 1 ORDER BY 1
    """)
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    x = [months[int(m) - 1] for m in df.month]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=x, y=df.with_pm10, name="Full NAQI (all pollutants)",
                             mode="lines+markers", line=dict(color="#b91c1c", width=3)))
    fig.add_trace(go.Scatter(x=x, y=df.without_pm10, name="NAQI excluding PM10",
                             mode="lines+markers", line=dict(color=ACCENT, width=3, dash="dash"),
                             fill="tonexty", fillcolor="rgba(185,28,28,0.10)"))
    fig.update_layout(**_layout(), title="Delhi: how much of the index is wind-blown dust",
                      yaxis_title="Mean NAQI",
                      legend=dict(orientation="h", y=-0.18, x=0))
    return fig


def _chart_model_skill() -> go.Figure:
    try:
        lb = pd.read_csv(REPORT_DIR / "model_leaderboard.csv")
    except FileNotFoundError:
        return go.Figure()
    lb = lb.sort_values("mae", ascending=True)
    fig = go.Figure(
        go.Bar(x=lb.model, y=lb.mae,
               marker_color=["#0f766e" if m.startswith("gbm") else "#94a3b8" for m in lb.model],
               text=[f"{v:.1f}" for v in lb.mae], textposition="outside",
               hovertemplate="%{x}<br>MAE %{y:.2f}<extra></extra>")
    )
    fig.update_layout(**_layout(height=380), title="Next-day AQI forecast error, walk-forward mean (lower is better)",
                      yaxis_title="MAE (AQI points)")
    return fig


def _chart_alert_tradeoff() -> go.Figure:
    try:
        al = pd.read_csv(REPORT_DIR / "alert_leaderboard.csv")
    except FileNotFoundError:
        return go.Figure()
    fig = go.Figure()
    fig.add_trace(go.Bar(name="Alert-head recall", x=al.event, y=al.recall, marker_color=ACCENT,
                         text=[f"{v:.0%}" for v in al.recall], textposition="outside"))
    fig.add_trace(go.Bar(name="Persistence recall", x=al.event, y=al.persistence_recall,
                         marker_color="#94a3b8", text=[f"{v:.0%}" for v in al.persistence_recall],
                         textposition="outside"))
    fig.add_trace(go.Bar(name="Alert-head precision", x=al.event, y=al.precision, marker_color="#f59e0b",
                         text=[f"{v:.0%}" for v in al.precision], textposition="outside"))
    fig.update_layout(**_layout(height=380), title="Exceedance alerts: catching the days that matter",
                      yaxis_title="Rate", yaxis_range=[0, 1.1], barmode="group",
                      legend=dict(orientation="h", y=-0.22, x=0))
    return fig


def _chart_grap() -> go.Figure:
    df = query("""
        SELECT city_name, grap_stage, SUM(days) AS days
        FROM mart_grap_ncr WHERE grap_stage <> 'No restriction'
        GROUP BY 1, 2
    """)
    if df.empty:
        return go.Figure()
    colours = {"Stage I": "#fbbf24", "Stage II": "#f97316", "Stage III": "#dc2626", "Stage IV": "#7e22ce"}
    fig = go.Figure()
    for stage in ["Stage I", "Stage II", "Stage III", "Stage IV"]:
        s = df[df.grap_stage == stage]
        if s.empty:
            continue
        fig.add_trace(go.Bar(name=stage, x=s.city_name, y=s.days, marker_color=colours[stage]))
    fig.update_layout(**_layout(height=380), barmode="stack",
                      title="NCR: days each GRAP restriction stage would have been triggered",
                      yaxis_title="Days over the full record",
                      legend=dict(orientation="h", y=-0.22, x=0))
    return fig


# --------------------------------------------------------------------------- #

def build(outlook: pd.DataFrame | None = None, quality: pd.DataFrame | None = None) -> str:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    meta = query("""
        SELECT COUNT(*) AS days, COUNT(DISTINCT city_id) AS cities,
               strftime(MIN(obs_date), '%d %b %Y') AS d0,
               strftime(MAX(obs_date), '%d %b %Y') AS d1
        FROM fct_aqi_daily
    """).iloc[0]
    hourly_rows = query("SELECT COUNT(*) AS n FROM fct_aqi_hourly").iloc[0].n

    headline = query("""
        SELECT ROUND(100.0 * AVG(exceeds_who_pm25::INT), 1) AS pct_who,
               ROUND(100.0 * AVG(is_poor_or_worse::INT), 1) AS pct_poor
        FROM fct_aqi_daily
    """).iloc[0]

    kpis = [
        ("Cities monitored", f"{int(meta.cities)}", "Across 10 states"),
        ("Hourly observations", f"{int(hourly_rows):,}", f"{meta.d0} → {meta.d1}"),
        ("City-days above WHO 24h PM2.5", f"{headline.pct_who:.0f}%", "Guideline: 15 µg/m³"),
        ("City-days 'Poor' or worse", f"{headline.pct_poor:.0f}%", "NAQI ≥ 201"),
    ]
    kpi_html = "".join(
        f"<div class='kpi'><div class='kpi-v'>{v}</div><div class='kpi-l'>{l}</div><div class='kpi-s'>{s}</div></div>"
        for l, v, s in kpis
    )

    # --- tomorrow's outlook ---
    outlook_html = "<p class='muted'>Run <code>vayu forecast</code> to populate.</p>"
    if outlook is not None and not outlook.empty:
        t = outlook[outlook.horizon_days == 1].copy()
        if not t.empty:
            t = t[["city_name", "cams_aqi", "model_aqi", "aqi_category", "dominant_pollutant",
                   "p_poor", "p_severe", "grap_stage"]]
            t.columns = ["City", "CAMS AQI", "Model AQI", "Band", "Driver", "P(Poor)", "P(Severe)", "GRAP"]
            t = t.sort_values("CAMS AQI", ascending=False)
            outlook_html = _table(t.round(2), highlight="Band")

    # --- data quality ---
    quality_html = "<p class='muted'>Run <code>vayu test</code> to populate.</p>"
    if quality is not None and not quality.empty:
        p = int((quality.status == "PASS").sum())
        w = int((quality.status == "WARN").sum())
        f = int((quality.status == "ERROR").sum())
        pills = (f"<span class='pill ok'>{p} passed</span>"
                 f"<span class='pill warn'>{w} warnings</span>"
                 f"<span class='pill {'bad' if f else 'ok'}'>{f} failures</span>")
        shown = quality[quality.status != "PASS"][["check", "kind", "status", "offending_rows", "description"]]
        detail = _table(shown) if not shown.empty else "<p class='muted'>Every check passed.</p>"
        quality_html = pills + detail

    lb_html = ml_html = "<p class='muted'>Run <code>vayu model</code> to populate.</p>"
    try:
        lb = pd.read_csv(REPORT_DIR / "model_leaderboard.csv")
        lb_html = _table(lb[["model", "mae", "rmse", "r2", "skill_vs_persistence",
                             "category_accuracy", "severe_recall"]].round(3))
    except FileNotFoundError:
        pass
    try:
        al = pd.read_csv(REPORT_DIR / "alert_leaderboard.csv")
        ml_html = _table(al[["event", "events", "recall", "precision", "alert_rate",
                             "roc_auc", "persistence_recall"]].round(3))
    except FileNotFoundError:
        pass

    burden = query("""
        SELECT city_name AS City, year AS Year, annual_pm25 AS "PM2.5",
               times_who_annual_guideline AS "× WHO", days_above_who_24h AS "Days > WHO",
               days_poor_or_worse AS "Days Poor+", days_severe AS "Days Severe"
        FROM mart_health_burden WHERE year = (SELECT MAX(year) - 1 FROM mart_health_burden)
        ORDER BY "PM2.5" DESC
    """)

    charts = [
        _fig_html(_chart_city_league(), True),
        _fig_html(_chart_seasonal_heatmap(), False),
        _fig_html(_chart_dust_decomposition(), False),
        _fig_html(_chart_grap(), False),
        _fig_html(_chart_model_skill(), False),
        _fig_html(_chart_alert_tradeoff(), False),
    ]

    html = _TEMPLATE.format(
        generated=datetime.now().strftime("%d %b %Y, %H:%M"),
        kpis=kpi_html,
        outlook=outlook_html,
        league=charts[0],
        heatmap=charts[1],
        dust=charts[2],
        grap=charts[3],
        skill=charts[4],
        alerts=charts[5],
        burden=_table(burden),
        leaderboard=lb_html,
        alert_table=ml_html,
        quality=quality_html,
        period=f"{meta.d0} to {meta.d1}",
    )
    path = REPORT_DIR / "dashboard.html"
    path.write_text(html, encoding="utf-8")
    log.info("wrote %s (%.1f MB)", path, path.stat().st_size / 1e6)
    return str(path)


_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>VAYU — Urban Air Quality Intelligence</title>
<style>
  *{{box-sizing:border-box}}
  body{{margin:0;background:#f8fafc;color:#0f172a;
       font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;line-height:1.6}}
  .wrap{{max-width:1180px;margin:0 auto;padding:0 24px 72px}}
  header{{background:linear-gradient(135deg,#0f766e,#134e4a);color:#fff;padding:44px 0 52px;margin-bottom:-28px}}
  header .wrap{{padding-bottom:0}}
  h1{{margin:0;font-size:30px;letter-spacing:-.02em}}
  .sub{{opacity:.85;margin-top:6px;font-size:15px}}
  .kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px;margin:0 0 32px}}
  .kpi{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:18px 20px;
        box-shadow:0 1px 3px rgba(15,23,42,.06)}}
  .kpi-v{{font-size:28px;font-weight:650;letter-spacing:-.02em;color:#0f766e}}
  .kpi-l{{font-size:13px;font-weight:600;margin-top:2px}}
  .kpi-s{{font-size:12px;color:#64748b}}
  section{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:24px 26px;margin-bottom:22px;
           box-shadow:0 1px 3px rgba(15,23,42,.05)}}
  h2{{font-size:18px;margin:0 0 4px;letter-spacing:-.01em}}
  .lede{{color:#64748b;font-size:14px;margin:0 0 18px}}
  .tw{{overflow-x:auto}}
  table{{border-collapse:collapse;width:100%;font-size:13px}}
  th{{text-align:left;padding:9px 12px;background:#f1f5f9;font-weight:600;white-space:nowrap;
      border-bottom:1px solid #e2e8f0}}
  td{{padding:8px 12px;border-bottom:1px solid #f1f5f9;white-space:nowrap}}
  tbody tr:hover{{background:#f8fafc}}
  td.cat{{font-weight:600;border-radius:4px}}
  .pill{{display:inline-block;padding:4px 11px;border-radius:999px;font-size:12px;font-weight:600;
         margin:0 8px 14px 0}}
  .ok{{background:#d1fae5;color:#065f46}} .warn{{background:#fef3c7;color:#92400e}}
  .bad{{background:#fee2e2;color:#991b1b}}
  .muted{{color:#64748b;font-size:14px}}
  code{{background:#f1f5f9;padding:2px 6px;border-radius:4px;font-size:12px}}
  .note{{background:#fffbeb;border-left:3px solid #f59e0b;padding:14px 18px;border-radius:0 8px 8px 0;
         font-size:13.5px;color:#78350f}}
  .note strong{{color:#78350f}}
  footer{{color:#64748b;font-size:12.5px;text-align:center;padding-top:8px}}
  @media(max-width:640px){{h1{{font-size:23px}} .wrap{{padding:0 14px 48px}} section{{padding:18px}}}}
</style></head><body>
<header><div class="wrap">
  <h1>VAYU — Urban Air Quality Intelligence</h1>
  <div class="sub">CPCB National AQI, health-exposure and next-day forecasting across 12 Indian cities · {period}</div>
</div></header>
<div class="wrap">

  <section>
    <h2>Tomorrow's outlook</h2>
    <p class="lede">CAMS chemical-transport forecast run through CPCB bulletin rules, beside the trained
      T+1 model and its exceedance probabilities. Disagreement between the two columns is a signal, not an error.</p>
    {outlook}
  </section>

  <div class="kpis">{kpis}</div>

  <section>
    <h2>Which cities carry the load</h2>
    <p class="lede">Mean PM2.5 over the full record against the WHO annual guideline and India's own national standard.</p>
    {league}
  </section>

  <section>
    <h2>When the air turns</h2>
    <p class="lede">Every city has a distinct season. The Indo-Gangetic plain peaks in winter under a collapsed
      boundary layer; the north-west sees a separate pre-monsoon dust maximum.</p>
    {heatmap}
  </section>

  <section>
    <h2>How much of Delhi's index is dust</h2>
    <p class="lede">Recomputing the index with PM10 withheld separates the coarse wind-blown fraction from
      combustion-driven pollution — and moves the modelled seasonal peak back to winter.</p>
    {dust}
    <div class="note"><strong>Reanalysis caveat.</strong> Concentrations come from the CAMS global model
      (~40 km), not CPCB ground stations. CAMS resolves regional dust well but smooths the intense, local
      winter build-up in the Indo-Gangetic plain, so absolute winter PM2.5 runs below station readings and
      pre-monsoon PM10 runs above them. Relative patterns, rankings and forecast skill are unaffected;
      absolute values should not be quoted as station-equivalent.</div>
  </section>

  <section>
    <h2>Population exposure</h2>
    <p class="lede">Exposure, not attributable mortality — converting concentration to deaths needs a
      concentration–response function and local baseline disease rates this project does not have.</p>
    {burden}
  </section>

  <section>
    <h2>Regulatory trigger burden (NCR)</h2>
    <p class="lede">Days each GRAP stage would have bound. Stage III and IV are when construction halts and
      schools move to hybrid, so the count is a direct proxy for economic and educational disruption.</p>
    {grap}
  </section>

  <section>
    <h2>Forecast performance</h2>
    <p class="lede">Walk-forward backtest, expanding window, eight folds. Persistence — "tomorrow looks like
      today" — is the bar any forecast must clear.</p>
    {skill}
    {leaderboard}
    <p class="lede" style="margin-top:22px">The point forecast beats persistence only modestly, and being
      trained on mean error it <em>underperforms</em> persistence on the rare severe days. A separate
      exceedance classifier, thresholded for recall, is what makes the system operationally useful.</p>
    {alerts}
    {alert_table}
  </section>

  <section>
    <h2>Data quality</h2>
    <p class="lede">Every build runs the full check suite. ERROR-severity failures block the pipeline;
      warnings are recorded and surfaced here.</p>
    {quality}
  </section>

  <footer>Generated {generated} · Data: Open-Meteo (CAMS atmospheric composition, ERA5 reanalysis)
    · Index: CPCB National Air Quality Index, CUPS/82/2014</footer>
</div></body></html>"""
