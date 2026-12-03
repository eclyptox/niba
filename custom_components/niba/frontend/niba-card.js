/*
 * Niba card for Home Assistant.
 *
 * Served by the integration itself (see card.py): nothing to add to
 * Lovelace resources. It subscribes to `niba/subscribe` and gets the
 * coordinator snapshot pushed on every refresh, bill history and daily
 * readings included, so it never depends on entity ids.
 *
 *   type: custom:niba-card
 *   entry_id: 01J...         # optional: first Niba entry if omitted
 *   title: Luz               # optional
 *   days: 30                 # 7-35, daily chart length
 *   show_period / show_tiles / show_daily / show_bills: true
 */

// Served as a module with ?v=<manifest version> (see card.py).
const VERSION = new URL(import.meta.url).searchParams.get("v") || "dev";

const DEFAULTS = {
  days: 30,
  show_period: true,
  show_tiles: true,
  show_daily: true,
  show_bills: true,
};

const STATUS = [
  [/pag|paid|cobr/i, "Pagada", "ok"],
  [/pend|unpaid|emit/i, "Pendiente", "warn"],
  [/devu|return|impag|fail/i, "Devuelta", "bad"],
];

const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );

const parseDate = (value) => {
  if (!value) return null;
  const [y, m, d] = String(value).slice(0, 10).split("-").map(Number);
  return y && m && d ? new Date(y, m - 1, d) : null;
};

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

class NibaCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._data = null;
    this._error = null;
    this._unsub = null;
    this._subscribing = false;
    this._metric = "kwh";
    this._day = null;
    this._bill = 0;
    this._refreshing = false;
    this._animate = true;
    this._onClick = this._onClick.bind(this);
    this._onPointer = this._onPointer.bind(this);
    this._onLeave = this._onLeave.bind(this);
  }

  /* ── Lovelace API ─────────────────────────────────────────────────────── */

  static getConfigElement() {
    return document.createElement("niba-card-editor");
  }

  static getStubConfig() {
    return {};
  }

  setConfig(config) {
    const days = Number(config?.days ?? DEFAULTS.days);
    const next = { ...DEFAULTS, ...config, days: Math.min(35, Math.max(7, days || 30)) };
    const entryChanged = this._config && this._config.entry_id !== next.entry_id;
    this._config = next;
    if (entryChanged) {
      this._unsubscribe();
      this._data = null;
      this._subscribe();
    }
    this._render();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    this._locale = hass?.locale?.language || hass?.language || "es";
    if (first || !this._unsub) this._subscribe();
  }

  getCardSize() {
    const c = this._config || DEFAULTS;
    return 2 + (c.show_period ? 3 : 0) + (c.show_tiles ? 2 : 0) + (c.show_daily ? 4 : 0) + (c.show_bills ? 4 : 0);
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  getLayoutOptions() {
    return { grid_columns: 4, grid_min_columns: 2 };
  }

  connectedCallback() {
    this.shadowRoot.addEventListener("click", this._onClick);
    this.shadowRoot.addEventListener("pointermove", this._onPointer);
    this.shadowRoot.addEventListener("pointerleave", this._onLeave, true);
    if (this._hass && !this._unsub) this._subscribe();
  }

  disconnectedCallback() {
    this.shadowRoot.removeEventListener("click", this._onClick);
    this.shadowRoot.removeEventListener("pointermove", this._onPointer);
    this.shadowRoot.removeEventListener("pointerleave", this._onLeave, true);
    this._unsubscribe();
  }

  /* ── Data ─────────────────────────────────────────────────────────────── */

  async _subscribe() {
    if (!this._hass?.connection || this._subscribing || this._unsub || !this.isConnected) return;
    this._subscribing = true;
    const msg = { type: "niba/subscribe" };
    if (this._config?.entry_id) msg.entry_id = this._config.entry_id;
    try {
      this._unsub = await this._hass.connection.subscribeMessage((data) => {
        const firstData = !this._data;
        this._data = data;
        this._error = null;
        this._refreshing = false;
        if (firstData) this._animate = true;
        this._render();
      }, msg);
    } catch (err) {
      this._error = err?.message || "No se pudo conectar con la integración Niba.";
      this._render();
    } finally {
      this._subscribing = false;
    }
  }

  _unsubscribe() {
    if (this._unsub) {
      try {
        this._unsub();
      } catch (_err) {
        /* connection already gone */
      }
      this._unsub = null;
    }
  }

  /* ── Formatting ───────────────────────────────────────────────────────── */

  _eur(value, digits = 2) {
    if (!isNum(value)) return "—";
    return new Intl.NumberFormat(this._locale, {
      style: "currency",
      currency: "EUR",
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }).format(value);
  }

  _num(value, digits = 1) {
    if (!isNum(value)) return "—";
    return new Intl.NumberFormat(this._locale, {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }).format(value);
  }

  _bigEur(value) {
    if (!isNum(value)) return `<span class="int">—</span>`;
    const parts = new Intl.NumberFormat(this._locale, { style: "currency", currency: "EUR" }).formatToParts(value);
    return parts
      .map((p) => {
        if (p.type === "integer" || p.type === "group") return `<span class="int">${esc(p.value)}</span>`;
        if (p.type === "currency") return `<span class="cur">${esc(p.value)}</span>`;
        if (p.type === "literal") return "";
        return `<span class="dec">${esc(p.value)}</span>`;
      })
      .join("");
  }

  _date(value, opts = { day: "numeric", month: "short" }) {
    const d = parseDate(value);
    return d ? new Intl.DateTimeFormat(this._locale, opts).format(d).replace(".", "") : "—";
  }

  _ago(iso) {
    if (!iso) return "";
    const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
    const rtf = new Intl.RelativeTimeFormat(this._locale, { numeric: "auto" });
    if (minutes < 60) return rtf.format(-minutes, "minute");
    const hours = Math.round(minutes / 60);
    if (hours < 48) return rtf.format(-hours, "hour");
    return rtf.format(-Math.round(hours / 24), "day");
  }

  /* ── Events ───────────────────────────────────────────────────────────── */

  _fire(type, detail) {
    this.dispatchEvent(new CustomEvent(type, { detail, bubbles: true, composed: true }));
  }

  _onClick(ev) {
    const el = ev.composedPath().find((n) => n.dataset && n.dataset.action);
    if (!el) return;
    const { action, value } = el.dataset;
    this._animate = false;
    if (action === "more-info" && value) {
      this._fire("hass-more-info", { entityId: value });
    } else if (action === "metric") {
      this._metric = value;
      this._render();
    } else if (action === "day") {
      this._day = this._day === value ? null : value;
      this._render();
    } else if (action === "bill") {
      this._bill = Number(value);
      this._render();
    } else if (action === "refresh") {
      this._refresh();
    } else if (action === "token") {
      history.pushState(null, "", "/config/integrations/integration/niba");
      this._fire("location-changed", { replace: false });
    }
  }

  async _refresh() {
    const entity = this._data?.entities?.refresh;
    if (!entity || this._refreshing) return;
    this._refreshing = true;
    this._render();
    try {
      await this._hass.callService("button", "press", { entity_id: entity });
    } finally {
      // The pushed snapshot clears it; this is only a safety net.
      setTimeout(() => {
        if (this._refreshing) {
          this._refreshing = false;
          this._render();
        }
      }, 30000);
    }
  }

  _onPointer(ev) {
    const bar = ev.composedPath().find((n) => n.dataset && n.dataset.tip !== undefined);
    const tip = this.shadowRoot.querySelector(".tip");
    if (!tip) return;
    if (!bar) {
      tip.classList.remove("show");
      return;
    }
    const host = bar.closest(".chart");
    if (!host) return;
    tip.innerHTML = bar.dataset.tip;
    const box = this.shadowRoot.querySelector(".card").getBoundingClientRect();
    const r = bar.getBoundingClientRect();
    const x = Math.min(Math.max(r.left + r.width / 2 - box.left, 70), box.width - 70);
    tip.style.left = `${x}px`;
    tip.style.top = `${r.top - box.top - 8}px`;
    tip.classList.add("show");
  }

  _onLeave(ev) {
    if (ev.target?.classList?.contains("chart")) {
      this.shadowRoot.querySelector(".tip")?.classList.remove("show");
    }
  }

  /* ── Render ───────────────────────────────────────────────────────────── */

  _render() {
    if (!this._config) return;
    const d = this._data;
    let body;
    if (this._error) body = this._renderMessage("mdi:alert-circle-outline", this._error);
    else if (!d) body = this._renderSkeleton();
    else if (!d.period && !d.balance && !(d.bills || []).length)
      body = this._renderMessage("mdi:cloud-off-outline", "Niba no ha devuelto datos todavía.");
    else
      body = [
        this._config.show_period ? this._renderPeriod(d) : "",
        this._config.show_tiles ? this._renderTiles(d) : "",
        this._config.show_daily ? this._renderDaily(d) : "",
        this._config.show_bills ? this._renderBills(d) : "",
      ].join("");

    this.shadowRoot.innerHTML = `
      <style>${STYLE}</style>
      <ha-card>
        <div class="card ${this._animate ? "animate" : ""}">
          ${this._renderHeader(d)}
          ${body}
          <div class="tip" role="tooltip"></div>
        </div>
      </ha-card>`;
  }

  _renderHeader(d) {
    const title = this._config.title || "Niba";
    const cups = d?.cups ? `${d.cups.slice(0, 6)}···${d.cups.slice(-4)}` : "";
    let token = "";
    if (d?.token_expires_at && !d.auto_login) {
      const ms = new Date(d.token_expires_at) - Date.now();
      const days = Math.floor(ms / 86400000);
      const hours = Math.floor(ms / 3600000);
      const tone = days < 3 ? "bad" : days <= 14 ? "warn" : "";
      // Under a day left is still a working token: show hours, not "expired".
      const left = ms <= 0 ? "Token caducado" : days >= 1 ? `Token · ${days} d` : `Token · ${Math.max(hours, 0)} h`;
      if (days <= 30)
        token = `<button class="chip ${tone}" data-action="token" title="El token caduca el ${esc(
          new Date(d.token_expires_at).toLocaleString(this._locale),
        )}"><ha-icon icon="mdi:key-chain-variant"></ha-icon>${left}</button>`;
    }
    const stale = d && d.available === false ? `<span class="chip bad"><ha-icon icon="mdi:cloud-alert"></ha-icon>Sin conexión</span>` : "";
    const refresh = d?.entities?.refresh
      ? `<button class="icon-btn ${this._refreshing ? "spin" : ""}" data-action="refresh" title="Actualizar ahora${
          d.last_update ? ` · última ${esc(this._ago(d.last_update))}` : ""
        }"><ha-icon icon="mdi:refresh"></ha-icon></button>`
      : "";
    return `
      <header>
        <div class="brand">
          <div class="mark"><ha-icon icon="mdi:leaf"></ha-icon></div>
          <div>
            <div class="title">${esc(title)}</div>
            <div class="sub">${esc(cups)}${d?.last_update ? ` · ${esc(this._ago(d.last_update))}` : ""}</div>
          </div>
        </div>
        <div class="actions">${stale}${token}${refresh}</div>
      </header>`;
  }

  _renderPeriod(d) {
    const p = d.period;
    if (!p) return "";
    const est = isNum(p.estimated_amount) && p.estimated_amount > 0 ? p.estimated_amount : null;
    const ratio = est && isNum(p.amount) ? Math.min(p.amount / est, 1) : 0;
    const C = 2 * Math.PI * 52;
    const cmp = p.previous_comparison;
    let trend = "";
    if (isNum(cmp)) {
      const up = cmp > 0;
      trend = `<span class="trend ${up ? "bad" : "ok"}" title="Frente al mismo punto del período anterior">
        <ha-icon icon="${up ? "mdi:trending-up" : "mdi:trending-down"}"></ha-icon>${up ? "+" : ""}${this._num(cmp, 1)} %</span>`;
    }
    const range = p.start
      ? `${this._date(p.start)} → ${this._date(p.last_data)}${isNum(p.elapsed_days) ? ` · ${p.elapsed_days} días` : ""}`
      : "";
    const e = d.entities || {};
    return `
      <section class="period">
        <div class="hero" data-action="more-info" data-value="${esc(e.consumption_amount || "")}">
          <div class="label">Período actual</div>
          <div class="amount">${this._bigEur(p.amount)}</div>
          <div class="meta">
            <span class="kwh"><ha-icon icon="mdi:lightning-bolt"></ha-icon>${this._num(p.kwh, 0)} kWh</span>
            ${trend}
          </div>
          <div class="range">${esc(range)}</div>
        </div>
        <div class="ring" data-action="more-info" data-value="${esc(e.estimated_consumption_amount || "")}"
             title="Importe actual frente a la estimación de Niba para todo el período">
          <svg viewBox="0 0 120 120" aria-hidden="true">
            <defs>
              <linearGradient id="g-ring" x1="0" y1="0" x2="1" y2="1">
                <stop offset="0" stop-color="var(--niba-energy)"/>
                <stop offset="1" stop-color="var(--niba-money)"/>
              </linearGradient>
            </defs>
            <circle class="track" cx="60" cy="60" r="52"/>
            <circle class="value" cx="60" cy="60" r="52" stroke="url(#g-ring)"
              stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - ratio)}" style="--from:${C}"/>
          </svg>
          <div class="ring-text">
            ${est ? `<div class="pct">${Math.round(ratio * 100)}<small>%</small></div><div class="of">de ${this._eur(est, 0)}</div><div class="cap">estimado</div>` : `<div class="of">Sin estimación</div>`}
          </div>
        </div>
      </section>`;
  }

  _tile(icon, label, value, sub, entity, tone = "") {
    return `
      <button class="tile ${tone}" ${entity ? `data-action="more-info" data-value="${esc(entity)}"` : ""}>
        <ha-icon icon="${icon}"></ha-icon>
        <div class="t-label">${label}</div>
        <div class="t-value">${value}</div>
        <div class="t-sub">${sub}</div>
      </button>`;
  }

  _renderTiles(d) {
    const p = d.period || {};
    const b = d.balance || {};
    const e = d.entities || {};
    const tiles = [
      this._tile(
        "mdi:chart-timeline-variant",
        "Media diaria",
        `${this._num(p.daily_kwh, 1)}<small> kWh</small>`,
        this._eur(p.daily_amount),
        e.daily_average_value,
        "energy",
      ),
    ];
    if (isNum(b.amount))
      tiles.push(
        this._tile(
          "mdi:wallet-outline",
          "Monedero",
          this._eur(b.amount),
          isNum(b.pending) && b.pending ? `${this._eur(b.pending)} pendiente` : "Disponible",
          e.balance_amount,
          "money",
        ),
      );
    if (d.self_consumption || (isNum(b.solar_battery) && b.solar_battery > 0))
      tiles.push(
        this._tile(
          "mdi:solar-power-variant-outline",
          "Batería solar",
          this._eur(b.solar_battery),
          "De tus excedentes",
          e.solar_battery,
          "solar",
        ),
      );
    else if (isNum(p.estimated_kwh))
      tiles.push(
        this._tile(
          "mdi:flag-checkered",
          "Estimado",
          `${this._num(p.estimated_kwh, 0)}<small> kWh</small>`,
          this._eur(p.estimated_amount),
          e.estimated_consumption_value,
          "energy",
        ),
      );
    return `<section class="tiles">${tiles.join("")}</section>`;
  }

  _renderDaily(d) {
    const all = d.days || [];
    if (!all.length) return "";
    const days = all.slice(-this._config.days);
    const hasAmount = days.some((x) => isNum(x.amount));
    const metric = hasAmount ? this._metric : "kwh";
    const val = (x) => (metric === "eur" ? x.amount : x.kwh);
    const values = days.map(val).filter(isNum);
    const exports = days.map((x) => x.export_kwh).filter(isNum);
    const showExport = metric === "kwh" && exports.some((v) => v > 0);
    const upMax = Math.max(...values, 0.001);
    const exMax = showExport ? Math.max(...exports, 0) : 0;
    // The export area gets the share of the height its largest bar needs,
    // clamped so small exports stay readable and large ones leave room.
    const downShare = showExport ? Math.min(Math.max(exMax / (upMax + exMax), 0.18), 0.45) : 0;
    const avg = values.length ? values.reduce((a, b) => a + b, 0) / values.length : 0;
    const fmt = (v) => (metric === "eur" ? this._eur(v) : `${this._num(v, 1)} kWh`);
    const peak = Math.max(...values);
    const selected = this._day && days.find((x) => x.date === this._day);

    const cols = days
      .map((x, i) => {
        const v = val(x);
        const h = isNum(v) ? Math.max((v / upMax) * 100, 1.5) : 0;
        const ex = showExport && isNum(x.export_kwh) && exMax ? (x.export_kwh / exMax) * 100 : 0;
        const wd = parseDate(x.date)?.getDay();
        const tip = `<b>${esc(this._date(x.date, { weekday: "short", day: "numeric", month: "short" }))}</b>
          <span>${fmt(v)}</span>${metric === "kwh" && isNum(x.amount) ? `<span>${this._eur(x.amount)}</span>` : ""}
          ${showExport && x.export_kwh ? `<span class="solar">↥ ${this._num(x.export_kwh, 1)} kWh vertidos</span>` : ""}`;
        return `
          <div class="col ${wd === 0 || wd === 6 ? "weekend" : ""} ${x.date === this._day ? "sel" : ""} ${v === peak ? "peak" : ""}"
               data-action="day" data-value="${esc(x.date)}" data-tip="${esc(tip)}" style="--i:${i}">
            <div class="up"><i style="height:${h}%"></i></div>
            ${showExport ? `<div class="down"><i style="height:${ex}%"></i></div>` : ""}
          </div>`;
      })
      .join("");

    const toggle = hasAmount
      ? `<div class="seg">
          <button class="${metric === "kwh" ? "on" : ""}" data-action="metric" data-value="kwh">kWh</button>
          <button class="${metric === "eur" ? "on" : ""}" data-action="metric" data-value="eur">€</button>
        </div>`
      : "";
    const first = days[0]?.date;
    const last = days[days.length - 1]?.date;

    return `
      <section class="daily">
        <div class="sec-head">
          <div><div class="label">Últimos ${days.length} días</div>
          <div class="sec-sub"><span class="dash"></span>Media ${fmt(avg)}${showExport ? ` · <span class="solar">▼ vertido</span>` : ""} · toca un día</div></div>
          ${toggle}
        </div>
        <div class="chart bars ${showExport ? "with-export" : ""} ${metric}" style="--down:${downShare}">
          <div class="avg" style="bottom:${(downShare + (1 - downShare) * (avg / upMax)) * 100}%"></div>
          ${cols}
        </div>
        <div class="axis"><span>${esc(this._date(first))}</span><span>${esc(this._date(last))}</span></div>
        ${selected ? this._renderHours(selected) : ""}
      </section>`;
  }

  _renderHours(day) {
    const hours = (day.hours || []).map((v) => (isNum(v) ? v : 0));
    if (hours.length < 2) return "";
    const max = Math.max(...hours, 0.001);
    const n = hours.length;
    const pts = hours.map((v, i) => [(i / (n - 1)) * 100, 100 - (v / max) * 92]);
    // Monotone-ish smoothing with mid-point quadratic curves.
    let path = `M ${pts[0][0]} ${pts[0][1]}`;
    for (let i = 1; i < pts.length; i++) {
      const [x0, y0] = pts[i - 1];
      const [x1, y1] = pts[i];
      const mx = (x0 + x1) / 2;
      path += ` C ${mx} ${y0}, ${mx} ${y1}, ${x1} ${y1}`;
    }
    const area = `${path} L 100 100 L 0 100 Z`;
    const peakIdx = hours.indexOf(Math.max(...hours));
    const [px, py] = pts[peakIdx];
    const total = hours.reduce((a, b) => a + b, 0);
    const night = hours.slice(0, 8).reduce((a, b) => a + b, 0);
    return `
      <div class="hours">
        <div class="sec-head">
          <div><div class="label">${esc(this._date(day.date, { weekday: "long", day: "numeric", month: "long" }))}</div>
          <div class="sec-sub">${this._num(total, 2)} kWh · pico ${String(peakIdx).padStart(2, "0")}:00 (${this._num(hours[peakIdx], 2)} kWh)${
            total ? ` · ${Math.round((night / total) * 100)} % de 0 a 8 h` : ""
          }</div></div>
          <button class="icon-btn" data-action="day" data-value="${esc(day.date)}" title="Cerrar"><ha-icon icon="mdi:close"></ha-icon></button>
        </div>
        <div class="curve">
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
            <defs>
              <linearGradient id="g-area" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0" stop-color="var(--niba-energy)" stop-opacity=".45"/>
                <stop offset="1" stop-color="var(--niba-energy)" stop-opacity="0"/>
              </linearGradient>
            </defs>
            <path d="${area}" fill="url(#g-area)"/>
            <path d="${path}" fill="none" stroke="var(--niba-energy)" stroke-width="1.6" vector-effect="non-scaling-stroke"/>
          </svg>
          <i class="peak-dot" style="left:${px}%;top:${py}%"></i>
        </div>
        <div class="axis hours-axis"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>
      </div>`;
  }

  _statusOf(status) {
    for (const [re, label, tone] of STATUS) if (re.test(status || "")) return { label, tone };
    return { label: status || "", tone: "" };
  }

  _renderBills(d) {
    const bills = (d.bills || []).slice(0, 12);
    if (!bills.length) return "";
    const idx = Math.min(this._bill, bills.length - 1);
    const bill = bills[idx];
    const chrono = [...bills].reverse();
    const max = Math.max(...chrono.map((b) => b.total || 0), 0.001);
    const totals = chrono.map((b) => b.total).filter(isNum);
    const avg = totals.length ? totals.reduce((a, b) => a + b, 0) / totals.length : 0;

    const bars = chrono
      .map((b, i) => {
        const real = bills.length - 1 - i;
        const h = isNum(b.total) ? Math.max((b.total / max) * 100, 2) : 0;
        const tip = `<b>${esc(this._date(b.start))} → ${esc(this._date(b.end))}</b><span>${this._eur(b.total)}</span>${
          isNum(b.kwh) ? `<span>${this._num(b.kwh, 0)} kWh</span>` : ""
        }`;
        return `
          <div class="col bill ${real === idx ? "sel" : ""}" data-action="bill" data-value="${real}" data-tip="${esc(tip)}" style="--i:${i}">
            <div class="up"><i style="height:${h}%"></i></div>
            <span class="m">${esc(this._date(b.end, { month: "short" }))}</span>
          </div>`;
      })
      .join("");

    const st = this._statusOf(bill.status);
    const parts = [
      ["Energía", bill.energy, "energy"],
      ["Potencia", bill.power, "power"],
      ["Alquiler contador", bill.rental, "rental"],
      ["Impuestos", bill.tax, "tax"],
    ].filter(([, v]) => isNum(v) && v > 0);
    const discount = isNum(bill.self_consumption_discount) ? Math.abs(bill.self_consumption_discount) : 0;
    const known = parts.reduce((a, [, v]) => a + v, 0);
    if (isNum(bill.total) && parts.length) {
      const other = bill.total - known + discount;
      if (other > 0.05) parts.push(["Otros cargos", other, "other"]);
    }
    const gross = parts.reduce((a, [, v]) => a + v, 0) || 1;
    const stack = parts
      .map(([label, v, k]) => `<i class="k-${k}" style="flex:${v / gross}" title="${esc(label)} · ${this._eur(v)}"></i>`)
      .join("");
    const legend = parts
      .map(
        ([label, v, k]) =>
          `<div class="lg"><i class="k-${k}"></i><span>${esc(label)}</span><b>${this._eur(v)}</b><em>${Math.round(
            (v / gross) * 100,
          )} %</em></div>`,
      )
      .join("");
    const perKwh = isNum(bill.total) && isNum(bill.kwh) && bill.kwh > 0 ? bill.total / bill.kwh : null;
    const vsAvg = isNum(bill.total) && avg ? ((bill.total - avg) / avg) * 100 : null;

    return `
      <section class="bills">
        <div class="sec-head">
          <div><div class="label">Facturas</div>
          <div class="sec-sub">Media ${this._eur(avg)} en las últimas ${totals.length}</div></div>
        </div>
        <div class="chart bars bills-chart">
          <div class="avg" style="bottom:calc(18px + (100% - 18px) * ${avg / max})"></div>
          ${bars}
        </div>
        <div class="bill-card" data-action="more-info" data-value="${esc(d.entities?.last_bill_amount || "")}">
          <div class="bill-head">
            <div>
              <div class="bill-period">${esc(this._date(bill.start, { day: "numeric", month: "short", year: "numeric" }))} → ${esc(
                this._date(bill.end, { day: "numeric", month: "short", year: "numeric" }),
              )}</div>
              <div class="bill-meta">${isNum(bill.kwh) ? `${this._num(bill.kwh, 0)} kWh` : ""}${
                perKwh ? ` · ${this._eur(perKwh, 3)}/kWh` : ""
              }${isNum(vsAvg) ? ` · <span class="${vsAvg > 0 ? "bad" : "ok"}">${vsAvg > 0 ? "+" : ""}${this._num(vsAvg, 0)} % vs media</span>` : ""}</div>
            </div>
            <div class="bill-total">
              <div>${this._eur(bill.total)}</div>
              ${st.label ? `<span class="pill ${st.tone}">${esc(st.label)}</span>` : ""}
            </div>
          </div>
          ${parts.length ? `<div class="stack">${stack}</div><div class="legend">${legend}</div>` : ""}
          ${
            discount
              ? `<div class="discount"><ha-icon icon="mdi:solar-power-variant"></ha-icon>Descuento por autoconsumo <b>−${this._eur(discount)}</b></div>`
              : ""
          }
        </div>
      </section>`;
  }

  _renderSkeleton() {
    return `<div class="skeleton"><i style="height:64px"></i><div class="row"><i></i><i></i><i></i></div><i style="height:120px"></i></div>`;
  }

  _renderMessage(icon, text) {
    return `<div class="message"><ha-icon icon="${icon}"></ha-icon><span>${esc(text)}</span></div>`;
  }
}

/* ── Visual editor ────────────────────────────────────────────────────────── */

const SCHEMA = [
  { name: "entry_id", selector: { config_entry: { integration: "niba" } } },
  { name: "title", selector: { text: {} } },
  { name: "days", selector: { number: { min: 7, max: 35, step: 1, mode: "slider" } } },
  {
    type: "grid",
    name: "",
    schema: [
      { name: "show_period", selector: { boolean: {} } },
      { name: "show_tiles", selector: { boolean: {} } },
      { name: "show_daily", selector: { boolean: {} } },
      { name: "show_bills", selector: { boolean: {} } },
    ],
  },
];

const LABELS = {
  entry_id: "Punto de suministro",
  title: "Título",
  days: "Días en la gráfica diaria",
  show_period: "Período actual",
  show_tiles: "Media, monedero y batería",
  show_daily: "Gráfica diaria",
  show_bills: "Facturas",
};

class NibaCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._form) this._form.hass = hass;
    else this._render();
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (s) => LABELS[s.name] ?? s.name;
      this._form.addEventListener("value-changed", (ev) => {
        const config = { ...ev.detail.value };
        for (const [k, v] of Object.entries(config)) if (v === "" || v === undefined || DEFAULTS[k] === v) delete config[k];
        config.type = this._config.type;
        this._config = config;
        this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
      });
      this.appendChild(this._form);
    }
    this._form.hass = this._hass;
    this._form.schema = SCHEMA;
    this._form.data = { ...DEFAULTS, ...this._config };
  }
}

/* ── Styles ───────────────────────────────────────────────────────────────── */

const STYLE = `
:host {
  --niba-energy: var(--niba-energy-color, #7dd3fc);
  --niba-money: var(--niba-money-color, #c4b5fd);
  --niba-solar: var(--niba-solar-color, #86efac);
  --niba-ok: #6ee7b7;
  --niba-warn: #fcd34d;
  --niba-bad: #fda4af;
  --niba-fg: var(--primary-text-color, #f4f6fb);
  --niba-dim: var(--secondary-text-color, rgba(244,246,251,.55));
  --niba-line: color-mix(in srgb, var(--niba-fg) 8%, transparent);
  --niba-fill: color-mix(in srgb, var(--niba-fg) 4%, transparent);
  --niba-fill-2: color-mix(in srgb, var(--niba-fg) 7%, transparent);
  display: block;
}
ha-card { overflow: hidden; height: 100%; }
.card { container-type: inline-size; position: relative; padding: 18px 18px 20px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 18px; color: var(--niba-fg);
  font-variant-numeric: tabular-nums; }
button { font: inherit; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; text-align: inherit; }
ha-icon { --mdc-icon-size: 18px; display: inline-flex; }
small { font-size: .62em; font-weight: 500; color: var(--niba-dim); }
.ok { color: var(--niba-ok); } .warn { color: var(--niba-warn); } .bad { color: var(--niba-bad); }

/* header */
header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.brand { display: flex; align-items: center; gap: 12px; min-width: 0; }
.mark { width: 38px; height: 38px; border-radius: 13px; display: grid; place-items: center; flex: none;
  background: linear-gradient(135deg, color-mix(in srgb, var(--niba-solar) 55%, transparent), color-mix(in srgb, var(--niba-energy) 45%, transparent));
  box-shadow: inset 0 1px 0 rgba(255,255,255,.25), 0 6px 18px -6px color-mix(in srgb, var(--niba-solar) 60%, transparent); }
.mark ha-icon { --mdc-icon-size: 20px; color: #06110b; }
.title { font-size: 1.05rem; font-weight: 600; letter-spacing: -.01em; }
.sub { font-size: .74rem; color: var(--niba-dim); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.actions { display: flex; align-items: center; gap: 6px; }
.chip { display: inline-flex; align-items: center; gap: 5px; height: 26px; padding: 0 10px; border-radius: 99px;
  font-size: .72rem; font-weight: 600; white-space: nowrap; background: var(--niba-fill-2); color: var(--niba-dim); }
.chip ha-icon { --mdc-icon-size: 14px; }
.chip.warn { background: color-mix(in srgb, var(--niba-warn) 16%, transparent); color: var(--niba-warn); }
.chip.bad { background: color-mix(in srgb, var(--niba-bad) 16%, transparent); color: var(--niba-bad); }
.icon-btn { width: 32px; height: 32px; border-radius: 11px; display: grid; place-items: center; color: var(--niba-dim);
  transition: background .2s, color .2s; }
.icon-btn:hover { background: var(--niba-fill-2); color: var(--niba-fg); }
.icon-btn.spin ha-icon { animation: spin 1s linear infinite; color: var(--niba-energy); }

/* labels */
.label { font-size: .68rem; font-weight: 700; letter-spacing: .09em; text-transform: uppercase; color: var(--niba-dim); }
.sec-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
.sec-sub { font-size: .76rem; color: var(--niba-dim); margin-top: 3px; }

/* period */
.period { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 12px; }
.hero { cursor: pointer; min-width: 0; }
.amount { margin: 4px 0 6px; line-height: 1; letter-spacing: -.035em; white-space: nowrap; }
.amount .int { font-size: 3rem; font-weight: 300; }
.amount .dec { font-size: 1.6rem; font-weight: 300; color: var(--niba-dim); }
.amount .cur { font-size: 1.4rem; font-weight: 400; color: var(--niba-dim); margin-left: 4px; }
.meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: .86rem; }
.kwh { display: inline-flex; align-items: center; gap: 4px; color: var(--niba-energy); font-weight: 600; }
.kwh ha-icon { --mdc-icon-size: 16px; }
.trend { display: inline-flex; align-items: center; gap: 3px; padding: 2px 8px 2px 6px; border-radius: 99px; font-size: .76rem; font-weight: 700;
  background: color-mix(in srgb, currentColor 13%, transparent); }
.trend ha-icon { --mdc-icon-size: 15px; }
.range { font-size: .74rem; color: var(--niba-dim); margin-top: 8px; }
.ring { position: relative; width: 116px; height: 116px; cursor: pointer; }
.ring svg { width: 100%; height: 100%; transform: rotate(-90deg); overflow: visible; }
.ring circle { fill: none; stroke-width: 9; }
.ring .track { stroke: var(--niba-fill-2); }
.ring .value { stroke-linecap: round; filter: drop-shadow(0 0 6px color-mix(in srgb, var(--niba-energy) 45%, transparent));
  transition: stroke-dashoffset 1.2s cubic-bezier(.2,.8,.2,1); }
.animate .ring .value { animation: ring 1.3s cubic-bezier(.2,.8,.2,1) both; }
.ring-text { position: absolute; inset: 0; display: grid; place-content: center; text-align: center; }
.pct { font-size: 1.65rem; font-weight: 300; letter-spacing: -.03em; line-height: 1; }
.of { font-size: .72rem; font-weight: 600; margin-top: 4px; }
.cap { font-size: .62rem; color: var(--niba-dim); text-transform: uppercase; letter-spacing: .08em; }

/* tiles */
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(96px, 1fr)); gap: 10px; }
.tile { position: relative; padding: 12px 12px 11px; border-radius: 16px; background: var(--niba-fill);
  box-shadow: inset 0 1px 0 color-mix(in srgb, var(--niba-fg) 7%, transparent); transition: background .2s, transform .2s; overflow: hidden; }
.tile:hover { background: var(--niba-fill-2); transform: translateY(-1px); }
.tile::after { content: ""; position: absolute; inset: auto -20% -60% auto; width: 90px; height: 90px; border-radius: 50%;
  background: var(--tone); opacity: .10; filter: blur(18px); pointer-events: none; }
.tile.energy { --tone: var(--niba-energy); } .tile.money { --tone: var(--niba-money); } .tile.solar { --tone: var(--niba-solar); }
.tile ha-icon { color: var(--tone); --mdc-icon-size: 18px; }
.t-label { font-size: .7rem; color: var(--niba-dim); margin-top: 8px; }
.t-value { font-size: 1.12rem; font-weight: 600; letter-spacing: -.01em; margin-top: 2px; white-space: nowrap; }
.t-sub { font-size: .7rem; color: var(--niba-dim); margin-top: 1px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* segmented */
.seg { display: inline-flex; padding: 3px; border-radius: 11px; background: var(--niba-fill-2); }
.seg button { padding: 4px 11px; border-radius: 8px; font-size: .74rem; font-weight: 700; color: var(--niba-dim); transition: all .2s; }
.seg button.on { background: color-mix(in srgb, var(--niba-fg) 12%, transparent); color: var(--niba-fg); }

/* bar charts */
.chart { position: relative; display: flex; align-items: stretch; gap: 3px; height: 128px; }
.col { flex: 1; display: flex; flex-direction: column; min-width: 0; cursor: pointer; border-radius: 6px; }
.col .up { flex: 1; display: flex; align-items: flex-end; }
.col .down { flex: 0 0 calc(var(--down) * 100%); display: flex; align-items: flex-start; border-top: 1px solid var(--niba-line); }
.col i { display: block; width: 100%; border-radius: 5px 5px 2px 2px; transform-origin: bottom;
  background: linear-gradient(180deg, var(--bar) 0%, color-mix(in srgb, var(--bar) 35%, transparent) 100%);
  opacity: .78; transition: opacity .2s, filter .2s; }
.col .down i { border-radius: 2px 2px 5px 5px; transform-origin: top; --bar: var(--niba-solar);
  background: linear-gradient(0deg, var(--bar), color-mix(in srgb, var(--bar) 35%, transparent)); }
.bars.kwh .col .up i { --bar: var(--niba-energy); }
.bars.eur .col .up i { --bar: var(--niba-money); }
.col.weekend .up i { opacity: .55; }
.col:hover i, .col.sel i { opacity: 1; filter: brightness(1.15) drop-shadow(0 0 8px color-mix(in srgb, var(--bar) 55%, transparent)); }
.chart:hover .col:not(:hover):not(.sel) i { opacity: .4; }
.col.sel { background: color-mix(in srgb, var(--niba-fg) 7%, transparent); }
.col.sel .up i { --bar: var(--niba-fg); }
.animate .col i { animation: grow .7s cubic-bezier(.2,.8,.2,1) both; animation-delay: calc(var(--i) * 18ms); }
.avg { position: absolute; left: 0; right: 0; height: 0; border-top: 1px dashed color-mix(in srgb, var(--niba-fg) 30%, transparent);
  pointer-events: none; z-index: 1; }
.dash { display: inline-block; width: 14px; margin: 0 6px 3px 0; border-top: 1px dashed color-mix(in srgb, var(--niba-fg) 45%, transparent); }
.sec-sub .solar { color: var(--niba-solar); }
.axis { display: flex; justify-content: space-between; font-size: .66rem; color: var(--niba-dim); margin-top: 6px; }

/* hourly curve */
.hours { margin-top: 16px; padding: 14px 14px 10px; border-radius: 16px; background: var(--niba-fill);
  animation: rise .35s cubic-bezier(.2,.8,.2,1) both; }
.hours .label { text-transform: none; letter-spacing: 0; font-size: .86rem; color: var(--niba-fg); font-weight: 600; }
.hours .label::first-letter { text-transform: uppercase; }
.curve { position: relative; height: 84px; }
.curve svg { width: 100%; height: 100%; display: block; overflow: visible; }
.peak-dot { position: absolute; width: 9px; height: 9px; margin: -4.5px 0 0 -4.5px; border-radius: 50%; background: var(--niba-energy);
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--niba-energy) 25%, transparent), 0 0 14px var(--niba-energy); }

/* bills */
.bills-chart { height: 108px; }
.bills-chart .col { gap: 4px; }
.bills-chart .col .up i { --bar: var(--niba-money); }
.bills-chart .m { font-size: .6rem; color: var(--niba-dim); text-align: center; height: 14px; text-transform: capitalize; }
.bills-chart .col.sel .m { color: var(--niba-fg); font-weight: 700; }
.bill-card { margin-top: 14px; padding: 14px; border-radius: 16px; background: var(--niba-fill); cursor: pointer;
  box-shadow: inset 0 1px 0 color-mix(in srgb, var(--niba-fg) 6%, transparent); }
.bill-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
.bill-period { font-size: .9rem; font-weight: 600; }
.bill-meta { font-size: .74rem; color: var(--niba-dim); margin-top: 3px; }
.bill-total { text-align: right; font-size: 1.35rem; font-weight: 500; letter-spacing: -.02em; display: grid; justify-items: end; gap: 4px; }
.pill { font-size: .64rem; font-weight: 700; letter-spacing: .04em; text-transform: uppercase; padding: 2px 8px; border-radius: 99px;
  background: color-mix(in srgb, currentColor 14%, transparent); color: var(--niba-dim); }
.pill.ok { color: var(--niba-ok); } .pill.warn { color: var(--niba-warn); } .pill.bad { color: var(--niba-bad); }
.stack { display: flex; gap: 3px; height: 10px; margin: 14px 0 10px; border-radius: 99px; overflow: hidden; }
.stack i { display: block; min-width: 4px; }
.legend { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 14px; }
.lg { display: grid; grid-template-columns: 8px 1fr auto auto; align-items: center; gap: 7px; font-size: .74rem; }
.lg i { width: 8px; height: 8px; border-radius: 3px; }
.lg span { color: var(--niba-dim); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.lg em { font-style: normal; color: var(--niba-dim); font-size: .66rem; min-width: 30px; text-align: right; }
.k-energy { background: var(--niba-energy); } .k-power { background: var(--niba-money); } .k-rental { background: #f9a8d4; }
.k-tax { background: #fcd34d; } .k-other { background: color-mix(in srgb, var(--niba-fg) 35%, transparent); }
.discount { display: flex; align-items: center; gap: 6px; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--niba-line);
  font-size: .76rem; color: var(--niba-solar); }
.discount b { margin-left: auto; }

/* tooltip */
.tip { position: absolute; z-index: 5; transform: translate(-50%, -100%); pointer-events: none; opacity: 0;
  padding: 8px 11px; border-radius: 12px; font-size: .74rem; display: grid; gap: 2px; white-space: nowrap;
  background: color-mix(in srgb, var(--card-background-color, #111) 70%, rgba(10,12,18,.85));
  backdrop-filter: blur(14px) saturate(160%); -webkit-backdrop-filter: blur(14px) saturate(160%);
  box-shadow: 0 10px 30px -10px rgba(0,0,0,.6), inset 0 1px 0 rgba(255,255,255,.08); transition: opacity .15s; }
.tip.show { opacity: 1; }
.tip b { font-weight: 600; text-transform: capitalize; }
.tip span { color: var(--niba-dim); }
.tip .solar { color: var(--niba-solar); }

/* states */
.skeleton { display: grid; gap: 12px; }
.skeleton .row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.skeleton i { display: block; height: 70px; border-radius: 16px;
  background: linear-gradient(90deg, var(--niba-fill) 0%, var(--niba-fill-2) 50%, var(--niba-fill) 100%);
  background-size: 200% 100%; animation: shimmer 1.4s linear infinite; }
.message { display: flex; align-items: center; gap: 10px; padding: 18px; border-radius: 16px; background: var(--niba-fill);
  color: var(--niba-dim); font-size: .86rem; }

@keyframes grow { from { transform: scaleY(0); } }
@keyframes ring { from { stroke-dashoffset: var(--from); } }
@keyframes rise { from { opacity: 0; transform: translateY(6px); } }
@keyframes spin { to { transform: rotate(360deg); } }
@keyframes shimmer { to { background-position: -200% 0; } }
@media (prefers-reduced-motion: reduce) { *, *::before, *::after { animation: none !important; transition: none !important; } }
@container (max-width: 360px) {
  .ring { width: 96px; height: 96px; } .pct { font-size: 1.35rem; } .amount .int { font-size: 2.5rem; }
  .tiles { gap: 8px; } .tile { padding: 10px; } .t-value { font-size: 1rem; }
  .legend { grid-template-columns: 1fr; } .brand .sub { max-width: 150px; }
}
`;

if (!customElements.get("niba-card")) customElements.define("niba-card", NibaCard);
if (!customElements.get("niba-card-editor")) customElements.define("niba-card-editor", NibaCardEditor);

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "niba-card")) {
  window.customCards.push({
    type: "niba-card",
    name: "Niba",
    description: "Período en curso, consumo diario por horas, monedero y facturas de Niba.",
    preview: true,
    documentationURL: "https://github.com/eclyptox/niba-ha#tarjeta",
  });
}

console.info(`%c NIBA-CARD %c ${VERSION} `, "background:#86efac;color:#06110b;font-weight:700;border-radius:4px 0 0 4px", "background:#1f2937;color:#e5e7eb;border-radius:0 4px 4px 0");
