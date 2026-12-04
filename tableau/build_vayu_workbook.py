"""Generate the VAYU Tableau workbook (.twb + .twbx) from Data/vayu_daily.csv.

Usage: python3 build_vayu_workbook.py <project_dir>
Based on the CA3 road-accidents generator; same XML structure, VAYU fields and sheets.
"""
import sys, uuid, zipfile, os, re
from xml.sax.saxutils import escape, quoteattr

OUT_DIR = sys.argv[1]
DATA_DIR = os.path.join(OUT_DIR, "Data")
CSV_NAME = "vayu_daily.csv"
DS = "federated.vayu"
P = f"[{DS}]."
DS_CAPTION = "VAYU Daily Air Quality"

CSV_COLS = [
    ("day_id", "integer"), ("city_id", "string"), ("city", "string"), ("state", "string"),
    ("latitude", "real"), ("longitude", "real"), ("population_m", "real"), ("grap_region", "integer"),
    ("size_band", "string"), ("date", "date"), ("year", "integer"), ("month", "integer"),
    ("month_name", "string"), ("season", "string"), ("day_of_week", "string"),
    ("aqi", "real"), ("aqi_ex_pm10", "real"), ("dominant_pollutant", "string"), ("aqi_category", "string"),
    ("pm25_avg", "real"), ("pm10_avg", "real"), ("no2_avg", "real"), ("o3_avg", "real"),
    ("is_dust_dominated", "integer"), ("temp_avg", "real"), ("wind_avg", "real"), ("precip_total", "real"),
    ("blh_avg", "real"), ("humidity_avg", "real"), ("exceeds_who_pm25", "integer"),
    ("exceeds_naaqs_pm25", "integer"), ("is_poor_or_worse", "integer"), ("is_severe", "integer"),
]

CAPTIONS = {
    "day_id": "Day ID", "city_id": "City ID", "city": "City", "state": "State", "latitude": "Latitude",
    "longitude": "Longitude", "population_m": "Population (M)", "grap_region": "GRAP Region (0/1)",
    "size_band": "City Size", "date": "Date", "year": "Year (field)", "month": "Month No", "month_name": "Month",
    "season": "Season", "day_of_week": "Day of Week", "aqi": "AQI", "aqi_ex_pm10": "AQI excl. PM10",
    "dominant_pollutant": "Dominant Pollutant", "aqi_category": "AQI Category", "pm25_avg": "PM2.5 (µg/m³)",
    "pm10_avg": "PM10 (µg/m³)", "no2_avg": "NO2 (µg/m³)", "o3_avg": "Ozone (µg/m³)",
    "is_dust_dominated": "Dust Dominated (0/1)", "temp_avg": "Temperature (°C)", "wind_avg": "Wind Speed",
    "precip_total": "Precipitation", "blh_avg": "Boundary Layer Height (m)", "humidity_avg": "Humidity (%)",
    "exceeds_who_pm25": "Above WHO PM2.5 (0/1)", "exceeds_naaqs_pm25": "Above NAAQS PM2.5 (0/1)",
    "is_poor_or_worse": "Poor or Worse (0/1)", "is_severe": "Severe (0/1)",
}

ROLE = {
    "day_id": ("dimension", "ordinal"), "year": ("dimension", "ordinal"), "month": ("dimension", "ordinal"),
    "grap_region": ("dimension", "ordinal"), "is_dust_dominated": ("dimension", "ordinal"),
    "exceeds_who_pm25": ("dimension", "ordinal"), "exceeds_naaqs_pm25": ("dimension", "ordinal"),
    "is_poor_or_worse": ("dimension", "ordinal"), "is_severe": ("dimension", "ordinal"),
    "date": ("dimension", "ordinal"),
}

CALCS = [
    ("Calc_Days", "City-Days Observed", "integer", "measure", "quantitative", "COUNT([day_id])", "n#,##0"),
    ("Calc_AvgAQI", "Avg AQI", "real", "measure", "quantitative", "AVG([aqi])", "n#,##0"),
    ("Calc_PoorDays", "Poor or Worse Days", "integer", "measure", "quantitative", "SUM([is_poor_or_worse])", "n#,##0"),
    ("Calc_SevereDays", "Severe Days", "integer", "measure", "quantitative", "SUM([is_severe])", "n#,##0"),
    ("Calc_PctPoor", "% Days Poor or Worse", "real", "measure", "quantitative",
     "SUM([is_poor_or_worse]) / COUNT([day_id])", "p0.0%"),
    ("Calc_PctWHO", "% Days Above WHO PM2.5", "real", "measure", "quantitative",
     "SUM([exceeds_who_pm25]) / COUNT([day_id])", "p0%"),
    ("Calc_PctNAAQS", "% Days Above India NAAQS", "real", "measure", "quantitative",
     "SUM([exceeds_naaqs_pm25]) / COUNT([day_id])", "p0.0%"),
    ("Calc_AvgPM25", "Avg PM2.5", "real", "measure", "quantitative", "AVG([pm25_avg])", "n#,##0.0"),
    ("Calc_DustEffect", "Dust Effect (AQI points)", "real", "measure", "quantitative",
     "AVG([aqi]) - AVG([aqi_ex_pm10])", "n#,##0.0"),
    ("Calc_DustDays", "Dust-dominated Days", "integer", "measure", "quantitative", "SUM([is_dust_dominated])", "n#,##0"),
    ("Calc_Vent", "Ventilation Band", "string", "dimension", "nominal",
     "IF [blh_avg] * [wind_avg] < 2500 THEN '1 Stagnant' ELSEIF [blh_avg] * [wind_avg] < 5000 THEN '2 Low' "
     "ELSEIF [blh_avg] * [wind_avg] < 8000 THEN '3 Moderate' ELSE '4 Well-ventilated' END", None),
    ("Calc_NCR", "Region", "string", "dimension", "nominal",
     "IF [grap_region] = 1 THEN 'Delhi-NCR (GRAP)' ELSE 'Other cities' END", None),
]
CALC_CAPTION = {c[0]: c[1] for c in CALCS}

ALIASES = {}


def cap(field):
    return CAPTIONS.get(field) or CALC_CAPTION.get(field) or field


def datasource_xml(csv_dir):
    cols = "\n".join(f"            <column datatype='{t}' name='{n}' ordinal='{i}' />" for i, (n, t) in enumerate(CSV_COLS))
    meta = []
    for n, t in CSV_COLS:
        role, typ = ROLE.get(n, ("dimension", "nominal") if t == "string" else ("measure", "quantitative"))
        extra = ""
        if n == "latitude":
            extra = " semantic-role='[Geographical].[Latitude]'"
        elif n == "longitude":
            extra = " semantic-role='[Geographical].[Longitude]'"
        elif n == "city":
            extra = " semantic-role='[City].[Name]'"
        elif n == "state":
            extra = " semantic-role='[State].[Name]'"
        agg = (" aggregation='Avg'" if n in ("latitude", "longitude") else " aggregation='Sum'") if role == "measure" else ""
        meta.append(f"      <column{agg} caption={quoteattr(cap(n))} datatype='{t}' name='[{n}]' role='{role}'{extra} type='{typ}' />")
    for name, caption, dt, role, typ, formula, fmt in CALCS:
        f = f" default-format='{fmt}'" if fmt else ""
        meta.append(f"      <column caption={quoteattr(caption)} datatype='{dt}'{f} name='[{name}]' role='{role}' type='{typ}'>"
                    f"<calculation class='tableau' formula={quoteattr(formula)} /></column>")
    return f"""    <datasource caption={quoteattr(DS_CAPTION)} inline='true' name='{DS}' version='18.1'>
      <connection class='federated'>
        <named-connections>
          <named-connection caption='vayu_daily' name='textscan.vayu'>
            <connection class='textscan' directory={quoteattr(csv_dir)} filename='{CSV_NAME}' password='' server='' />
          </named-connection>
        </named-connections>
        <relation connection='textscan.vayu' name='{CSV_NAME}' table='[vayu_daily#csv]' type='table'>
          <columns character-set='UTF-8' header='yes' locale='en_US' separator=','>
{cols}
          </columns>
        </relation>
      </connection>
      <aliases enabled='yes' />
{chr(10).join(meta)}
      <layout dim-ordering='alphabetic' dim-percentage='0.5' measure-percentage='0.4' measure-ordering='alphabetic' show-structure='true' />
    </datasource>"""


class F:
    def __init__(self, col, deriv, kind):
        self.col, self.deriv, self.kind = col, deriv, kind
        pref = {"None": "none", "Sum": "sum", "Avg": "avg", "User": "usr", "Year": "yr", "Month-Trunc": "tmn", "Attribute": "attr"}[deriv]
        self.inst = f"[{pref}:{col}:{kind}]"
        self.ref = P + self.inst
        self.type = {"nk": "nominal", "ok": "ordinal", "qk": "quantitative"}[kind]


def dim(c): return F(c, "None", "ok" if ROLE.get(c, ("", ""))[1] == "ordinal" else "nk")
def usr(c): return F(c, "User", "qk")
def avg(c): return F(c, "Avg", "qk")
def sm(c): return F(c, "Sum", "qk")


YEAR = F("date", "Year", "ok")
MONTH = F("date", "Month-Trunc", "qk")
CITY, SEASON, CAT = dim("city"), dim("season"), dim("aqi_category")
DAYS = usr("Calc_Days")

GLOBAL_FILTERS = [(CITY, 2), (YEAR, 3), (SEASON, 4), (CAT, 5)]

CAT_ORDER = ["Good", "Satisfactory", "Moderate", "Poor", "Very Poor", "Severe"]
SEASON_ORDER = ["Winter", "Summer", "Monsoon", "Post-Monsoon"]
MONTH_ORDER = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
POLL_ORDER = ["pm2_5", "pm10", "nitrogen_dioxide", "ozone", "sulphur_dioxide", "carbon_monoxide"]


def dep_xml(fields):
    seen_cols, cols, insts = set(), [], {}
    for f in fields:
        if f.col not in seen_cols:
            seen_cols.add(f.col)
            calc = next((c for c in CALCS if c[0] == f.col), None)
            if calc:
                name, caption, dt, role, typ, formula, fmt = calc
                ff = f" default-format='{fmt}'" if fmt else ""
                cols.append(f"<column caption={quoteattr(caption)} datatype='{dt}'{ff} name='[{name}]' role='{role}' type='{typ}'>"
                            f"<calculation class='tableau' formula={quoteattr(formula)} /></column>")
            else:
                t = dict(CSV_COLS)[f.col]
                role, typ = ROLE.get(f.col, ("dimension", "nominal") if t == "string" else ("measure", "quantitative"))
                extra = {"latitude": " semantic-role='[Geographical].[Latitude]'",
                         "longitude": " semantic-role='[Geographical].[Longitude]'"}.get(f.col, "")
                cols.append(f"<column caption={quoteattr(cap(f.col))} datatype='{t}' name='[{f.col}]' role='{role}'{extra} type='{typ}' />")
        insts[f.inst] = f"<column-instance column='[{f.col}]' derivation='{f.deriv}' name='{f.inst}' pivot='key' type='{f.type}' />"
    body = "\n            ".join(cols + list(insts.values()))
    return f"""          <datasource-dependencies datasource='{DS}'>
            {body}
          </datasource-dependencies>"""


def filters_xml():
    out = []
    for f, grp in GLOBAL_FILTERS:
        out.append(f"""          <filter class='categorical' column='{f.ref}' filter-group='{grp}'>
            <groupfilter function='level-members' level='{f.inst}' user:ui-enumeration='all' user:ui-marker='enumerate' />
          </filter>""")
    return "\n".join(out)


def manual_sort(f, order):
    b = "".join(f"<bucket>&quot;{v}&quot;</bucket>" for v in order)
    return f"          <manual-sort column='{f.ref}' direction='ASC'><dictionary>{b}</dictionary></manual-sort>"


def worksheet(name, rows=(), cols=(), mark="Automatic", enc=(), sorts=(), label=None, title=None,
              mark_style=None, show_labels=False, extra_fields=(), cell_style=None, pane_style_extra="", is_map=False):
    fields = [*rows, *cols, *[f for _, f in enc], *extra_fields, *[f for f, _ in GLOBAL_FILTERS]]
    enc_xml = "\n".join(f"              <{e} column='{f.ref}' />" for e, f in enc)
    lab = ""
    if label:
        lab = f"""            <customized-label>
              <formatted-text>
{label}
              </formatted-text>
            </customized-label>
"""
    mark_fmt = ""
    if show_labels or label:
        mark_fmt += "<format attr='mark-labels-show' value='true' /><format attr='mark-labels-cull' value='true' />"
    if mark_style:
        mark_fmt += mark_style
    pstyle = f"<style-rule element='mark'>{mark_fmt}</style-rule>" if mark_fmt else ""
    if cell_style:
        pstyle += cell_style
    pstyle += pane_style_extra
    slices = "\n".join(f"            <column>{f.ref}</column>" for f, _ in GLOBAL_FILTERS)
    ttl = ""
    if title:
        ttl = f"""      <layout-options>
        <title>
          <formatted-text>
            <run bold='true' fontsize='11'>{escape(title)}</run>
          </formatted-text>
        </title>
      </layout-options>
"""
    rows_s = " / ".join(f.ref for f in rows) if len(rows) <= 1 else "(" + " / ".join(f.ref for f in rows) + ")"
    cols_s = " / ".join(f.ref for f in cols) if len(cols) <= 1 else "(" + " / ".join(f.ref for f in cols) + ")"
    return f"""    <worksheet name={quoteattr(name)}>
{ttl}      <table>
        <view>
          <datasources>
            <datasource caption={quoteattr(DS_CAPTION)} name='{DS}' />
          </datasources>
{"          <mapsources>" + chr(10) + "            <mapsource name='Tableau' />" + chr(10) + "          </mapsources>" if is_map else ""}
{dep_xml(fields)}
{filters_xml()}
{chr(10).join(sorts)}
          <slices>
{slices}
          </slices>
          <aggregation value='true' />
        </view>
        <style />
        <panes>
          <pane selection-relaxation-option='selection-relaxation-allow'>
            <view>
              <breakdown value='auto' />
            </view>
            <mark class='{mark}' />
            <encodings>
{enc_xml}
            </encodings>
{lab}            <style>
              {pstyle}
            </style>
          </pane>
        </panes>
        <rows>{rows_s}</rows>
        <cols>{cols_s}</cols>
      </table>
      <simple-id uuid='{{{str(uuid.uuid4()).upper()}}}' />
    </worksheet>"""


def kpi(name, measure, caption, color="#1f2d3d"):
    label = f"""                <run fontcolor='#6b7785' fontsize='10'>{escape(caption)}</run>
                <run>Æ&#10;</run>
                <run bold='true' fontcolor='{color}' fontsize='24'>&lt;{measure.ref}&gt;</run>"""
    cell = ("<style-rule element='cell'><format attr='text-align' value='center' />"
            "<format attr='vertical-align' value='center' /></style-rule>")
    return worksheet(name, mark="Text", enc=[("text", measure)], label=label, cell_style=cell)


def by_desc(dimension, measure):
    return f"          <computed-sort column='{dimension.ref}' direction='DESC' using='{measure.ref}' />"


AQI = usr("Calc_AvgAQI")
PCT_POOR, PCT_WHO, PCT_NAAQS = usr("Calc_PctPoor"), usr("Calc_PctWHO"), usr("Calc_PctNAAQS")
PM25, DUSTFX, SEV_DAYS, DUST_DAYS = usr("Calc_AvgPM25"), usr("Calc_DustEffect"), usr("Calc_SevereDays"), usr("Calc_DustDays")

SHEETS = []
# ---- Dashboard 1: Overview ----
SHEETS += [
    kpi("KPI Days", DAYS, "City-Days Analysed"),
    kpi("KPI Avg AQI", AQI, "Average AQI", "#e08214"),
    kpi("KPI Pct Poor", PCT_POOR, "Days Poor or Worse", "#e08214"),
    kpi("KPI Severe", SEV_DAYS, "Severe Days (AQI 401+)", "#8e24aa"),
    kpi("KPI Pct WHO", PCT_WHO, "Days Above WHO PM2.5 Limit", "#b2182b"),
    worksheet("AQI by City", rows=[CITY], cols=[AQI], mark="Bar", enc=[("color", AQI), ("text", AQI)],
              show_labels=True, sorts=[by_desc(CITY, AQI)],
              title="Average AQI by City (colour = AQI) — click a city to filter"),
    worksheet("Category Mix", rows=[CITY], cols=[DAYS], mark="Bar", enc=[("color", CAT)],
              sorts=[by_desc(CITY, DAYS), manual_sort(CAT, CAT_ORDER)],
              title="Days in Each CPCB Category, by City"),
    worksheet("Monthly Trend", rows=[AQI], cols=[MONTH], mark="Line", enc=[("color", dim("Calc_NCR"))],
              title="Monthly Average AQI: Delhi-NCR vs Other Cities"),
]
# ---- Dashboard 2: Seasons & dust ----
MNAME, NCR = dim("month_name"), dim("Calc_NCR")
SHEETS += [
    worksheet("Season x City Heatmap", rows=[CITY], cols=[SEASON], mark="Square",
              enc=[("color", AQI), ("text", AQI)], show_labels=True,
              sorts=[manual_sort(SEASON, SEASON_ORDER), by_desc(CITY, AQI)],
              title="Average AQI by City and Season"),
    worksheet("Month Profile", rows=[AQI], cols=[MNAME], mark="Bar", enc=[("color", AQI)],
              sorts=[manual_sort(MNAME, MONTH_ORDER)], title="Average AQI by Calendar Month"),
    worksheet("Dust Effect by Season", rows=[SEASON], cols=[DUSTFX], mark="Bar",
              enc=[("color", DUSTFX), ("text", DUSTFX)], show_labels=True,
              sorts=[manual_sort(SEASON, SEASON_ORDER)],
              title="AQI Points Added by PM10 (Dust) — Summer Dust vs Winter Smoke"),
    worksheet("Dust Days by City", rows=[CITY], cols=[DUST_DAYS], mark="Bar",
              enc=[("text", DUST_DAYS)], show_labels=True, sorts=[by_desc(CITY, DUST_DAYS)],
              title="Days When Dust (PM10) Set the AQI"),
]
# ---- Dashboard 3: Pollutants & weather ----
POLL, VENT = dim("dominant_pollutant"), dim("Calc_Vent")
WIND = avg("wind_avg")
SHEETS += [
    worksheet("Dominant Pollutant", rows=[CITY], cols=[DAYS], mark="Bar", enc=[("color", POLL)],
              sorts=[by_desc(CITY, DAYS)], title="Which Pollutant Sets the AQI? (days, by city)"),
    worksheet("PM25 by City", rows=[CITY], cols=[PM25], mark="Bar", enc=[("color", PM25), ("text", PM25)],
              show_labels=True, sorts=[by_desc(CITY, PM25)],
              title="Average PM2.5 (µg/m³) — WHO annual guideline 5, India NAAQS 40"),
    worksheet("Ventilation vs AQI", rows=[VENT], cols=[AQI], mark="Bar", enc=[("color", AQI), ("text", AQI)],
              show_labels=True, title="Stagnant Air Means Worse AQI (ventilation = mixing height × wind)"),
    worksheet("Wind vs AQI", rows=[AQI], cols=[WIND], mark="Circle",
              enc=[("lod", CITY), ("text", CITY), ("color", NCR)], show_labels=True,
              title="City Average: Wind Speed vs AQI"),
]
# ---- Dashboard 4: Geography & health ----
LAT, LON = avg("latitude"), avg("longitude")
SHEETS += [
    worksheet("AQI Map", rows=[LAT], cols=[LON], mark="Circle",
              enc=[("color", AQI), ("size", PCT_WHO), ("lod", CITY), ("text", CITY),
                   ("tooltip", PM25), ("tooltip", SEV_DAYS)],
              show_labels=True, is_map=True,
              mark_style="<format attr='size' value='3.5' /><format attr='mark-transparency' value='210' />",
              title="Air Quality Map (colour = avg AQI, size = share of days above WHO limit)"),
    worksheet("WHO Exceedance", rows=[CITY], cols=[PCT_WHO], mark="Bar", enc=[("color", PM25), ("text", PCT_WHO)],
              show_labels=True, sorts=[by_desc(CITY, PCT_WHO)],
              title="% of Days Above WHO 24-h PM2.5 Limit (colour = avg PM2.5) — click to filter"),
    worksheet("NAAQS Exceedance", rows=[CITY], cols=[PCT_NAAQS], mark="Bar", enc=[("text", PCT_NAAQS)],
              show_labels=True, sorts=[by_desc(CITY, PCT_NAAQS)],
              title="% of Days Above India's NAAQS 24-h PM2.5 Limit"),
    worksheet("Severe Days", rows=[CITY], cols=[SEV_DAYS], mark="Bar", enc=[("color", CAT), ("text", SEV_DAYS)],
              show_labels=True, sorts=[by_desc(CITY, SEV_DAYS)],
              title="Severe-AQI Days (401+) by City"),
]

W, H = 1400, 900
_zid = [10]


def zid():
    _zid[0] += 1
    return _zid[0]


def z(px, py, pw, ph):
    return f"x='{round(px / W * 100000)}' y='{round(py / H * 100000)}' w='{round(pw / W * 100000)}' h='{round(ph / H * 100000)}'"


def sheet_zone(name, px, py, pw, ph, show_title=True):
    st = "" if show_title else " show-title='false'"
    return f"        <zone {z(px, py, pw, ph)} id='{zid()}' name={quoteattr(name)}{st} />"


def text_zone(px, py, pw, ph, runs):
    return f"""        <zone {z(px, py, pw, ph)} id='{zid()}' type-v2='text'>
          <formatted-text>{runs}</formatted-text>
        </zone>"""


def filter_zones(ws, py):
    out, x = [], 1000
    for (f, _), lbl in zip(GLOBAL_FILTERS, ["City", "Year", "Season", "Category"]):
        out.append(f"        <zone {z(x, py, 95, 50)} id='{zid()}' mode='checkdropdown' name={quoteattr(ws)} param='{f.ref}' type-v2='filter' values='relevant' />")
        x += 99
    return out


def header(title, subtitle, ws):
    return [text_zone(16, 6, 900, 44, f"<run bold='true' fontcolor='#1f2d3d' fontsize='20'>{escape(title)}</run>"),
            text_zone(16, 48, 900, 26, f"<run fontcolor='#6b7785' fontsize='10'>{escape(subtitle)}</run>")] + filter_zones(ws, 12)


DASHBOARDS = []
DASH_SHEETS = {}


def dashboard(name, zones):
    DASH_SHEETS[name] = sorted({m for m in re.findall(r'name=["\x27]([^"\x27]*)["\x27]', chr(10).join(zz for zz in zones if "type-v2" not in zz))})
    DASHBOARDS.append((name, f"""    <dashboard name={quoteattr(name)}>
      <style />
      <size maxheight='768' maxwidth='1366' minheight='768' minwidth='1366' sizing-mode='fixed' />
      <zones>
        <zone h='100000' id='1' type-v2='layout-basic' w='100000' x='0' y='0'>
{chr(10).join(zones)}
        </zone>
      </zones>
      <simple-id uuid='{{{str(uuid.uuid4()).upper()}}}' />
    </dashboard>"""))


SUB = "VAYU · India urban air quality (CPCB NAQI) · Jan 2023 – Nov 2026 · 12 cities · modelled CAMS/ERA5 data · AQI capped at 500 (CPCB display)"
kpis = ["KPI Days", "KPI Avg AQI", "KPI Pct Poor", "KPI Severe", "KPI Pct WHO"]
z1 = header("Air Quality Overview", SUB, "AQI by City")
for i, k in enumerate(kpis):
    z1.append(sheet_zone(k, 16 + i * 274, 80, 266, 90, show_title=False))
z1 += [sheet_zone("AQI by City", 16, 182, 680, 340), sheet_zone("Category Mix", 708, 182, 676, 340),
       sheet_zone("Monthly Trend", 16, 534, 1368, 350)]
dashboard("1 Overview", z1)

z2 = header("Seasons & Dust", SUB, "Season x City Heatmap")
z2 += [sheet_zone("Season x City Heatmap", 16, 80, 680, 400), sheet_zone("Month Profile", 708, 80, 676, 400),
       sheet_zone("Dust Effect by Season", 16, 492, 680, 392), sheet_zone("Dust Days by City", 708, 492, 676, 392)]
dashboard("2 Seasons & Dust", z2)

z3 = header("Pollutants & Weather", SUB, "Dominant Pollutant")
z3 += [sheet_zone("Dominant Pollutant", 16, 80, 680, 400), sheet_zone("PM25 by City", 708, 80, 676, 400),
       sheet_zone("Ventilation vs AQI", 16, 492, 680, 392), sheet_zone("Wind vs AQI", 708, 492, 676, 392)]
dashboard("3 Pollutants & Weather", z3)

z4 = header("Geography & Health Exposure", SUB, "WHO Exceedance")
z4 += [sheet_zone("AQI Map", 16, 80, 760, 804), sheet_zone("WHO Exceedance", 788, 80, 596, 280),
       sheet_zone("NAAQS Exceedance", 788, 372, 596, 250), sheet_zone("Severe Days", 788, 634, 596, 250)]
dashboard("4 Geography & Health", z4)

ACTIONS = [
    ("1 Overview", "AQI by City"), ("1 Overview", "Category Mix"),
    ("2 Seasons & Dust", "Season x City Heatmap"),
    ("3 Pollutants & Weather", "Dominant Pollutant"),
    ("4 Geography & Health", "WHO Exceedance"),
]


def actions_xml():
    out = []
    for i, (db, ws) in enumerate(ACTIONS, 1):
        out.append(f"""    <action caption={quoteattr('Filter from ' + ws)} name='[Action{i}_{uuid.uuid4().hex.upper()}]'>
      <activation auto-clear='true' type='on-select' />
      <source dashboard={quoteattr(db)} type='sheet' worksheet={quoteattr(ws)} />
      <command command='tsc:tsl-filter'>
        <param name='special-fields' value='all' />
        <param name='target' value={quoteattr(db)} />
      </command>
    </action>""")
    return "  <actions>\n" + "\n".join(out) + "\n  </actions>"


def windows_xml():
    out = []
    for i, (db, _) in enumerate(DASHBOARDS):
        m = " maximized='true'" if i == 0 else ""
        out.append(f"""    <window class='dashboard'{m} name={quoteattr(db)}>
      <viewpoints>
{''.join(f"        <viewpoint name={quoteattr(v)}><zoom type='entire-view' /></viewpoint>" + chr(10) for v in DASH_SHEETS[db])}      </viewpoints>
      <active id='-1' />
      <device-preview selected='Desktop' />
      <simple-id uuid='{{{str(uuid.uuid4()).upper()}}}' />
    </window>""")
    for s in SHEETS:
        n = re.search(r"<worksheet name=('[^']*'|\"[^\"]*\")", s).group(1)
        out.append(f"""    <window class='worksheet' name={n}>
      <cards>
        <edge name='left'>
          <strip size='160'>
            <card type='pages' />
            <card type='filters' />
            <card type='marks' />
          </strip>
        </edge>
        <edge name='top'>
          <strip size='2147483647'>
            <card type='columns' />
          </strip>
          <strip size='2147483647'>
            <card type='rows' />
          </strip>
          <strip size='31'>
            <card type='title' />
          </strip>
        </edge>
      </cards>
      <simple-id uuid='{{{str(uuid.uuid4()).upper()}}}' />
    </window>""")
    return "  <windows source-height='30'>\n" + "\n".join(out) + "\n  </windows>"


def workbook(csv_dir):
    return f"""<?xml version='1.0' encoding='utf-8' ?>
<workbook original-version='18.1' source-build='2026.2.0 (20262.26.0603.1643)' source-platform='mac' version='18.1' xmlns:user='http://www.tableausoftware.com/xml/user'>
  <document-format-change-manifest>
    <SheetIdentifierTracking />
    <SortTagCleanup />
    <WindowsPersistSimpleIdentifiers />
  </document-format-change-manifest>
  <preferences>
    <preference name='ui.encoding.shelf.height' value='24' />
    <preference name='ui.shelf.height' value='26' />
  </preferences>
  <datasources>
{datasource_xml(csv_dir)}
  </datasources>
  <mapsources>
    <mapsource name='Tableau' />
  </mapsources>
{actions_xml()}
  <worksheets>
{chr(10).join(SHEETS)}
  </worksheets>
  <dashboards>
{chr(10).join(d for _, d in DASHBOARDS)}
  </dashboards>
{windows_xml()}
</workbook>
"""


if __name__ == "__main__":
    name = "VAYU_Air_Quality_Dashboard"
    src = os.path.join(DATA_DIR, CSV_NAME)
    with open(os.path.join(OUT_DIR, name + ".twb"), "w", encoding="utf-8") as fh:
        fh.write(workbook(DATA_DIR))
    with zipfile.ZipFile(os.path.join(OUT_DIR, name + ".twbx"), "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name + ".twb", workbook("Data"))
        zf.write(src, "Data/" + CSV_NAME)
    print("ok")
