let trendChart = null;
let activeMetric = "temp";
let activeRange = "24h";
const historyCache = {};
const HISTORY_TTL_MS = 5 * 60 * 1000;

let activeRecordsPeriod = "all";
const recordsCache = {};
const RECORDS_TTL_MS = 10 * 60 * 1000;

let sunTargetEpoch = null;
let sunCountdownLabel = "Daylight left";

let camIsNight = false;
let camResumeText = null;

let loadedTimelapseVersion = null;
let pendingTimelapseVersion = null;
let lastFallbackReloadDate = null;

let forecastData = null;
let activeForecastView = "7d";

let activeRadarLayer = "radar";

const WINDY_COORDS = { lat: -27.4028, lon: 152.9282 };
const WINDY_LAYERS = {
  radar: {
    title: "Live Rain Radar — Ferny Grove",
    overlay: "radar",
    product: "radar",
    zoom: 9,
  },
  rain: {
    title: "Rain & Thunder Forecast — Ferny Grove",
    overlay: "rain",
    product: "ecmwf",
    zoom: 8,
  },
  wind: {
    title: "Live Wind Map — Ferny Grove",
    overlay: "wind",
    product: "ecmwf",
    zoom: 8,
  },
  satellite: {
    title: "Satellite Cloud View — South East QLD",
    overlay: "satellite",
    product: "satellite",
    zoom: 7,
  },
};

const RECORDS_TITLES = {
  all: "All-Time Station Records",
  year: "This Year's Station Records",
  month: "This Month's Station Records",
};

const METRIC_CONFIG = {
  temp: {
    label: "Temperature (°C)",
    color: "#fb923c",
    bg: "rgba(251, 146, 60, 0.14)",
    type: "line",
    beginAtZero: false,
  },
  wbgt: {
    label: "Heat Stress WBGT (°C)",
    color: "#f43f5e",
    bg: "rgba(244, 63, 94, 0.14)",
    type: "line",
    beginAtZero: false,
    suggestedMax: 32,
    thresholds: [
      { value: 26, label: "High ≥ 26°C", color: "#fbbf24" },
      { value: 28, label: "Very High ≥ 28°C", color: "#fb923c" },
      { value: 31, label: "Extreme ≥ 31°C", color: "#f87171" },
    ],
  },
  barometer: {
    label: "Barometer (hPa)",
    color: "#38bdf8",
    bg: "rgba(56, 189, 248, 0.14)",
    type: "line",
    beginAtZero: false,
  },
  rain: {
    label: "Rainfall (mm)",
    color: "#60a5fa",
    bg: "rgba(96, 165, 250, 0.55)",
    type: "bar",
    beginAtZero: true,
  },
  solar: {
    label: "Solar Radiation (W/m²)",
    type: "line",
    color: "#fbbf24",
    bg: "rgba(251, 191, 36, 0.16)",
    beginAtZero: true,
    suggestedMax: 1000,
    integerTicks: true,
  },
  co2: {
    label: "CO₂ (ppm)",
    color: "#34d399",
    bg: "rgba(52, 211, 153, 0.14)",
    type: "line",
    beginAtZero: false,
    suggestedMax: 850,
    thresholds: [
      { value: 800, label: "Good ≤ 800", color: "#34d399" },
      { value: 1000, label: "Fair ≤ 1000", color: "#fbbf24" },
      { value: 1500, label: "Poor ≤ 1500", color: "#fb923c" },
    ],
  },
  pm25: {
    label: "PM2.5 (µg/m³)",
    type: "line",
    color: "#2dd4bf",
    bg: "rgba(45, 212, 191, 0.16)",
    beginAtZero: true,
    suggestedMax: 30,
    thresholds: [
      { value: 25, label: "QLD 1h Guideline (25)", color: "#fb923c" },
      { value: 50, label: "Very Poor (50)", color: "#f87171" },
    ],
  },
  pm10: {
    label: "PM10 (µg/m³)",
    color: "#a78bfa",
    bg: "rgba(167, 139, 250, 0.14)",
    type: "line",
    beginAtZero: true,
    suggestedMax: 30,
    thresholds: [
      { value: 25, label: "Good ≤ 25", color: "#34d399" },
      { value: 50, label: "Fair ≤ 50", color: "#fbbf24" },
      { value: 100, label: "Poor ≤ 100", color: "#fb923c" },
    ],
  },
  lightning: {
    label: "Lightning Strikes",
    color: "#fbbf24",
    bg: "rgba(251, 191, 36, 0.65)",
    type: "bar",
    beginAtZero: true,
    suggestedMax: 5,
    integerTicks: true,
  },
  windrose: {
    label: "Wind Rose (% of readings)",
    type: "polarArea",
  },
};

const thresholdLinesPlugin = {
  id: "thresholdLines",
  afterDatasetsDraw(chart, _args, pluginOptions) {
    const lines = pluginOptions?.lines;
    if (!lines || !lines.length) return;

    const { ctx, chartArea, scales } = chart;
    const yScale = scales.y;
    if (!yScale) return;

    ctx.save();
    lines.forEach((line) => {
      const y = yScale.getPixelForValue(line.value);
      if (y < chartArea.top + 2 || y > chartArea.bottom - 2) return;

      ctx.beginPath();
      ctx.setLineDash([6, 4]);
      ctx.lineWidth = 1.25;
      ctx.strokeStyle = line.color;
      ctx.moveTo(chartArea.left, y);
      ctx.lineTo(chartArea.right, y);
      ctx.stroke();

      ctx.setLineDash([]);
      ctx.font = "600 11px system-ui, -apple-system, sans-serif";
      const padX = 6;
      const textW = ctx.measureText(line.label).width;
      const boxW = textW + padX * 2;
      const boxH = 18;
      const boxX = chartArea.right - boxW - 6;
      const boxY = Math.max(chartArea.top + 2, y - boxH - 3);

      ctx.fillStyle = "rgba(15, 23, 42, 0.85)";
      if (typeof ctx.roundRect === "function") {
        ctx.beginPath();
        ctx.roundRect(boxX, boxY, boxW, boxH, 5);
        ctx.fill();
      } else {
        ctx.fillRect(boxX, boxY, boxW, boxH);
      }

      ctx.fillStyle = line.color;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(line.label, boxX + padX, boxY + boxH / 2 + 0.5);
    });
    ctx.restore();
  },
};

const thresholdLinePlugin = {
  id: "thresholdLine",
  afterDatasetsDraw(chart, _args, opts) {
    if (!opts || opts.value === null || opts.value === undefined) return;
    const yScale = chart.scales && chart.scales.y;
    if (!yScale || !chart.chartArea) return;

    const { left, right, top, bottom } = chart.chartArea;
    const y = yScale.getPixelForValue(opts.value);
    if (!Number.isFinite(y) || y < top || y > bottom) return;

    const ctx = chart.ctx;
    const color = opts.color || "rgba(251, 146, 60, 0.85)";

    ctx.save();
    ctx.beginPath();
    ctx.setLineDash([6, 4]);
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = color;
    ctx.moveTo(left, y);
    ctx.lineTo(right, y);
    ctx.stroke();

    if (opts.label) {
      ctx.setLineDash([]);
      ctx.font = '600 11px system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
      const padX = 6;
      const boxH = 18;
      const textW = ctx.measureText(opts.label).width;
      const boxW = textW + padX * 2;
      const boxX = right - boxW - 6;
      // Flip below the line if it sits too close to the top border
      const boxY = (y - boxH - 4 >= top) ? (y - boxH - 4) : (y + 4);

      ctx.fillStyle = "rgba(15, 23, 42, 0.88)";
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      if (typeof ctx.roundRect === "function") {
        ctx.roundRect(boxX, boxY, boxW, boxH, 4);
      } else {
        ctx.rect(boxX, boxY, boxW, boxH);
      }
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = color;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(opts.label, boxX + padX, boxY + boxH / 2 + 0.5);
    }
    ctx.restore();
  },
};

function fmt(val, fallback = "--") {
  return val === null || val === undefined ? fallback : val;
}

function setText(id, value) {
  const el = document.getElementById(id);
  if (el) el.textContent = value;
}

function renderMoonSvg(phaseVal, phaseName) {
  if (phaseVal === null || phaseVal === undefined) return "";
  const t = (((Number(phaseVal) % 28) + 28) % 28) / 28;
  const r = 9;
  const cx = 12;
  const cy = 12;
  const illumRatio = (1 - Math.cos(t * 2 * Math.PI)) / 2;

  let litShape = "";
  if (illumRatio > 0.98) {
    litShape = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="#e2e8f0" />`;
  } else if (illumRatio >= 0.02) {
    // Southern Hemisphere orientation: waxing lit on LEFT, waning lit on RIGHT
    const waxing = t < 0.5;
    const gibbous = t > 0.25 && t < 0.75;
    const rx = Math.abs(Math.cos(t * 2 * Math.PI)) * r;
    const outerSweep = waxing ? 0 : 1;
    const innerSweep = waxing === gibbous ? 0 : 1;
    const terminator = rx < 0.2
      ? `L ${cx} ${cy - r}`
      : `A ${rx.toFixed(2)} ${r} 0 0 ${innerSweep} ${cx} ${cy - r}`;
    litShape = `<path d="M ${cx} ${cy - r} A ${r} ${r} 0 0 ${outerSweep} ${cx} ${cy + r} ${terminator} Z" fill="#e2e8f0" />`;
  }

  return `
    <svg viewBox="0 0 24 24" role="img" aria-label="${phaseName || "Moon phase"}">
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="#1e293b" stroke="#64748b" stroke-width="1.2" />
      ${litShape}
    </svg>
  `;
}

function updateSunCountdown() {
  if (!sunTargetEpoch) return;
  const diffSec = Math.max(0, Math.floor(sunTargetEpoch - Date.now() / 1000));
  const hrs = Math.floor(diffSec / 3600);
  const mins = Math.floor((diffSec % 3600) / 60);
  const formatted = hrs > 0 ? `${hrs}h ${String(mins).padStart(2, "0")}m` : `${mins}m`;
  setText("sun-countdown-label", sunCountdownLabel);
  setText("sun-countdown-value", formatted);
  renderUvWindow();
}

function rateAirMetric(type, val) {
  if (val === null || val === undefined) return { label: "--", cls: "" };
  const n = Number(val);
  if (Number.isNaN(n)) return { label: "--", cls: "" };
  if (type === "co2") {
    if (n <= 800) return { label: "Good", cls: "lvl-good" };
    if (n <= 1000) return { label: "Fair", cls: "lvl-fair" };
    if (n <= 1500) return { label: "Poor", cls: "lvl-poor" };
    return { label: "High", cls: "lvl-bad" };
  }
  if (type === "pm25") {
    if (n < 12.5) return { label: "Good", cls: "lvl-good" };
    if (n < 25)   return { label: "Fair", cls: "lvl-fair" };
    if (n < 50)   return { label: "Poor", cls: "lvl-poor" };
    return { label: "Very Poor", cls: "lvl-bad" };
  }
  if (n <= 25) return { label: "Good", cls: "lvl-good" };
  if (n <= 50) return { label: "Fair", cls: "lvl-fair" };
  if (n <= 100) return { label: "Poor", cls: "lvl-poor" };
  return { label: "Very Poor", cls: "lvl-bad" };
}

function setAqiBadge(id, rating) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = rating.label;
  el.className = `aqi-pill ${rating.cls}`;
}

function rateDewPointComfort(dewC) {
  if (dewC === null || dewC === undefined || !Number.isFinite(Number(dewC))) {
    return { label: "--", cls: "", tip: "Dew point unavailable" };
  }
  const dp = Number(dewC);
  if (dp < 10) {
    return { label: "Crisp / Dry", cls: "comfort-dry", tip: "Low moisture, crisp air" };
  }
  if (dp < 16) {
    return { label: "Comfortable", cls: "comfort-good", tip: "Pleasant humidity for most people" };
  }
  if (dp < 19) {
    return { label: "Slightly Humid", cls: "comfort-mild", tip: "Noticeable warmth and moisture" };
  }
  if (dp < 21) {
    return { label: "Humid", cls: "comfort-fair", tip: "Sticky feel outdoors" };
  }
  if (dp < 24) {
    return { label: "Muggy", cls: "comfort-poor", tip: "Heavy subtropical humidity" };
  }
  return { label: "Oppressive", cls: "comfort-bad", tip: "Very high moisture; heat feels intense" };
}

function rateUvRisk(uvVal) {
  if (uvVal === null || uvVal === undefined || !Number.isFinite(Number(uvVal))) {
    return { label: "--", cls: "", tip: "UV index unavailable" };
  }
  const uv = Number(uvVal);
  if (uv < 3) {
    return { label: "Low", cls: "uv-low", tip: "Low UV: minimal sun protection needed" };
  }
  if (uv < 6) {
    return { label: "Moderate", cls: "uv-mod", tip: "Moderate UV: hat, sunscreen, and shade near midday" };
  }
  if (uv < 8) {
    return { label: "High", cls: "uv-high", tip: "High UV: sun protection required; reduce midday exposure" };
  }
  if (uv < 11) {
    return { label: "Very High", cls: "uv-vhigh", tip: "Very High UV: extra protection required; avoid midday sun" };
  }
  return { label: "Extreme", cls: "uv-ext", tip: "Extreme UV: maximum protection required; skin burns quickly" };
}

function ratePm25(pmVal) {
  if (pmVal === null || pmVal === undefined || !Number.isFinite(Number(pmVal))) {
    return { label: "--", cls: "", tip: "PM2.5 unavailable" };
  }
  const v = Number(pmVal);
  if (v < 12.5) {
    return { label: "Good", cls: "pm25-good", tip: "Good air quality: normal background levels" };
  }
  if (v < 25) {
    return { label: "Fair", cls: "pm25-fair", tip: "Fair air quality: sensitive groups monitor symptoms" };
  }
  if (v < 50) {
    return { label: "Poor", cls: "pm25-poor", tip: "Poor air quality: exceeds 25 µg/m³ hourly guideline" };
  }
  if (v < 150) {
    return { label: "Very Poor", cls: "pm25-vpoor", tip: "Very poor air quality: reduce outdoor activity" };
  }
  return { label: "Extremely Poor", cls: "pm25-ext", tip: "Extremely poor: stay indoors with windows closed" };
}

function rateBarometerCue(baroHpa, delta3h) {
  const hasBaro = baroHpa !== null && baroHpa !== undefined && Number.isFinite(Number(baroHpa));
  const hasDelta = delta3h !== null && delta3h !== undefined && Number.isFinite(Number(delta3h));

  if (!hasDelta) {
    return {
      arrow: "→",
      label: "Barometer Trend",
      text: "Waiting for 3-hour history",
      deltaText: "-- hPa / 3h",
      cls: "cue-neutral",
    };
  }

  const p = hasBaro ? Number(baroHpa) : 1013;
  const rawDelta = Number(delta3h);
  const cleanDelta = Math.abs(rawDelta) < 0.05 ? 0 : rawDelta;
  const sign = cleanDelta > 0 ? "+" : "";
  const deltaText = `${sign}${cleanDelta.toFixed(1)} hPa / 3h`;

  if (cleanDelta <= -3.0) {
    return {
      arrow: "↓",
      label: "Rapid Pressure Drop",
      text: "Stormy or squally weather approaching",
      deltaText,
      cls: "cue-storm",
    };
  }
  if (cleanDelta <= -1.5) {
    if (p < 1010) {
      return {
        arrow: "↘",
        label: "Low & Falling",
        text: "Unsettled — rain or storms likely",
        deltaText,
        cls: "cue-warn",
      };
    }
    return {
      arrow: "↘",
      label: "Pressure Falling",
      text: "Cloud building; change or showers possible",
      deltaText,
      cls: "cue-fair",
    };
  }
  if (cleanDelta >= 3.0) {
    return {
      arrow: "↑",
      label: "Rapid Pressure Rise",
      text: "Clearing quickly; brisk breeze possible",
      deltaText,
      cls: "cue-good",
    };
  }
  if (cleanDelta >= 1.5) {
    if (p >= 1018) {
      return {
        arrow: "↗",
        label: "High & Rising",
        text: "Settled, fine conditions ahead",
        deltaText,
        cls: "cue-good",
      };
    }
    return {
      arrow: "↗",
      label: "Pressure Rising",
      text: "Gradually clearing and improving",
      deltaText,
      cls: "cue-good",
    };
  }

  // Steady within ±1.4 hPa over 3 hours
  if (p >= 1020) {
    return {
      arrow: "→",
      label: "High & Steady",
      text: "Continued fine, settled weather",
      deltaText,
      cls: "cue-good",
    };
  }
  if (p <= 1008) {
    return {
      arrow: "→",
      label: "Low & Steady",
      text: "Unsettled or showery pattern persisting",
      deltaText,
      cls: "cue-fair",
    };
  }
  return {
    arrow: "→",
    label: "Steady Pressure",
    text: "Little change expected in the short term",
    deltaText,
    cls: "cue-neutral",
  };
}

function formatRelativeAge(ageMin, fallbackText) {
  if (ageMin === null || ageMin === undefined) return "No strikes in last 30 days";
  if (ageMin < 1) return "Just now";
  if (ageMin < 60) return `${ageMin}m ago (${fallbackText})`;
  if (ageMin < 1440) {
    const hrs = Math.floor(ageMin / 60);
    const mins = ageMin % 60;
    return `${hrs}h ${mins}m ago (${fallbackText})`;
  }
  return fallbackText || "--";
}

function rateLightning(ageMin, distKm) {
  if (ageMin === null || ageMin === undefined || ageMin > 60) {
    return { label: "All Clear", cls: "lvl-good" };
  }
  if (ageMin <= 30 && distKm !== null && distKm !== undefined && distKm <= 10) {
    return { label: "Storm Nearby", cls: "lvl-bad" };
  }
  if (ageMin <= 30 && distKm !== null && distKm !== undefined && distKm <= 25) {
    return { label: "Active", cls: "lvl-poor" };
  }
  return { label: "Distant", cls: "lvl-fair" };
}

async function fetchWeather() {
  const pill = document.getElementById("status-pill");
  const statusText = document.getElementById("status-text");

  try {
    const res = await fetch("/api/weather", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();

    setText("temp-value", fmt(d.temp));
    setText("feels-like", fmt(d.feels_like));
    setText("dewpoint-value", fmt(d.dewpoint));
    setText("temp-high", `${fmt(d.temp_high)}°C`);
    setText("temp-low", `${fmt(d.temp_low)}°C`);

    setText("humidity-value", fmt(d.humidity));
    setText("barometer-value", fmt(d.barometer));
    const deltaSign = d.barometer_delta > 0 ? "+" : "";
    setText("barometer-trend", `${d.barometer_trend} (${deltaSign}${d.barometer_delta} hPa)`);

    // Hero Dew Point comfort badge
    const dpComfort = rateDewPointComfort(d.dewpoint);
    const dpBadge = document.getElementById("dewpoint-comfort");
    if (dpBadge) {
      dpBadge.textContent = dpComfort.label;
      dpBadge.className = `comfort-pill ${dpComfort.cls}`;
      dpBadge.title = dpComfort.tip;
    }

    // Hero WBGT Heat Stress row
    const hasWbgt = d.wbgt !== null && d.wbgt !== undefined;
    const hasWbgtMax = d.wbgt_max !== null && d.wbgt_max !== undefined;
    const wbgtStatus = d.wbgt_status || { code: "unknown", label: "--", advice: "WBGT heat stress unavailable" };
    const wbgtCls = wbgtStatus.code && wbgtStatus.code !== "unknown" ? `wbgt-${wbgtStatus.code}` : "";

    setText("wbgt-value", hasWbgt ? Number(d.wbgt).toFixed(1) : "--");
    setText("wbgt-max", hasWbgtMax ? Number(d.wbgt_max).toFixed(1) : "--");

    const wbgtBadge = document.getElementById("wbgt-badge");
    if (wbgtBadge) {
      wbgtBadge.textContent = wbgtStatus.label || "--";
      wbgtBadge.className = `wbgt-pill ${wbgtCls}`.trim();
    }

    const wbgtRow = document.getElementById("hero-wbgt-row");
    if (wbgtRow) {
      wbgtRow.className = `hero-wbgt-row ${wbgtCls}`.trim();
      const wbNote =
        d.wetbulb !== null && d.wetbulb !== undefined
          ? ` (Wet-bulb: ${Number(d.wetbulb).toFixed(1)}°C)`
          : "";
      wbgtRow.title = `${wbgtStatus.advice || "Outdoor WBGT heat stress"}${wbNote}`;
    }

    // Hero 3-hour Barometric forecast cue
    const baroCue = rateBarometerCue(d.barometer, d.barometer_delta);
    const cueWrap = document.getElementById("hero-baro-cue");
    if (cueWrap) {
      cueWrap.className = `hero-baro-cue ${baroCue.cls}`;
      if (d.barometer !== null && d.barometer !== undefined) {
        cueWrap.title = `Current barometer: ${d.barometer} hPa (${baroCue.deltaText})`;
      }
    }
    setText("baro-cue-arrow", baroCue.arrow);
    setText("baro-cue-label", baroCue.label);
    setText("baro-cue-delta", baroCue.deltaText);
    setText("baro-cue-text", baroCue.text);

    setText("rain-today", fmt(d.rain_today, "0.0"));
    setText("rain-rate", fmt(d.rain_rate, "0.0"));
    setText("uv-value", fmt(d.uv));
    setText("solar-value", fmt(d.solar));

    setText("wind-speed", fmt(d.wind_speed, "0"));
    setText("wind-gust", fmt(d.wind_gust, "0"));
    setText("wind-max-gust", fmt(d.wind_max_gust, "0"));
    setText("wind-dir-text", `${d.wind_dir_cardinal} (${d.wind_dir_deg}°)`);
    document.getElementById("wind-arrow")?.setAttribute(
      "transform",
      `rotate(${d.wind_dir_deg} 60 60)`
    );

    // UV Risk Level badge
    const uvRisk = rateUvRisk(d.uv);
    const uvBadge = document.getElementById("uv-risk-badge");
    if (uvBadge) {
      uvBadge.textContent = uvRisk.label;
      uvBadge.className = `uv-pill ${uvRisk.cls}`.trim();
      uvBadge.title = uvRisk.tip;
    }

    // Air Quality (CO2, PM10 & PM2.5)
    setText("co2-value", fmt(d.co2));
    setText("co2-max", fmt(d.co2_max));
    setText("pm10-value", fmt(d.pm10_0));
    setText("pm10-max", fmt(d.pm10_0_max));
    setText("pm25-value", fmt(d.pm25));
    setText("pm25-max", fmt(d.pm25_max));

    const rCo2 = rateAirMetric("co2", d.co2);
    const rPm10 = rateAirMetric("pm10", d.pm10_0);
    const rPm25 = rateAirMetric("pm25", d.pm25);
    setAqiBadge("co2-status", rCo2);
    setAqiBadge("pm10-status", rPm10);
    setAqiBadge("pm25-status", rPm25);

    const severity = ["", "lvl-good", "lvl-fair", "lvl-poor", "lvl-bad"];
    const worst = [rCo2, rPm10, rPm25].reduce((a, b) =>
      severity.indexOf(b.cls) > severity.indexOf(a.cls) ? b : a
    );
    const overall = document.getElementById("aqi-overall");
    if (overall) {
      overall.textContent = worst.label;
      overall.className = `badge aqi-badge ${worst.cls}`;
    }

    // Lightning Activity
    const lgtRating = rateLightning(d.lightning_last_age_min, d.lightning_last_dist);
    const lgtStatus = document.getElementById("lgt-status");
    if (lgtStatus) {
      lgtStatus.textContent = lgtRating.label;
      lgtStatus.className = `badge aqi-badge ${lgtRating.cls}`;
    }

    setText("lgt-last-dist", fmt(d.lightning_last_dist));
    setText("lgt-last-time", formatRelativeAge(d.lightning_last_age_min, d.lightning_last_time));
    setText("lgt-today", fmt(d.lightning_today, "0"));
    setText("lgt-1h", fmt(d.lightning_1h, "0"));
    setText(
      "lgt-closest",
      d.lightning_closest_today !== null && d.lightning_closest_today !== undefined
        ? `${d.lightning_closest_today} km`
        : "--"
    );

    const marker = document.getElementById("lgt-marker");
    if (marker) {
      if (d.lightning_last_dist !== null && d.lightning_last_dist !== undefined) {
        const pct = Math.min(100, Math.max(0, (Number(d.lightning_last_dist) / 40) * 100));
        marker.style.left = `${pct}%`;
        marker.hidden = false;
        marker.classList.toggle("dimmed", d.lightning_last_age_min === null || d.lightning_last_age_min > 60);
      } else {
        marker.hidden = true;
      }
    }

    // Ferny Grove Sunrise, Sunset, Countdown & Moon Phase pill
    setText("sunrise-time", fmt(d.sunrise));
    setText("sunset-time", fmt(d.sunset));

    sunTargetEpoch = d.sun_target_epoch || null;
    sunCountdownLabel = d.sun_countdown_label || "Daylight left";
    const countdownWrap = document.getElementById("sun-countdown-wrap");
    if (countdownWrap) {
      countdownWrap.classList.toggle("is-night", d.sun_is_daylight === false);
    }
    if (sunTargetEpoch) {
      updateSunCountdown();
    } else {
      setText("sun-countdown-label", sunCountdownLabel);
      setText("sun-countdown-value", fmt(d.sun_countdown));
    }

    const moonIcon = document.getElementById("moon-icon");
    if (moonIcon && d.moon_phase !== null && d.moon_phase !== undefined) {
      moonIcon.innerHTML = renderMoonSvg(d.moon_phase, d.moon_phase_name);
    }
    setText("moon-label", d.moon_phase_name || "--");

    const moonItem = document.getElementById("moon-item");
    if (moonItem && d.moon_phase_name) {
      const illumTxt = d.moon_illumination !== undefined ? ` · ${d.moon_illumination}% lit` : "";
      moonItem.title = `${d.moon_phase_name}${illumTxt} (Southern Hemisphere view)`;
    }

    const sunPill = document.getElementById("sun-pill");
    if (sunPill && d.daylight) {
      sunPill.title = `Ferny Grove daylight: ${d.daylight}`;
    }

    // Current sky condition (live WeeWX override or WeatherAPI)
    const condRow = document.getElementById("current-condition");
    if (condRow) {
      if (d.condition && d.condition.text) {
        setText("condition-emoji", d.condition.emoji || "");
        setText("condition-text", d.condition.text);
        condRow.classList.toggle("is-local", d.condition.source === "station");
        condRow.title = d.condition.detail || d.condition.text;
        condRow.hidden = false;
      } else {
        condRow.hidden = true;
      }
    }

    const nextCamNight = Boolean(d.cam_is_night);
    const camModeChanged = nextCamNight !== camIsNight;
    camIsNight = nextCamNight;
    camResumeText = d.cam_resume || null;
    if (camIsNight) {
      setText(
        "cam-timestamp",
        camResumeText ? `Night mode · Resumes ${camResumeText}` : "Night mode"
      );
    }
    if (camModeChanged) refreshCam();

    checkTimelapseUpdate(d.timelapse_mtime);
    if (d.timelapse_updated) {
      setText("timelapse-updated", d.timelapse_updated);
    }

    setText("last-updated", d.updated_display);

    if (pill && statusText) {
      if (d.age_minutes > 15) {
        pill.classList.add("stale");
        statusText.textContent = `Delayed (${d.age_minutes}m ago)`;
      } else {
        pill.classList.remove("stale");
        statusText.textContent = "Live";
      }
    }
  } catch (err) {
    if (pill) pill.classList.add("stale");
    if (statusText) statusText.textContent = "Offline";
    console.error("Weather fetch failed:", err);
  }
}

function refreshCam() {
  const img = document.getElementById("cam-image");
  if (img) img.src = `/api/cam/latest?t=${Date.now()}`;
  if (camIsNight) {
    setText(
      "cam-timestamp",
      camResumeText ? `Night mode · Resumes ${camResumeText}` : "Night mode"
    );
  } else {
    setText("cam-timestamp", new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
  }
}

function buildWindyUrl(layerKey, forceBust = false) {
  const cfg = WINDY_LAYERS[layerKey] || WINDY_LAYERS.radar;
  const params = new URLSearchParams({
    type: "map",
    location: "coordinates",
    metricRain: "mm",
    metricTemp: "°C",
    metricWind: "km/h",
    zoom: String(cfg.zoom),
    overlay: cfg.overlay,
    product: cfg.product,
    level: "surface",
    lat: String(WINDY_COORDS.lat),
    lon: String(WINDY_COORDS.lon),
    marker: "true",
  });
  if (forceBust) params.set("_t", String(Date.now()));
  return `https://embed.windy.com/embed.html?${params.toString()}`;
}

function loadRadarLayer(layerKey, forceReload = false) {
  const frame = document.getElementById("windy-radar-frame");
  const cfg = WINDY_LAYERS[layerKey];
  if (!frame || !cfg) return;

  activeRadarLayer = layerKey;
  setText("radar-title", cfg.title);
  frame.src = buildWindyUrl(layerKey, forceReload);
}

function getTimelapseBaseUrl(video) {
  const source = video.querySelector("source");
  const raw = (
    source?.getAttribute("src") ||
    video.getAttribute("src") ||
    "/api/timelapse"
  ).split("?")[0];
  return raw || "/api/timelapse";
}

function applyTimelapseVersion(version) {
  const video =
    document.getElementById("timelapse-video") ||
    document.querySelector(".card-timelapse video");
  if (!video || !version) return;

  const versionStr = String(version);

  // Defer reload if someone is actively watching the current timelapse
  const isPlaying = !video.paused && !video.ended && video.readyState > 2;
  if (isPlaying) {
    if (pendingTimelapseVersion !== versionStr) {
      pendingTimelapseVersion = versionStr;
      video.addEventListener(
        "ended",
        () => {
          if (pendingTimelapseVersion) {
            const next = pendingTimelapseVersion;
            pendingTimelapseVersion = null;
            applyTimelapseVersion(next);
          }
        },
        { once: true }
      );
    }
    return;
  }

  const baseUrl = getTimelapseBaseUrl(video);
  const nextUrl = `${baseUrl}?v=${encodeURIComponent(versionStr)}`;
  const source = video.querySelector("source");

  if (source) {
    source.setAttribute("src", nextUrl);
    video.removeAttribute("src");
  } else {
    video.setAttribute("src", nextUrl);
  }

  loadedTimelapseVersion = versionStr;
  pendingTimelapseVersion = null;
  video.load();
}

function checkTimelapseUpdate(timelapseMtime) {
  // Primary path: reload automatically whenever latest_tl.mp4 gets a new mtime
  if (timelapseMtime !== null && timelapseMtime !== undefined) {
    const version = String(timelapseMtime);
    if (loadedTimelapseVersion !== version) {
      applyTimelapseVersion(version);
    }
    return;
  }

  // Fallback path (if app.py omits timelapse_mtime): reload once after 8:10 PM Brisbane time
  const parts = new Intl.DateTimeFormat("en-AU", {
    timeZone: "Australia/Brisbane",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date());

  const getPart = (type) => parts.find((p) => p.type === type)?.value || "00";
  const todayKey = `${getPart("year")}-${getPart("month")}-${getPart("day")}`;
  const minutesNow = Number(getPart("hour")) * 60 + Number(getPart("minute"));

  if (minutesNow >= 20 * 60 + 10 && lastFallbackReloadDate !== todayKey) {
    lastFallbackReloadDate = todayKey;
    applyTimelapseVersion(Date.now());
  }
}

function windSpeedBandColor(avgKmh, pctVal) {
  if (!pctVal || pctVal <= 0) {
    return { bg: "rgba(56, 189, 248, 0.08)", border: "rgba(148, 163, 184, 0.15)" };
  }
  if (avgKmh < 10) {
    return { bg: "rgba(56, 189, 248, 0.58)", border: "#38bdf8" };
  }
  if (avgKmh < 20) {
    return { bg: "rgba(52, 211, 153, 0.64)", border: "#34d399" };
  }
  if (avgKmh < 30) {
    return { bg: "rgba(251, 191, 36, 0.70)", border: "#fbbf24" };
  }
  return { bg: "rgba(251, 146, 60, 0.78)", border: "#fb923c" };
}

function renderWindRoseMeta(wr) {
  const meta = document.getElementById("windrose-meta");
  if (!meta) return;

  if (!wr) {
    meta.hidden = true;
    meta.innerHTML = "";
    return;
  }

  const prevailingText =
    wr.prevailing_dir === "Calm"
      ? "Calm"
      : `${wr.prevailing_dir} (${wr.prevailing_pct}%)`;

  meta.innerHTML = `
    <div class="windrose-stats">
      <span>Prevailing: <strong>${prevailingText}</strong></span>
      <span>Calm: <strong>${wr.calm_pct}%</strong></span>
      <span>Samples: <strong>${Number(wr.total_samples || 0).toLocaleString()}</strong></span>
    </div>
    <div class="windrose-legend" aria-label="Average wind speed color scale">
      <span>Avg Speed:</span>
      <span class="wr-legend-item"><span class="wr-swatch" style="background:#38bdf8"></span>&lt;10 km/h</span>
      <span class="wr-legend-item"><span class="wr-swatch" style="background:#34d399"></span>10–20</span>
      <span class="wr-legend-item"><span class="wr-swatch" style="background:#fbbf24"></span>20–30</span>
      <span class="wr-legend-item"><span class="wr-swatch" style="background:#fb923c"></span>30+ km/h</span>
    </div>
  `;
  meta.hidden = false;
}

function renderChart(metricKey) {
  const entry = historyCache[activeRange];
  const cfg = METRIC_CONFIG[metricKey];
  const canvas = document.getElementById("trend-chart");
  if (!entry || !cfg || !canvas) return;

  activeMetric = metricKey;
  const ctx = canvas.getContext("2d");
  const chartWrap = canvas.closest(".chart-wrap");
  const wrMeta = document.getElementById("windrose-meta");

  if (trendChart) trendChart.destroy();

  if (metricKey === "windrose") {
    const wr = entry.data.windrose;
    if (chartWrap) chartWrap.classList.add("is-polar");
    renderWindRoseMeta(wr);
    if (!wr) return;

    const bgColors = wr.labels.map((_, i) =>
      windSpeedBandColor(wr.avg_speed[i], wr.pct[i]).bg
    );
    const borderColors = wr.labels.map((_, i) =>
      windSpeedBandColor(wr.avg_speed[i], wr.pct[i]).border
    );

    const cardinals = new Set(["N", "E", "S", "W"]);

    trendChart = new Chart(ctx, {
      type: "polarArea",
      data: {
        labels: wr.labels,
        datasets: [{
          label: "Frequency (%)",
          data: wr.pct,
          backgroundColor: bgColors,
          borderColor: borderColors,
          borderWidth: 1.5,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              title: (items) => {
                const dir = items[0]?.label || "";
                return `Direction: ${dir}`;
              },
              label: (context) => {
                const i = context.dataIndex;
                return [
                  `Frequency: ${wr.pct[i]}% (${wr.counts[i]} readings)`,
                  `Avg Speed: ${wr.avg_speed[i]} km/h`,
                  `Peak Gust: ${wr.max_gust[i]} km/h`,
                ];
              },
            },
          },
        },
        scales: {
          r: {
            startAngle: -11.25,
            beginAtZero: true,
            suggestedMax: 20,
            grid: {
              circular: true,
              color: "rgba(148, 163, 184, 0.16)",
            },
            angleLines: {
              display: true,
              color: "rgba(148, 163, 184, 0.14)",
            },
            pointLabels: {
              display: true,
              centerPointLabels: true,
              padding: 8,
              color: (c) => (cardinals.has(c.label) ? "#f8fafc" : "#94a3b8"),
              font: (c) => ({
                size: cardinals.has(c.label) ? 13 : 11,
                weight: cardinals.has(c.label) ? "700" : "500",
              }),
            },
            ticks: {
              color: "#94a3b8",
              backdropColor: "rgba(15, 23, 42, 0.78)",
              backdropPadding: 3,
              callback: (val) => `${val}%`,
            },
          },
        },
      },
    });
    return;
  }

  // Standard Cartesian charts (Temp, Pressure, Rain, CO2, PM10, Lightning)
  if (chartWrap) chartWrap.classList.remove("is-polar");
  if (wrMeta) wrMeta.hidden = true;

  trendChart = new Chart(ctx, {
    type: cfg.type,
    plugins: [thresholdLinesPlugin],
    data: {
      labels: entry.data.labels,
      datasets: [{
        label: cfg.label,
        data: entry.data[metricKey],
        borderColor: cfg.color,
        backgroundColor: cfg.bg,
        fill: cfg.type === "line",
        spanGaps: true,
        tension: 0.35,
        pointRadius: 0,
        pointHoverRadius: 4,
        borderWidth: 2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        thresholdLines: { lines: cfg.thresholds || [] },
      },
      scales: {
        x: {
          ticks: {
            color: "#94a3b8",
            autoSkip: true,
            maxTicksLimit: activeRange === "7d" ? 7 : 8,
            maxRotation: 0,
          },
          grid: { color: "rgba(148,163,184,0.08)" },
        },
        y: {
          beginAtZero: cfg.beginAtZero,
          suggestedMax: cfg.suggestedMax,
          ticks: {
            color: "#94a3b8",
            ...(cfg.integerTicks ? { precision: 0 } : {}),
          },
          grid: { color: "rgba(148,163,184,0.08)" },
        },
      },
    },
  });
}

async function fetchHistory(range = activeRange, force = false) {
  const cached = historyCache[range];
  const isFresh = cached && (Date.now() - cached.fetchedAt) < HISTORY_TTL_MS;

  if (!force && isFresh) {
    if (range === activeRange) renderChart(activeMetric);
    return;
  }

  try {
    const res = await fetch(`/api/history?range=${encodeURIComponent(range)}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    historyCache[range] = { data, fetchedAt: Date.now() };
    if (range === activeRange) renderChart(activeMetric);
  } catch (err) {
    console.error(`History (${range}) fetch failed:`, err);
  }
}

function renderRecords(data) {
  const grid = document.getElementById("records-grid");
  const summary = document.getElementById("records-summary");
  if (!grid || !summary) return;

  const parts = [];
  if (data.period_label) parts.push(data.period_label);
  if (data.period_rain_mm !== null && data.period_rain_mm !== undefined) {
    const label = data.rain_label || "Rain";
    parts.push(`${label}: ${Number(data.period_rain_mm).toLocaleString()} mm`);
  }
  summary.textContent = parts.join(" · ") || "WeeWX summary";

  grid.innerHTML = "";
  data.items.forEach((item) => {
    const tile = document.createElement("div");
    tile.className = "record-tile";

    const label = document.createElement("div");
    label.className = "record-label";
    label.textContent = item.label;

    const value = document.createElement("div");
    value.className = `record-value tone-${item.tone || "accent"}`;
    value.textContent = item.value;

    tile.append(label, value);

    if (item.sub) {
      const sub = document.createElement("div");
      sub.className = "record-sub";
      sub.textContent = item.sub;
      tile.appendChild(sub);
    }

    const meta = document.createElement("div");
    meta.className = "record-meta";
    meta.textContent = item.meta;
    tile.appendChild(meta);

    grid.appendChild(tile);
  });
}

function pluralDay(n) {
  return n === 1 ? "1 day" : `${n} days`;
}

function renderRainfall(data) {
  const t = data?.totals;
  if (!t) return;

  const threshold = data.threshold_mm ?? 0.2;
  setText("rain-summary-meta", `Rain day threshold: ≥ ${threshold} mm`);

  setText("rain-sum-today", `${Number(t.today_mm).toFixed(1)} mm`);
  setText(
    "rain-sum-today-sub",
    t.today_mm >= threshold ? "Wet day recorded" : "Dry so far today"
  );

  setText("rain-sum-7d", `${Number(t.last_7d_mm).toFixed(1)} mm`);
  setText(
    "rain-sum-7d-sub",
    `${t.last_7d_wet_days} wet ${t.last_7d_wet_days === 1 ? "day" : "days"} in past 7`
  );

  setText("rain-sum-mtd-label", t.mtd_label ? `${t.mtd_label} (MTD)` : "This Month");
  setText("rain-sum-mtd", `${Number(t.mtd_mm).toFixed(1)} mm`);
  setText(
    "rain-sum-mtd-sub",
    `${t.mtd_wet_days} wet ${t.mtd_wet_days === 1 ? "day" : "days"} this month`
  );

  setText("rain-sum-ytd-label", t.ytd_label ? `${t.ytd_label} (YTD)` : "Year to Date");
  setText("rain-sum-ytd", `${Number(t.ytd_mm).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} mm`);
  setText(
    "rain-sum-ytd-sub",
    `${t.ytd_wet_days} wet ${t.ytd_wet_days === 1 ? "day" : "days"} this year`
  );

  // Current streak tile
  const streak = data.current_streak;
  const streakTile = document.getElementById("rain-current-streak-tile");
  if (streak && streakTile) {
    const isDry = streak.type === "dry";
    streakTile.classList.toggle("is-dry", isDry);
    streakTile.classList.toggle("is-wet", !isDry);

    const dayLabel = streak.days === 1 ? "Day" : "Days";
    setText(
      "rain-current-streak",
      `${streak.days} ${isDry ? "Dry" : "Wet"} ${dayLabel}`
    );

    if (isDry && streak.days === 1 && data.last_rain?.days_ago === 1) {
      setText("rain-current-streak-sub", "Dry today · Last rain yesterday");
    } else {
      setText("rain-current-streak-sub", `Consecutive since ${streak.since}`);
    }
  }

  // Last measurable rain tile
  const last = data.last_rain;
  if (last) {
    setText("rain-last-val", `${Number(last.mm).toFixed(1)} mm`);
    let agoText = `${last.days_ago} days ago`;
    if (last.days_ago === 0) agoText = "Today";
    else if (last.days_ago === 1) agoText = "Yesterday";
    setText("rain-last-sub", `${last.date} (${agoText})`);
  } else {
    setText("rain-last-val", "--");
    setText("rain-last-sub", "No measurable rain recorded");
  }

  // All-time longest streaks
  const dryRec = data.records?.longest_dry;
  if (dryRec && dryRec.days > 0) {
    setText("rain-longest-dry", pluralDay(dryRec.days));
    setText("rain-longest-dry-dates", `(${dryRec.start} – ${dryRec.end})`);
  } else {
    setText("rain-longest-dry", "--");
    setText("rain-longest-dry-dates", "");
  }

  const wetRec = data.records?.longest_wet;
  if (wetRec && wetRec.days > 0) {
    setText("rain-longest-wet", pluralDay(wetRec.days));
    setText("rain-longest-wet-dates", `(${wetRec.start} – ${wetRec.end})`);
  } else {
    setText("rain-longest-wet", "--");
    setText("rain-longest-wet-dates", "");
  }
}

async function fetchRainfall() {
  try {
    const res = await fetch("/api/rainfall", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderRainfall(data);
  } catch (err) {
    console.error("Rainfall summary fetch failed:", err);
    setText("rain-summary-meta", "Unavailable");
  }
}

function formatMinutesShort(totalMins) {
  const mins = Math.max(0, Math.round(Number(totalMins) || 0));
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const rem = mins % 60;
  return rem === 0 ? `${hrs}h` : `${hrs}h ${rem}m`;
}

function renderStormEvent(data) {
  const box = document.getElementById("storm-event-box");
  if (!box) return;

  latestStormEventData = data || null;
  renderUnifiedWarnings();

  const emptyEl = document.getElementById("storm-event-empty");
  if (!data || !data.has_event) {
    box.hidden = true;
    if (emptyEl) emptyEl.hidden = false;
    return;
  }
  if (emptyEl) emptyEl.hidden = true;

  const status = data.status || "recent";
  const gapHrs = Number(data.gap_hours || 3);
  const sinceMin = Number(data.since_last_rain_min || 0);

  box.className = `storm-event-box status-${status}`;

  setText("storm-event-pill", data.status_label || "Last Storm Event");

  const midnightPill = document.getElementById("storm-midnight-pill");
  if (midnightPill) {
    midnightPill.hidden = !data.spans_midnight;
  }

  setText(
    "storm-event-window",
    data.start_display && data.end_display
      ? `${data.start_display} – ${data.end_display}`
      : "--"
  );

  // 1. Event Total
  setText("storm-ev-total", `${Number(data.total_mm || 0).toFixed(1)} mm`);
  if (status === "active") {
    setText(
      "storm-ev-total-sub",
      sinceMin <= 5 ? "Rain falling now" : `Last rain ${formatMinutesShort(sinceMin)} ago`
    );
  } else if (status === "paused") {
    setText(
      "storm-ev-total-sub",
      `Dry ${formatMinutesShort(sinceMin)} · resets at ${gapHrs}h`
    );
  } else {
    setText("storm-ev-total-sub", `Single event (${gapHrs}h dry-gap split)`);
  }

  // 2. Peak Rain Rate (amber >= 30 mm/hr, red >= 50 mm/hr)
  const peakRate = Number(data.peak_rate_mm_hr || 0);
  const rateEl = document.getElementById("storm-ev-rate");
  const rateTile = rateEl?.closest(".storm-metric");
  const severityCls =
    peakRate >= 50.0 ? "rate-intense" : peakRate >= 30.0 ? "rate-heavy" : "";

  [rateEl, rateTile].forEach((el) => {
    if (!el) return;
    el.classList.remove("rate-heavy", "rate-intense");
    if (severityCls) el.classList.add(severityCls);
  });

  if (peakRate > 0) {
    const rateTag =
      peakRate >= 50.0 ? " · Torrential" : peakRate >= 30.0 ? " · Heavy" : "";
    setText("storm-ev-rate", `${peakRate.toFixed(1)} mm/hr`);
    setText(
      "storm-ev-rate-sub",
      data.peak_rate_time
        ? `Peak at ${data.peak_rate_time}${rateTag}`
        : `Peak archive rate${rateTag}`
    );
  } else {
    setText("storm-ev-rate", "--");
    setText("storm-ev-rate-sub", "Light / steady shower");
  }

  // 3. Max Storm Gust
  if (data.max_gust_kmh !== null && data.max_gust_kmh !== undefined) {
    setText("storm-ev-gust", `${Number(data.max_gust_kmh).toFixed(1)} km/h`);
    setText(
      "storm-ev-gust-sub",
      data.max_gust_time ? `Peak at ${data.max_gust_time}` : "During storm window"
    );
  } else {
    setText("storm-ev-gust", "--");
    setText("storm-ev-gust-sub", "No gust recorded");
  }

  // 4. Event Duration
  setText("storm-ev-dur", data.duration_display || "--");
  if (status === "active") {
    setText("storm-ev-dur-sub", `Ongoing since ${data.start_display}`);
  } else if (status === "paused") {
    setText("storm-ev-dur-sub", `Started ${data.start_display} · window open`);
  } else {
    setText("storm-ev-dur-sub", `Started ${data.start_display}`);
  }

  box.hidden = false;
}

async function fetchStormEvent() {
  try {
    const pageParams = new URLSearchParams(window.location.search);
    const preview = pageParams.get("preview");
    const url =
      preview === "rain" || preview === "all"
        ? `/api/rainfall/storm?preview=${encodeURIComponent(preview)}`
        : "/api/rainfall/storm";

    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderStormEvent(data);
  } catch (err) {
    console.error("Storm event fetch failed:", err);
  }
}

function setHistoryDelta(id, text, cls) {
  const el = document.getElementById(id);
  if (!el) return;
  if (!text) {
    el.hidden = true;
    el.textContent = "";
    el.className = "history-delta";
    return;
  }
  el.textContent = text;
  el.className = `history-delta ${cls || "delta-flat"}`.trim();
  el.hidden = false;
}

function formatTempDelta(delta, yearsCount, refYear) {
  if (delta === null || delta === undefined) return null;
  const suffix = yearsCount === 1 && refYear ? ` vs ${refYear}` : " vs avg";
  if (Math.abs(delta) < 0.2) {
    return { text: `On par${suffix}`, cls: "delta-flat" };
  }
  const sign = delta > 0 ? "+" : "";
  return {
    text: `${sign}${Number(delta).toFixed(1)}°C${suffix}`,
    cls: delta > 0 ? "delta-warm" : "delta-cool",
  };
}

function formatRainDelta(delta, todayVal, avgVal, yearsCount, refYear, tolerance = 0.2) {
  if (delta === null || delta === undefined || avgVal === null || avgVal === undefined) return null;
  const suffix = yearsCount === 1 && refYear ? ` vs ${refYear}` : " vs avg";
  if (todayVal === 0 && avgVal === 0) {
    return { text: `Dry${suffix}`, cls: "delta-flat" };
  }
  if (Math.abs(delta) < tolerance) {
    return { text: `On par${suffix}`, cls: "delta-flat" };
  }
  const sign = delta > 0 ? "+" : "";
  return {
    text: `${sign}${Number(delta).toFixed(1)} mm${suffix}`,
    cls: delta > 0 ? "delta-wet" : "delta-dry",
  };
}

function renderOnThisDay(data) {
  if (!data) return;

  setText(
    "history-title",
    data.date_label ? `This Day in History — ${data.date_label}` : "This Day in History"
  );

  const priorCount = data.prior_years_count || 0;
  const singleYear = priorCount === 1 ? data.years?.[0]?.year : null;
  const sinceNote = data.first_record_label ? `Records since ${data.first_record_label}` : "";

  if (priorCount === 0) {
    setText(
      "history-meta",
      `No prior year recorded for this date yet${sinceNote ? ` · ${sinceNote}` : ""}`
    );
  } else if (priorCount === 1 && singleYear) {
    setText(
      "history-meta",
      `Comparing against ${singleYear}${sinceNote ? ` · ${sinceNote}` : ""}`
    );
  } else {
    setText(
      "history-meta",
      `Comparing against ${priorCount} prior years${sinceNote ? ` · ${sinceNote}` : ""}`
    );
  }

  // 1. Today's High
  const hi = data.high || {};
  setText("hist-high-val", hi.today !== null && hi.today !== undefined ? `${Number(hi.today).toFixed(1)}°C` : "--");
  const hiRefYear = hi.years_count === 1 ? hi.record_high?.year : null;
  const hiBadge = formatTempDelta(hi.delta, hi.years_count, hiRefYear);
  setHistoryDelta("hist-high-delta", hiBadge?.text, hiBadge?.cls);

  if (!hi.years_count) {
    setText("hist-high-sub", "No prior high recorded for this date");
  } else if (hi.years_count === 1 && hi.record_high) {
    setText("hist-high-sub", `${hi.record_high.year} high: ${Number(hi.record_high.val).toFixed(1)}°C`);
  } else {
    const rec = hi.record_high ? ` · Warmest: ${Number(hi.record_high.val).toFixed(1)}°C (${hi.record_high.year})` : "";
    setText("hist-high-sub", `Avg: ${Number(hi.avg).toFixed(1)}°C${rec}`);
  }

  // 2. Today's Low
  const lo = data.low || {};
  setText("hist-low-val", lo.today !== null && lo.today !== undefined ? `${Number(lo.today).toFixed(1)}°C` : "--");
  const loRefYear = lo.years_count === 1 ? lo.record_low?.year : null;
  const loBadge = formatTempDelta(lo.delta, lo.years_count, loRefYear);
  setHistoryDelta("hist-low-delta", loBadge?.text, loBadge?.cls);

  if (!lo.years_count) {
    setText("hist-low-sub", "No prior low recorded for this date");
  } else if (lo.years_count === 1 && lo.record_low) {
    setText("hist-low-sub", `${lo.record_low.year} low: ${Number(lo.record_low.val).toFixed(1)}°C`);
  } else {
    const rec = lo.record_low ? ` · Coldest: ${Number(lo.record_low.val).toFixed(1)}°C (${lo.record_low.year})` : "";
    setText("hist-low-sub", `Avg: ${Number(lo.avg).toFixed(1)}°C${rec}`);
  }

  // 3. Rain on This Date
  const rd = data.rain_day || {};
  setText("hist-rain-val", rd.today !== null && rd.today !== undefined ? `${Number(rd.today).toFixed(1)} mm` : "--");
  const rdRefYear = rd.years_count === 1 ? rd.wettest?.year : null;
  const rdBadge = formatRainDelta(rd.delta, rd.today, rd.avg, rd.years_count, rdRefYear, 0.2);
  setHistoryDelta("hist-rain-delta", rdBadge?.text, rdBadge?.cls);

  if (!rd.years_count) {
    setText("hist-rain-sub", "No prior rainfall recorded for this date");
  } else if (rd.years_count === 1 && rd.wettest) {
    const dryNote = rd.wettest.val === 0 ? " (Dry)" : "";
    setText("hist-rain-sub", `${rd.wettest.year}: ${Number(rd.wettest.val).toFixed(1)} mm${dryNote}`);
  } else {
    const wettestTxt = rd.wettest && rd.wettest.val > 0
      ? ` · Wettest: ${Number(rd.wettest.val).toFixed(1)} mm (${rd.wettest.year})`
      : " · All prior years dry";
    setText("hist-rain-sub", `Avg: ${Number(rd.avg).toFixed(1)} mm${wettestTxt}`);
  }

  // 4. Month-to-Date Rain
  const mtd = data.rain_mtd || {};
  const winLabel = data.mtd_window_label || "MTD";
  setText("hist-mtd-label", `Month-to-Date Rain (${winLabel})`);
  setText("hist-mtd-val", mtd.today !== null && mtd.today !== undefined ? `${Number(mtd.today).toFixed(1)} mm` : "--");
  const mtdRefYear = mtd.years_count === 1 ? mtd.wettest?.year : null;
  const mtdBadge = formatRainDelta(mtd.delta, mtd.today, mtd.avg, mtd.years_count, mtdRefYear, 1.0);
  setHistoryDelta("hist-mtd-delta", mtdBadge?.text, mtdBadge?.cls);

  if (!mtd.years_count) {
    setText("hist-mtd-sub", "No prior month-to-date data yet");
  } else if (mtd.years_count === 1 && mtd.wettest) {
    const pctTxt = mtd.pct_of_avg !== null && mtd.pct_of_avg !== undefined ? ` (${mtd.pct_of_avg}%)` : "";
    const partialTxt = mtd.uses_partial ? " · partial month" : "";
    setText("hist-mtd-sub", `${mtd.wettest.year}: ${Number(mtd.wettest.val).toFixed(1)} mm${pctTxt}${partialTxt}`);
  } else {
    const wettestTxt = mtd.wettest ? ` · Wettest: ${Number(mtd.wettest.val).toFixed(1)} mm (${mtd.wettest.year})` : "";
    setText("hist-mtd-sub", `Avg: ${Number(mtd.avg).toFixed(1)} mm${wettestTxt}`);
  }

  // Compact Year-by-Year Breakdown
  const wrap = document.getElementById("history-years-wrap");
  const list = document.getElementById("history-years-list");
  if (!wrap || !list) return;

  const years = Array.isArray(data.years) ? data.years : [];
  if (years.length === 0) {
    wrap.hidden = true;
    list.innerHTML = "";
    return;
  }

  setText(
    "history-years-label",
    years.length === 1
      ? `Previous Year Snapshot (${data.date_label})`
      : `Previous Years on ${data.date_label}`
  );

  list.innerHTML = "";
  years.forEach((yr) => {
    const row = document.createElement("div");
    row.className = "history-year-row";

    const badge = document.createElement("span");
    badge.className = "history-year-badge";
    badge.textContent = String(yr.year);

    const metrics = document.createElement("div");
    metrics.className = "history-year-metrics";

    const tempSpan = document.createElement("span");
    const hiTxt = yr.high_c !== null && yr.high_c !== undefined ? `${Number(yr.high_c).toFixed(1)}°` : "--";
    const loTxt = yr.low_c !== null && yr.low_c !== undefined ? `${Number(yr.low_c).toFixed(1)}°` : "--";
    tempSpan.append("High / Low: ");
    const tempStrong = document.createElement("strong");
    tempStrong.textContent = `${hiTxt} / ${loTxt}C`;
    tempSpan.appendChild(tempStrong);

    const dayRainSpan = document.createElement("span");
    dayRainSpan.append("Day Rain: ");
    const dayRainStrong = document.createElement("strong");
    dayRainStrong.textContent =
      yr.rain_mm !== null && yr.rain_mm !== undefined ? `${Number(yr.rain_mm).toFixed(1)} mm` : "--";
    dayRainSpan.appendChild(dayRainStrong);

    const mtdSpan = document.createElement("span");
    mtdSpan.append(`${winLabel} Rain: `);
    const mtdStrong = document.createElement("strong");
    mtdStrong.textContent =
      yr.mtd_rain_mm !== null && yr.mtd_rain_mm !== undefined
        ? `${Number(yr.mtd_rain_mm).toFixed(1)} mm (${yr.mtd_wet_days} wet)`
        : "--";
    mtdSpan.appendChild(mtdStrong);

    if (yr.mtd_partial) {
      const partial = document.createElement("span");
      partial.className = "history-partial-tag";
      partial.textContent = `(${yr.mtd_days_recorded}d recorded)`;
      mtdSpan.appendChild(partial);
    }

    metrics.append(tempSpan, dayRainSpan, mtdSpan);
    row.append(badge, metrics);
    list.appendChild(row);
  });

  wrap.hidden = false;
}

async function fetchOnThisDay() {
  try {
    const res = await fetch("/api/on-this-day", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderOnThisDay(data);
  } catch (err) {
    console.error("On-this-day fetch failed:", err);
    setText("history-meta", "Unavailable");
  }
}

let climateMatrixData = null;
let activeMatrixMetric = "rain";

function getMatrixHeatStyle(metric, val, scale) {
  if (val === null || val === undefined || !scale) return "";
  const minV = Number(scale.min ?? 0);
  const maxV = Number(scale.max ?? 1);
  const span = Math.max(0.1, maxV - minV);
  const norm = Math.max(0, Math.min(1, (Number(val) - minV) / span));

  if (metric === "rain") {
    if (Number(val) <= 0.1) return "rgba(148, 163, 184, 0.05)";
    const alpha = 0.09 + norm * 0.34;
    return `rgba(56, 189, 248, ${alpha.toFixed(3)})`;
  }
  if (metric === "mean_high") {
    const alpha = 0.08 + norm * 0.30;
    return norm >= 0.5
      ? `rgba(251, 146, 60, ${alpha.toFixed(3)})`
      : `rgba(56, 189, 248, ${(0.06 + (1 - norm) * 0.20).toFixed(3)})`;
  }
  return norm <= 0.5
    ? `rgba(96, 165, 250, ${(0.08 + (1 - norm) * 0.28).toFixed(3)})`
    : `rgba(251, 191, 36, ${(0.06 + (norm - 0.5) * 0.34).toFixed(3)})`;
}

function renderMatrixHighlights(data, metric) {
  const wrap = document.getElementById("matrix-highlights");
  if (!wrap) return;

  const ex = data.extremes || {};
  const annAvg = data.averages?.annual || {};
  const pills = [];

  if (metric === "rain") {
    if (ex.wettest_month) {
      pills.push({
        cls: "tone-max",
        label: "Wettest Month",
        val: `${Number(ex.wettest_month.val).toFixed(1)} mm (${ex.wettest_month.label})`,
      });
    }
    if (ex.driest_month) {
      pills.push({
        cls: "tone-min",
        label: "Driest Complete Month",
        val: `${Number(ex.driest_month.val).toFixed(1)} mm (${ex.driest_month.label})`,
      });
    }
    if (annAvg.rain_mm !== null && annAvg.rain_mm !== undefined) {
      const modeTxt = annAvg.rain_mode ? ` · ${annAvg.rain_mode}` : "";
      pills.push({
        cls: "tone-avg",
        label: "Annual Norm",
        val: `${Number(annAvg.rain_mm).toFixed(1)} mm${modeTxt}`,
      });
    }
  } else if (metric === "mean_high") {
    if (ex.hottest_high) {
      pills.push({
        cls: "tone-max",
        label: "Warmest Mean High",
        val: `${Number(ex.hottest_high.val).toFixed(1)}°C (${ex.hottest_high.label})`,
      });
    }
    if (ex.coolest_high) {
      pills.push({
        cls: "tone-min",
        label: "Coolest Mean High",
        val: `${Number(ex.coolest_high.val).toFixed(1)}°C (${ex.coolest_high.label})`,
      });
    }
    if (annAvg.mean_high_c !== null && annAvg.mean_high_c !== undefined) {
      pills.push({
        cls: "tone-avg",
        label: "Station Mean High",
        val: `${Number(annAvg.mean_high_c).toFixed(1)}°C`,
      });
    }
  } else {
    if (ex.warmest_low) {
      pills.push({
        cls: "tone-max",
        label: "Mildest Nights",
        val: `${Number(ex.warmest_low.val).toFixed(1)}°C (${ex.warmest_low.label})`,
      });
    }
    if (ex.coolest_low) {
      pills.push({
        cls: "tone-min",
        label: "Coldest Nights",
        val: `${Number(ex.coolest_low.val).toFixed(1)}°C (${ex.coolest_low.label})`,
      });
    }
    if (annAvg.mean_low_c !== null && annAvg.mean_low_c !== undefined) {
      pills.push({
        cls: "tone-avg",
        label: "Station Mean Low",
        val: `${Number(annAvg.mean_low_c).toFixed(1)}°C`,
      });
    }
  }

  wrap.innerHTML = "";
  if (!pills.length) {
    wrap.hidden = true;
    return;
  }

  pills.forEach((p) => {
    const el = document.createElement("div");
    el.className = `matrix-hl-pill ${p.cls}`;
    const lbl = document.createElement("span");
    lbl.className = "matrix-hl-label";
    lbl.textContent = p.label;
    const val = document.createElement("strong");
    val.textContent = p.val;
    el.append(lbl, val);
    wrap.appendChild(el);
  });
  wrap.hidden = false;
}

function renderClimateMatrix() {
  const tbody = document.getElementById("climate-matrix-body");
  if (!tbody || !climateMatrixData) return;

  const data = climateMatrixData;
  const metric = activeMatrixMetric;
  const years = Array.isArray(data.years) ? data.years : [];
  const avgMonths = data.averages?.months || [];
  const annAvg = data.averages?.annual || {};
  const scale = data.scales?.[metric];
  const ex = data.extremes || {};

  const metricMeta = {
    rain: {
      field: "rain_mm",
      avgYearsField: "rain_years",
      annualHead: "Total",
      maxKey: "wettest_month",
      minKey: "driest_month",
      maxLegend: "Wettest month",
      minLegend: "Driest complete month",
      fmt: (v) => `${Number(v).toFixed(1)}`,
      unit: "mm",
    },
    mean_high: {
      field: "mean_high_c",
      avgYearsField: "high_years",
      annualHead: "Mean",
      maxKey: "hottest_high",
      minKey: "coolest_high",
      maxLegend: "Warmest mean high",
      minLegend: "Coolest mean high",
      fmt: (v) => `${Number(v).toFixed(1)}°`,
      unit: "°C",
    },
    mean_low: {
      field: "mean_low_c",
      avgYearsField: "low_years",
      annualHead: "Mean",
      maxKey: "warmest_low",
      minKey: "coolest_low",
      maxLegend: "Mildest mean low",
      minLegend: "Coolest mean low",
      fmt: (v) => `${Number(v).toFixed(1)}°`,
      unit: "°C",
    },
  }[metric];

  setText(
    "matrix-meta",
    data.first_record_label && data.first_record_label !== "--"
      ? `Archive since ${data.first_record_label} · ${years.length} ${years.length === 1 ? "year" : "years"}`
      : "WeeWX monthly archive"
  );
  setText("matrix-annual-head", metricMeta.annualHead);
  setText("matrix-key-max", metricMeta.maxLegend);
  setText("matrix-key-min", metricMeta.minLegend);

  renderMatrixHighlights(data, metric);

  tbody.innerHTML = "";
  if (!years.length) {
    tbody.innerHTML = `<tr><td colspan="14" class="muted small matrix-loading-cell">No monthly archive records available yet.</td></tr>`;
    return;
  }

  const maxEx = ex[metricMeta.maxKey];
  const minEx = ex[metricMeta.minKey];

  years.forEach((yrRow) => {
    const tr = document.createElement("tr");
    if (yrRow.is_current) tr.className = "matrix-row-current";

    const th = document.createElement("th");
    th.scope = "row";
    th.className = "matrix-col-year";
    th.textContent = String(yrRow.year);
    if (yrRow.is_current) {
      const badge = document.createElement("span");
      badge.className = "matrix-ytd-tag";
      badge.textContent = "YTD";
      th.appendChild(badge);
    }
    tr.appendChild(th);

    for (let idx = 0; idx < 12; idx++) {
      const cell = yrRow.months?.[idx];
      const avgCell = avgMonths[idx];
      const td = document.createElement("td");
      td.className = "matrix-cell";

      const rawVal = cell ? cell[metricMeta.field] : null;
      if (!cell || rawVal === null || rawVal === undefined) {
        td.classList.add("is-empty");
        td.textContent = "—";
        tr.appendChild(td);
        continue;
      }

      const bg = getMatrixHeatStyle(metric, rawVal, scale);
      if (bg) td.style.backgroundColor = bg;

      const isMax = maxEx && maxEx.year === cell.year && maxEx.month === cell.month;
      const isMin = minEx && minEx.year === cell.year && minEx.month === cell.month && !isMax;
      if (isMax) td.classList.add("is-max-extreme");
      if (isMin) td.classList.add("is-min-extreme");
      if (cell.is_partial) td.classList.add("is-partial");

      const valDiv = document.createElement("div");
      valDiv.className = "matrix-cell-val";
      valDiv.textContent = `${metricMeta.fmt(rawVal)}${cell.is_partial ? "*" : ""}`;
      td.appendChild(valDiv);

      const avgVal = avgCell ? avgCell[metricMeta.field] : null;
      const avgYears = avgCell ? Number(avgCell[metricMeta.avgYearsField] || 0) : 0;
      const avgComparable =
        avgVal !== null &&
        avgVal !== undefined &&
        (avgYears >= 2 || (cell.is_partial && !avgCell?.rain_partial && avgYears >= 1));

      if (avgComparable) {
        const diff = Number(rawVal) - Number(avgVal);
        const subDiv = document.createElement("div");
        subDiv.className = "matrix-cell-delta";

        if (metric === "rain") {
          if (Number(avgVal) >= 1.0) {
            const pct = Math.round((diff / Number(avgVal)) * 100);
            subDiv.textContent = `${pct >= 0 ? "+" : ""}${pct}%`;
            subDiv.classList.add(pct >= 15 ? "delta-pos" : pct <= -15 ? "delta-neg" : "delta-neu");
          } else {
            subDiv.textContent = `${diff >= 0 ? "+" : ""}${diff.toFixed(0)}`;
            subDiv.classList.add("delta-neu");
          }
        } else {
          subDiv.textContent = `${diff >= 0 ? "+" : ""}${diff.toFixed(1)}°`;
          subDiv.classList.add(diff >= 0.5 ? "delta-warm" : diff <= -0.5 ? "delta-cool" : "delta-neu");
        }
        td.appendChild(subDiv);
      }

      const monthName = data.months?.[idx] || "";
      const tipParts = [`${monthName} ${cell.year}`];
      if (cell.rain_mm !== null && cell.rain_mm !== undefined) {
        tipParts.push(`Rain: ${Number(cell.rain_mm).toFixed(1)} mm (${cell.wet_days} wet ${cell.wet_days === 1 ? "day" : "days"})`);
      }
      if (cell.mean_high_c !== null && cell.mean_low_c !== null) {
        tipParts.push(`Mean High / Low: ${Number(cell.mean_high_c).toFixed(1)}°C / ${Number(cell.mean_low_c).toFixed(1)}°C`);
      }
      if (avgVal !== null && avgVal !== undefined) {
        const diff = Number(rawVal) - Number(avgVal);
        const sign = diff > 0 ? "+" : "";
        tipParts.push(
          `Station Avg: ${Number(avgVal).toFixed(1)} ${metricMeta.unit} (${sign}${diff.toFixed(1)} ${metricMeta.unit})`
        );
      }
      if (cell.is_partial) {
        tipParts.push(
          cell.is_current
            ? `In progress (${cell.days_recorded}/${cell.expected_days} days)`
            : `Partial month (${cell.days_recorded}/${cell.expected_days} days recorded)`
        );
      }
      td.title = tipParts.join("\n");

      tr.appendChild(td);
    }

    const annTd = document.createElement("td");
    annTd.className = "matrix-cell matrix-col-annual";
    const annVal = yrRow.annual?.[metricMeta.field];
    if (annVal === null || annVal === undefined) {
      annTd.classList.add("is-empty");
      annTd.textContent = "—";
    } else {
      if (yrRow.annual.is_partial) annTd.classList.add("is-partial");
      const valDiv = document.createElement("div");
      valDiv.className = "matrix-cell-val";
      valDiv.textContent =
        metric === "rain"
          ? `${Number(annVal).toFixed(0)}${yrRow.annual.is_partial ? "*" : ""}`
          : `${Number(annVal).toFixed(1)}°${yrRow.annual.is_partial ? "*" : ""}`;
      annTd.appendChild(valDiv);

      if (metric === "rain" && yrRow.annual.wet_days > 0) {
        const subDiv = document.createElement("div");
        subDiv.className = "matrix-cell-delta delta-neu";
        subDiv.textContent = `${yrRow.annual.wet_days}d wet`;
        annTd.appendChild(subDiv);
      }

      annTd.title =
        metric === "rain"
          ? `${yrRow.year} Total: ${Number(annVal).toFixed(1)} mm across ${yrRow.annual.wet_days} wet days (${yrRow.annual.days_recorded} days recorded)`
          : `${yrRow.year} Mean: ${Number(annVal).toFixed(1)}°C (${yrRow.annual.days_recorded} days recorded)`;
    }
    tr.appendChild(annTd);

    tbody.appendChild(tr);
  });

  const avgTr = document.createElement("tr");
  avgTr.className = "matrix-row-avg";

  const avgTh = document.createElement("th");
  avgTh.scope = "row";
  avgTh.className = "matrix-col-year";
  avgTh.textContent = "Avg";
  avgTr.appendChild(avgTh);

  for (let idx = 0; idx < 12; idx++) {
    const aCell = avgMonths[idx];
    const td = document.createElement("td");
    td.className = "matrix-cell matrix-avg-cell";
    const val = aCell ? aCell[metricMeta.field] : null;
    if (val === null || val === undefined) {
      td.classList.add("is-empty");
      td.textContent = "—";
    } else {
      td.textContent = metricMeta.fmt(val);
      const yrsCnt = Number(aCell[metricMeta.avgYearsField] || 0);
      td.title = `${data.months?.[idx] || ""} Station Avg: ${Number(val).toFixed(1)} ${metricMeta.unit} (${yrsCnt} ${yrsCnt === 1 ? "year" : "years"})`;
    }
    avgTr.appendChild(td);
  }

  const avgAnnTd = document.createElement("td");
  avgAnnTd.className = "matrix-cell matrix-col-annual matrix-avg-cell";
  const avgAnnVal = annAvg[metricMeta.field];
  if (avgAnnVal === null || avgAnnVal === undefined) {
    avgAnnTd.classList.add("is-empty");
    avgAnnTd.textContent = "—";
  } else {
    avgAnnTd.textContent =
      metric === "rain" ? Number(avgAnnVal).toFixed(0) : `${Number(avgAnnVal).toFixed(1)}°`;
    avgAnnTd.title =
      metric === "rain"
        ? `Annual Norm: ${Number(avgAnnVal).toFixed(1)} mm (${annAvg.rain_mode || "station average"})`
        : `Annual Mean: ${Number(avgAnnVal).toFixed(1)}°C`;
  }
  avgTr.appendChild(avgAnnTd);

  tbody.appendChild(avgTr);
}

async function fetchClimateMatrix() {
  try {
    const res = await fetch("/api/climate/matrix", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    climateMatrixData = await res.json();
    renderClimateMatrix();
  } catch (err) {
    console.error("Climate matrix fetch failed:", err);
    setText("matrix-meta", "Unavailable");
    const tbody = document.getElementById("climate-matrix-body");
    if (tbody) {
      tbody.innerHTML = `<tr><td colspan="14" class="muted small matrix-loading-cell">Unable to load monthly climate matrix.</td></tr>`;
    }
  }
}

async function fetchRecords(period = activeRecordsPeriod, force = false) {
  const cached = recordsCache[period];
  const isFresh = cached && (Date.now() - cached.fetchedAt) < RECORDS_TTL_MS;

  if (!force && isFresh) {
    if (period === activeRecordsPeriod) renderRecords(cached.data);
    return;
  }

  try {
    const res = await fetch(`/api/records?period=${encodeURIComponent(period)}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    recordsCache[period] = { data, fetchedAt: Date.now() };
    if (period === activeRecordsPeriod) renderRecords(data);
  } catch (err) {
    console.error(`Records (${period}) fetch failed:`, err);
    if (period === activeRecordsPeriod) {
      setText("records-summary", "Unavailable");
      const grid = document.getElementById("records-grid");
      if (grid) grid.innerHTML = `<div class="muted small">Unable to load station records.</div>`;
    }
  }
}

function renderForecastIcon(iconKey, isDay = true) {
  const sunCircle = `<circle cx="32" cy="32" r="11" fill="#fbbf24" />`;
  const sunRays = `
    <g stroke="#fbbf24" stroke-width="3" stroke-linecap="round">
      <line x1="32" y1="8" x2="32" y2="14" />
      <line x1="32" y1="50" x2="32" y2="56" />
      <line x1="8" y1="32" x2="14" y2="32" />
      <line x1="50" y1="32" x2="56" y2="32" />
      <line x1="15" y1="15" x2="19.5" y2="19.5" />
      <line x1="44.5" y1="44.5" x2="49" y2="49" />
      <line x1="49" y1="15" x2="44.5" y2="19.5" />
      <line x1="19.5" y1="44.5" x2="15" y2="49" />
    </g>
  `;
  const moonCrescent = `<path d="M36 16a14 14 0 1 0 11 22 11 11 0 1 1-11-22z" fill="#e2e8f0" />`;
  const smallSun = `<circle cx="43" cy="21" r="9" fill="#fbbf24" />`;
  const smallMoon = `<path d="M44 13a9 9 0 1 0 7 14 7 7 0 1 1-7-14z" fill="#e2e8f0" />`;
  const cloudLight = `
    <path d="M21 44h23a9 9 0 0 0 1.4-17.9A12 12 0 0 0 22.5 23a10 10 0 0 0-1.5 21z" fill="#cbd5e1" />
  `;
  const cloudDark = `
    <path d="M20 40h24a8.5 8.5 0 0 0 1.3-16.9A11.5 11.5 0 0 0 23.2 20a9.5 9.5 0 0 0-3.2 20z" fill="#94a3b8" />
  `;

  let inner = cloudLight;
  switch (iconKey) {
    case "clear":
      inner = isDay ? `${sunRays}${sunCircle}` : moonCrescent;
      break;
    case "mostly-clear":
    case "partly-cloudy":
      inner = `${isDay ? smallSun : smallMoon}${cloudLight}`;
      break;
    case "cloudy":
      inner = cloudDark;
      break;
    case "fog":
      inner = `
        ${cloudDark}
        <g stroke="#94a3b8" stroke-width="3" stroke-linecap="round">
          <line x1="14" y1="47" x2="50" y2="47" />
          <line x1="19" y1="53" x2="45" y2="53" />
        </g>
      `;
      break;
    case "drizzle":
      inner = `
        ${cloudDark}
        <g stroke="#60a5fa" stroke-width="2.6" stroke-linecap="round">
          <line x1="23" y1="46" x2="21" y2="51" />
          <line x1="33" y1="46" x2="31" y2="51" />
          <line x1="43" y1="46" x2="41" y2="51" />
        </g>
      `;
      break;
    case "rain":
    case "showers":
      inner = `
        ${iconKey === "showers" && isDay ? smallSun : ""}
        ${cloudDark}
        <g stroke="#38bdf8" stroke-width="3" stroke-linecap="round">
          <line x1="22" y1="45" x2="18" y2="54" />
          <line x1="32" y1="45" x2="28" y2="54" />
          <line x1="42" y1="45" x2="38" y2="54" />
        </g>
      `;
      break;
    case "snow":
      inner = `
        ${cloudLight}
        <g fill="#e0f2fe">
          <circle cx="22" cy="50" r="2.5" />
          <circle cx="32" cy="52" r="2.5" />
          <circle cx="42" cy="50" r="2.5" />
        </g>
      `;
      break;
    case "storm":
      inner = `
        ${cloudDark}
        <polygon points="34,39 25,51 31,51 28,60 40,46 34,46" fill="#fbbf24" />
      `;
      break;
    default:
      inner = cloudLight;
  }

  return `<svg viewBox="0 0 64 64" aria-hidden="true">${inner}</svg>`;
}

function renderUvWindow() {
  const uv = forecastData?.uv_window;
  const bar = document.getElementById("uv-window-bar");
  const statusEl = document.getElementById("uv-win-status");
  const textEl = document.getElementById("uv-win-text");
  const peakEl = document.getElementById("uv-win-peak");
  const miniEl = document.getElementById("uv-window-mini");

  if (!uv) {
    if (bar) bar.hidden = true;
    if (miniEl) miniEl.hidden = true;
    return;
  }

  let status = "none";
  if (uv.required && uv.start_epoch && uv.end_epoch) {
    const nowSec = Math.floor(Date.now() / 1000);
    if (nowSec < uv.start_epoch) status = "upcoming";
    else if (nowSec <= uv.end_epoch) status = "active";
    else status = "ended";
  }

  const badgeMap = {
    active: "Protection Active",
    upcoming: "Upcoming",
    ended: "Window Ended",
    none: "Low UV Day",
  };

  if (bar && statusEl && textEl) {
    bar.className = `uv-window-bar status-${status}`;
    statusEl.className = `uv-win-pill status-${status}`;
    statusEl.textContent = badgeMap[status] || "UV";

    if (uv.required) {
      textEl.innerHTML = `Sun Protection Window (UV ≥ 3): <strong>${uv.range_label}</strong>`;
    } else {
      textEl.textContent = "Sun protection not required today (forecast UV stays below 3)";
    }

    if (peakEl) {
      peakEl.textContent =
        uv.peak_uv !== null && uv.peak_uv !== undefined
          ? `Forecast peak: UV ${Number(uv.peak_uv).toFixed(1)} around ${uv.peak_time}`
          : "";
    }
    bar.hidden = false;
  }

  if (miniEl) {
    miniEl.className = `uv-window-mini${status === "active" ? " is-active" : status === "upcoming" ? " is-upcoming" : ""}`;
    if (uv.required) {
      miniEl.textContent = `UV ≥3: ${uv.compact_label}`;
      miniEl.title = `Sun Protection Window: ${uv.range_label} (${badgeMap[status]})`;
    } else {
      miniEl.textContent = "UV < 3 all day";
      miniEl.title = "Forecast UV stays below 3 today";
    }
    miniEl.hidden = false;
  }
}

function renderForecast() {
  const body = document.getElementById("forecast-body");
  if (!body || !forecastData) return;

  renderUvWindow();

  setText(
    "forecast-title",
    activeForecastView === "24h"
      ? "Next 24 Hours — Ferny Grove"
      : "7-Day Forecast — Ferny Grove"
  );

  body.innerHTML = "";

  if (activeForecastView === "24h") {
    const strip = document.createElement("div");
    strip.className = "forecast-hourly-strip";

    (forecastData.hourly || []).forEach((hr, idx) => {
      const tile = document.createElement("div");
      tile.className = `forecast-hour-tile${idx === 0 ? " is-now" : ""}`;
      tile.title =
        hr.uv_index !== null && hr.uv_index !== undefined
          ? `${hr.condition} · UV ${hr.uv_index}`
          : hr.condition;

      const timeEl = document.createElement("div");
      timeEl.className = "fhour-time";
      timeEl.textContent = hr.time_label;

      const iconWrap = document.createElement("div");
      iconWrap.className = "forecast-icon";
      iconWrap.innerHTML = renderForecastIcon(hr.icon, hr.is_day);

      const tempEl = document.createElement("div");
      tempEl.className = "fhour-temp";
      tempEl.textContent = hr.temp_c !== null ? `${Math.round(hr.temp_c)}°` : "--";

      const rainEl = document.createElement("div");
      const hasRain = (hr.rain_chance || 0) >= 15 || (hr.rain_mm || 0) > 0;
      rainEl.className = `fhour-rain${hasRain ? "" : " is-dry"}`;
      rainEl.textContent =
        hr.rain_mm >= 0.2
          ? `${hr.rain_chance}% · ${hr.rain_mm}mm`
          : `${hr.rain_chance}% rain`;

      const gustEl = document.createElement("div");
      gustEl.className = "fhour-gust";
      gustEl.textContent = hr.wind_gust !== null ? `Gust ${hr.wind_gust} km/h` : "";

      tile.append(timeEl, iconWrap, tempEl, rainEl, gustEl);
      strip.appendChild(tile);
    });

    body.appendChild(strip);
    return;
  }

  // 7-Day Daily View with temperature range bars
  const grid = document.createElement("div");
  grid.className = "forecast-daily-grid";

  const weekMin = Number(forecastData.week_min ?? 0);
  const weekMax = Number(forecastData.week_max ?? 40);
  const weekSpan = Math.max(1, weekMax - weekMin);

  (forecastData.daily || []).forEach((day, idx) => {
    const tile = document.createElement("div");
    tile.className = `forecast-day-tile${idx === 0 ? " is-today" : ""}`;

    const head = document.createElement("div");
    head.className = "fday-head";
    const nameEl = document.createElement("span");
    nameEl.className = "fday-name";
    nameEl.textContent = day.day_label;
    const dateEl = document.createElement("span");
    dateEl.className = "fday-date";
    dateEl.textContent = day.date_short;
    head.append(nameEl, dateEl);

    const iconWrap = document.createElement("div");
    iconWrap.className = "forecast-icon";
    iconWrap.innerHTML = renderForecastIcon(day.icon, true);

    const condEl = document.createElement("div");
    condEl.className = "fday-cond";
    condEl.textContent = day.condition;

    // Temperature range bar scaled across the 7-day min/max window
    const rangeRow = document.createElement("div");
    rangeRow.className = "temp-range-row";

    const lowEl = document.createElement("span");
    lowEl.className = "temp-low-val";
    lowEl.textContent = day.min_c !== null ? `${Math.round(day.min_c)}°` : "--";

    const track = document.createElement("div");
    track.className = "temp-bar-track";

    if (day.min_c !== null && day.max_c !== null) {
      const leftPct = Math.max(0, Math.min(88, ((day.min_c - weekMin) / weekSpan) * 100));
      const rawWidth = ((day.max_c - day.min_c) / weekSpan) * 100;
      const widthPct = Math.max(12, Math.min(100 - leftPct, rawWidth));
      const fill = document.createElement("span");
      fill.className = "temp-bar-fill";
      fill.style.left = `${leftPct.toFixed(1)}%`;
      fill.style.width = `${widthPct.toFixed(1)}%`;
      track.appendChild(fill);
    }

    const highEl = document.createElement("span");
    highEl.className = "temp-high-val";
    highEl.textContent = day.max_c !== null ? `${Math.round(day.max_c)}°` : "--";

    rangeRow.append(lowEl, track, highEl);

    const meta = document.createElement("div");
    meta.className = "fday-meta";

    const rainEl = document.createElement("div");
    const hasRain = (day.rain_chance || 0) >= 20 || (day.rain_mm || 0) >= 0.2;
    rainEl.className = `fday-rain${hasRain ? "" : " is-dry"}`;
    rainEl.textContent =
      day.rain_mm >= 0.2
        ? `Rain: ${day.rain_chance}% (${day.rain_mm} mm)`
        : `Rain: ${day.rain_chance}%`;

    const windUvEl = document.createElement("div");
    const parts = [];
    if (day.wind_gust !== null) parts.push(`Gust ${day.wind_gust} km/h`);
    if (day.uv_max !== null) parts.push(`UV ${Math.round(day.uv_max)}`);
    windUvEl.textContent = parts.join(" · ");

    meta.append(rainEl, windUvEl);

    tile.append(head, iconWrap, condEl, rangeRow, meta);
    grid.appendChild(tile);
  });

  body.appendChild(grid);
}

async function fetchForecast() {
  try {
    const res = await fetch("/api/forecast", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    forecastData = await res.json();
    setText(
      "forecast-updated",
      forecastData.updated_display
        ? `Updated ${forecastData.updated_display} · Open-Meteo`
        : "Open-Meteo"
    );
    renderForecast();
  } catch (err) {
    console.error("Forecast fetch failed:", err);
    setText("forecast-updated", "Unavailable");
    const body = document.getElementById("forecast-body");
    if (body) {
      body.innerHTML = `<div class="muted small">Unable to load Ferny Grove forecast.</div>`;
    }
  }
}

let latestBomWarnings = null;
let latestFireData = null;
let latestCreekData = null;
let latestStormEventData = null;
let latestLightningData = null;
let lightningChart = null;
let latestSmokePm25 = { current: null, max: null };

const CARD_PAGE_MAP = {
  "card-radar": "/storms#card-radar",
  "card-lightning": "/storms#card-lightning",
  "card-creek": "/storms#card-creek",
  "card-storm-event": "/storms#card-storm-event",
  "card-fire": "/storms#card-fire",
  "card-chart": "/forecast#card-chart",
  "card-pressure-tracker": "/forecast#card-pressure-tracker",
  "card-rainfall": "/storms#card-storm-event",
  "card-records": "/climate#card-records",
  "card-history": "/climate#card-history",
  "card-climate-matrix": "/climate#card-climate-matrix",
};

function getCurrentPage() {
  return document.body?.dataset?.page || "live";
}

function getPreviewParam() {
  return new URLSearchParams(window.location.search).get("preview");
}

function buildPageUrl(pathWithHash) {
  const preview = getPreviewParam();
  if (!preview) return pathWithHash;
  const [basePath, hash = ""] = pathWithHash.split("#");
  const sep = basePath.includes("?") ? "&" : "?";
  return `${basePath}${sep}preview=${encodeURIComponent(preview)}${hash ? `#${hash}` : ""}`;
}

function applyPreviewToLinks() {
  if (!getPreviewParam()) return;
  document.querySelectorAll('a[data-preserve-preview="1"]').forEach((link) => {
    const rawHref = link.getAttribute("href");
    if (!rawHref || rawHref.startsWith("http") || rawHref.startsWith("#")) return;
    link.setAttribute("href", buildPageUrl(rawHref));
  });
}

function resolveLocalCardId(cardId) {
  if (!cardId) return null;
  if (document.getElementById(cardId)) return cardId;
  if (cardId === "card-rainfall" && document.getElementById("card-storm-event")) {
    return "card-storm-event";
  }
  return null;
}

function scrollToCard(cardId) {
  const localId = resolveLocalCardId(cardId);
  if (localId) {
    const card = document.getElementById(localId);
    if (!card) return;
    card.scrollIntoView({ behavior: "smooth", block: "start" });
    card.classList.remove("is-highlighted");
    void card.offsetWidth;
    card.classList.add("is-highlighted");
    setTimeout(() => card.classList.remove("is-highlighted"), 1800);
    return;
  }

  const dest = CARD_PAGE_MAP[cardId];
  if (dest) {
    window.location.href = buildPageUrl(dest);
  }
}

function highlightHashTarget() {
  const rawHash = window.location.hash;
  if (!rawHash || rawHash.length < 2) return;
  const targetId = decodeURIComponent(rawHash.slice(1));
  const localId = resolveLocalCardId(targetId);
  if (!localId) return;
  setTimeout(() => scrollToCard(localId), 260);
}

function updateNavAlertDot(hasSevere, hasAny) {
  const dot = document.getElementById("nav-storms-dot");
  if (!dot) return;
  if (!hasAny) {
    dot.hidden = true;
    dot.classList.remove("is-watch", "is-severe");
    return;
  }
  dot.classList.remove("is-watch", "is-severe");
  dot.classList.add(hasSevere ? "is-severe" : "is-watch");
  dot.hidden = false;
}

function renderTodayForecastCard(summary) {
  if (!document.getElementById("card-today-forecast")) return;
  const s = summary || {};

  const iconEl = document.getElementById("today-fc-icon");
  if (iconEl && s.forecast_icon && typeof renderForecastIcon === "function") {
    iconEl.innerHTML = renderForecastIcon(s.forecast_icon, true);
  }

  const hi = s.forecast_high_c;
  const lo = s.forecast_low_c;
  setText("today-fc-high", hi !== null && hi !== undefined ? `${Math.round(Number(hi))}°` : "--°");
  setText("today-fc-low", lo !== null && lo !== undefined ? `${Math.round(Number(lo))}°` : "--°");
  setText("today-fc-cond", s.forecast_condition || "Ferny Grove outlook");

  const rainEl = document.getElementById("today-fc-rain");
  if (rainEl) {
    const pct = s.forecast_rain_chance;
    const mm = Number(s.forecast_rain_mm || 0);
    if (pct !== null && pct !== undefined) {
      const pctInt = Math.round(Number(pct));
      rainEl.textContent = mm >= 0.5 ? `${pctInt}% · ${mm.toFixed(1)}mm` : `${pctInt}%`;
      rainEl.classList.toggle("rain-likely", pctInt >= 50);
    } else {
      rainEl.textContent = "--";
      rainEl.classList.remove("rain-likely");
    }
  }

  const uvEl = document.getElementById("today-fc-uv");
  if (uvEl) {
    uvEl.classList.remove("uv-high", "uv-very-high", "uv-extreme");
    if (s.forecast_uv_max !== null && s.forecast_uv_max !== undefined) {
      const uv = Number(s.forecast_uv_max);
      uvEl.textContent = uv.toFixed(1);
      if (uv >= 11) uvEl.classList.add("uv-extreme");
      else if (uv >= 8) uvEl.classList.add("uv-very-high");
      else if (uv >= 6) uvEl.classList.add("uv-high");
    } else {
      uvEl.textContent = "--";
    }
  }
}

function updateExploreBadges(data) {
  if (!data || !document.getElementById("card-explore")) return;
  const s = data.summary || {};

  if (data.updated_display) {
    setText("explore-updated", `Status checked ${data.updated_display}`);
  }

  // Forecast & Trends pill (today's high/low + rain chance)
  const forecastPill = document.getElementById("explore-forecast-pill");
  if (forecastPill) {
    const hi = s.forecast_high_c;
    const lo = s.forecast_low_c;
    const rainPct = s.forecast_rain_chance;
    const parts = [];

    if (hi !== null && hi !== undefined && lo !== null && lo !== undefined) {
      parts.push(`${Math.round(Number(hi))}° / ${Math.round(Number(lo))}°`);
    } else if (hi !== null && hi !== undefined) {
      parts.push(`High ${Math.round(Number(hi))}°`);
    }

    if (rainPct !== null && rainPct !== undefined) {
      parts.push(`${Math.round(Number(rainPct))}% rain`);
    }

    if (parts.length > 0) {
      const pctNum = Number(rainPct ?? 0);
      const tone = pctNum >= 60 ? "tone-watch" : "tone-neutral";
      forecastPill.className = `explore-pill ${tone}`;
      forecastPill.textContent = parts.join(" · ");
    } else {
      forecastPill.className = "explore-pill tone-neutral";
      forecastPill.textContent = "7-Day & 24h";
    }
  }
  
  // Radar & Hazards pill
  const stormsPill = document.getElementById("explore-storms-pill");
  if (stormsPill) {
    const bomCount = Number(s.bom_active_count || 0);
    const bomSevere = data.warnings?.highest_severity === "severe";
    const fireRank = Number(data.fire?.highest_incident_level?.rank || 0);
    const fireCount = Number(s.fire_incidents_count || 0);
    const ltgPhase = s.lightning_phase || "quiet";
    const creekCode = s.creek_code || "normal";
    const rainActive = s.storm_status === "active";
    const peakRate = Number(data.storm?.peak_rate_mm_hr || 0);

    let label = "All Clear";
    let tone = "tone-good";

    if (ltgPhase === "overhead") {
      label = "Lightning Overhead";
      tone = "tone-severe";
    } else if (fireRank >= 3) {
      label = fireRank >= 4 ? "Bushfire Emergency" : "Bushfire Watch & Act";
      tone = "tone-severe";
    } else if (creekCode === "major" || creekCode === "moderate") {
      label = s.creek_label || "Flood Warning";
      tone = "tone-severe";
    } else if (rainActive && peakRate >= 50) {
      label = `Intense Rain ${peakRate.toFixed(0)} mm/hr`;
      tone = "tone-severe";
    } else if (bomSevere) {
      label = `BOM Severe (${bomCount})`;
      tone = "tone-severe";
    } else if (ltgPhase === "approaching" || ltgPhase === "distant") {
      label = `Lightning ${s.lightning_label || "Nearby"}`;
      tone = "tone-watch";
    } else if (creekCode === "minor" || creekCode === "watch") {
      label = s.creek_label || "Creek Rising";
      tone = "tone-watch";
    } else if (fireRank >= 2 || fireCount > 0) {
      label = `${fireCount} QFD ${fireCount === 1 ? "Incident" : "Incidents"}`;
      tone = "tone-watch";
    } else if (bomCount > 0) {
      label = `BOM Advisory (${bomCount})`;
      tone = "tone-watch";
    } else if (s.fire_rating_code && s.fire_rating_code !== "no_rating") {
      label = `Fire: ${s.fire_rating_label}`;
      tone = "tone-watch";
    }

    stormsPill.className = `explore-pill ${tone}`;
    stormsPill.textContent = label;
  }

  // Rainfall & Records pill
  const climatePill = document.getElementById("explore-climate-pill");
  if (climatePill) {
    const stormStatus = s.storm_status || "none";
    const totalVal = s.storm_total_mm;
    const totalTxt =
      totalVal !== null && totalVal !== undefined
        ? `${Number(totalVal).toFixed(1)} mm`
        : null;

    if (stormStatus === "active" && totalTxt) {
      climatePill.className = "explore-pill tone-watch";
      climatePill.textContent = `Active Storm: ${totalTxt}`;
    } else if (stormStatus === "paused" && totalTxt) {
      climatePill.className = "explore-pill tone-watch";
      climatePill.textContent = `Storm Window: ${totalTxt}`;
    } else if (stormStatus === "recent" && totalTxt) {
      climatePill.className = "explore-pill tone-neutral";
      climatePill.textContent = `Last Storm: ${totalTxt}`;
    } else {
      climatePill.className = "explore-pill tone-neutral";
      climatePill.textContent = "Dry Spell";
    }
  }
}

async function fetchHazardsSummary() {
  try {
    const preview = getPreviewParam();
    const url = preview
      ? `/api/hazards?preview=${encodeURIComponent(preview)}`
      : "/api/hazards";

    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();

    latestBomWarnings = data.warnings || null;
    latestFireData = data.fire || null;
    latestCreekData = data.creek || null;
    latestStormEventData = data.storm || null;
    latestLightningData = data.lightning || null;

    renderUnifiedWarnings();
    updateExploreBadges(data);
    renderTodayForecastCard(data.summary);
  } catch (err) {
    console.error("Hazards summary fetch failed:", err);
  }
}

async function fetchHeaderWeather() {
  try {
    const res = await fetch("/api/weather", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();

    // Shared header: sunrise, sunset, countdown, moon & live status pill
    setText("sunrise-time", data.sunrise || "--");
    setText("sunset-time", data.sunset || "--");
    setText("sun-countdown-label", data.sun_countdown_label || "Daylight left");
    setText("sun-countdown-value", data.sun_countdown || "--");

    if (data.moon_phase_name) {
      const illum =
        data.moon_illumination !== null && data.moon_illumination !== undefined
          ? ` (${Math.round(Number(data.moon_illumination))}%)`
          : "";
      setText("moon-label", `${data.moon_phase_name}${illum}`);
    }

    const moonIconEl = document.getElementById("moon-icon");
    if (moonIconEl && !moonIconEl.innerHTML.trim()) {
      moonIconEl.innerHTML =
        '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">' +
        '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
    }

    const ageMin = Number(data.age_minutes ?? 0);
    setText("status-text", ageMin > 15 ? `Stale (${Math.round(ageMin)}m)` : "Live");
    setText("last-updated", data.updated_display || "--");

    const statusPill = document.getElementById("status-pill");
    if (statusPill) {
      statusPill.classList.remove("offline", "error");
      statusPill.classList.toggle("stale", ageMin > 15);
    }

    // Keep Fire card PM2.5 smoke strip synced on /storms without a duplicate fetch
    latestSmokePm25 = {
      current: data.pm25 !== null && data.pm25 !== undefined ? Number(data.pm25) : null,
      max: data.pm25_max !== null && data.pm25_max !== undefined ? Number(data.pm25_max) : null,
    };
    renderFireSmoke();
  } catch (err) {
    console.error("Header telemetry sync failed:", err);
    setText("status-text", "Offline");
  }
}

function classifySmokePm25(pm25) {
  const val = Number(pm25);
  if (!Number.isFinite(val)) return null;
  if (val < 12.5) {
    return {
      code: "good",
      label: "Good",
      advice: "Air quality is good — normal outdoor activity.",
    };
  }
  if (val < 25.0) {
    return {
      code: "fair",
      label: "Fair",
      advice: "Light haze possible — sensitive groups monitor symptoms.",
    };
  }
  if (val < 50.0) {
    return {
      code: "poor",
      label: "Poor",
      advice: "Noticeable smoke — sensitive groups reduce outdoor activity and close windows.",
    };
  }
  if (val < 150.0) {
    return {
      code: "very-poor",
      label: "Very Poor",
      advice: "Heavy smoke — avoid prolonged outdoor exertion and keep doors and windows closed.",
    };
  }
  return {
    code: "extremely-poor",
    label: "Extremely Poor",
    advice: "Hazardous smoke — stay indoors with filtered air and follow QLD Health advice.",
  };
}

function renderFireSmoke() {
  const strip = document.getElementById("fire-smoke-strip");
  const pill = document.getElementById("fire-smoke-pill");
  const valEl = document.getElementById("fire-smoke-val");
  const peakEl = document.getElementById("fire-smoke-peak");
  const adviceEl = document.getElementById("fire-smoke-advice");
  if (!strip || !pill || !valEl) return;

  const previewVal = latestFireData?.smoke_preview_pm25;
  const isPreview = previewVal !== null && previewVal !== undefined;
  const curVal = isPreview ? Number(previewVal) : latestSmokePm25.current;
  const maxVal = isPreview ? Number(previewVal) : latestSmokePm25.max;

  const info = classifySmokePm25(curVal);
  if (!info) {
    strip.hidden = true;
    return;
  }

  strip.className = `fire-smoke-strip smoke-${info.code}`;
  pill.className = `smoke-pill smoke-${info.code}`;
  pill.textContent = `Smoke: ${info.label}`;
  valEl.textContent = `Local PM2.5: ${Number(curVal).toFixed(1)} µg/m³${isPreview ? " (Preview)" : ""}`;

  if (peakEl) {
    peakEl.textContent =
      Number.isFinite(maxVal) && !isPreview
        ? `Today's peak: ${Number(maxVal).toFixed(1)} µg/m³`
        : "";
  }
  if (adviceEl) {
    adviceEl.textContent = info.advice;
  }
  strip.hidden = false;
}

async function fetchSmokePm25() {
  try {
    const res = await fetch("/api/weather", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    latestSmokePm25 = {
      current: data.pm25 !== null && data.pm25 !== undefined ? Number(data.pm25) : null,
      max: data.pm25_max !== null && data.pm25_max !== undefined ? Number(data.pm25_max) : null,
    };
    renderFireSmoke();
  } catch (err) {
    console.error("Smoke PM2.5 sync failed:", err);
  }
}

function renderUnifiedWarnings() {
  const banner = document.getElementById("warnings-banner");
  if (!banner) return;

  const items = [];
  const activeSources = new Set();

  // 1. BOM Weather Warnings
  if (latestBomWarnings?.active && Array.isArray(latestBomWarnings.warnings)) {
    latestBomWarnings.warnings.forEach((w) => {
      const isSev = w.severity === "severe";
      activeSources.add("BOM");
      items.push({
        sourceKey: "bom",
        sourceLabel: "BOM",
        severity: isSev ? "severe" : "watch",
        priority: isSev ? 60 : 20,
        title: w.title,
        meta: w.issued ? `Issued: ${w.issued}` : "",
        extHref: w.link || latestBomWarnings.source_url || "https://www.bom.gov.au/qld/warnings.shtml",
        extLabel: "View on BOM ↗",
        scrollTarget: null,
        scrollLabel: null,
      });
    });
  }

  // 2. Nearby QFD Bushfire Warnings (Advice, Watch & Act, Emergency Warning within 25 km)
  if (Array.isArray(latestFireData?.incidents)) {
    latestFireData.incidents.forEach((inc) => {
      const rank = Number(inc.level?.rank || 0);
      if (rank < 2) return; // Keep routine "Information" entries inside the Fire card only
      activeSources.add("QFD");
      const isSev = rank >= 3;
      const distStr = `${Number(inc.distance_km).toFixed(1)} km ${inc.bearing || ""}`.trim();
      const metaParts = [];
      if (inc.status) metaParts.push(`Status: ${inc.status}`);
      if (inc.updated) metaParts.push(`Updated: ${inc.updated}`);
      items.push({
        sourceKey: "qfd",
        sourceLabel: `QFD · ${distStr}`,
        severity: isSev ? "severe" : "watch",
        priority: rank >= 4 ? 100 : rank === 3 ? 80 : 35,
        title: inc.title,
        meta: metaParts.join(" · "),
        extHref: latestFireData.source_url || "https://www.fire.qld.gov.au/Current-Incidents",
        extLabel: "QFD Map ↗",
        scrollTarget: "card-fire",
        scrollLabel: "View Fire Card ↓",
      });
    });
  }

  // 3. Kedron Brook Flood Levels (Minor, Moderate, or Major Flood)
  if (Array.isArray(latestCreekData?.gauges)) {
    const floodPrio = { major: 90, moderate: 75, minor: 40 };
    latestCreekData.gauges.forEach((g) => {
      const code = g.status?.code;
      if (!g.available || !floodPrio[code]) return;
      activeSources.add("Brisbane City Council");
      const isSev = code === "major" || code === "moderate";
      const curM = Number(g.current_m);
      const minorM = Number(g.thresholds?.minor_m);
      const aboveM = Number.isFinite(minorM) ? Math.max(0, curM - minorM) : null;
      const metaParts = [];
      if (g.measured_display) metaParts.push(`Measured: ${g.measured_display}`);
      if (aboveM !== null) {
        metaParts.push(`${aboveM.toFixed(2)} m above Minor (${minorM.toFixed(1)} m)`);
      }
      items.push({
        sourceKey: "creek",
        sourceLabel: "Kedron Brook",
        severity: isSev ? "severe" : "watch",
        priority: floodPrio[code],
        title: `${g.status.label} — ${g.name} (${curM.toFixed(2)} m AHD · ${g.trend_label || "Steady"})`,
        meta: metaParts.join(" · "),
        extHref: null,
        extLabel: null,
        scrollTarget: "card-creek",
        scrollLabel: "View Gauge ↓",
      });
    });
  }

  // 4. Intense Station Rainfall Rate (>= 50 mm/hr during an active storm)
  const activeRainRate = Number(latestStormEventData?.peak_rate_mm_hr || 0);
  if (
    latestStormEventData?.has_event &&
    latestStormEventData.status === "active" &&
    activeRainRate >= 50.0
  ) {
    activeSources.add("Ferny Grove Station");
    const totalMm = Number(latestStormEventData.total_mm || 0).toFixed(1);
    const metaParts = [];
    if (latestStormEventData.peak_rate_time) {
      metaParts.push(`Peak at ${latestStormEventData.peak_rate_time}`);
    }
    if (
      latestStormEventData.max_gust_kmh !== null &&
      latestStormEventData.max_gust_kmh !== undefined
    ) {
      metaParts.push(`Max gust ${Number(latestStormEventData.max_gust_kmh).toFixed(1)} km/h`);
    }
    metaParts.push("Flash flooding possible");
    items.push({
      sourceKey: "rain",
      sourceLabel: "Intense Rain",
      severity: "severe",
      priority: 70,
      title: `Torrential Rain Rate — ${activeRainRate.toFixed(1)} mm/hr (${totalMm} mm storm total)`,
      meta: metaParts.join(" · "),
      extHref: null,
      extLabel: null,
      scrollTarget: "card-rainfall",
      scrollLabel: "View Storm Rain ↓",
    });
  }

  // 5. Local Lightning Proximity (Overhead <= 10 km or Approaching <= 15 km)
  if (latestLightningData?.banner_severity) {
    activeSources.add("Ferny Grove Station");
    const isSev = latestLightningData.banner_severity === "severe";
    const closestKm = latestLightningData.closest_30m_km;
    const strikes15 = Number(latestLightningData.strikes_15m || 0);
    const distTxt =
      closestKm !== null && closestKm !== undefined
        ? `${Number(closestKm).toFixed(1)} km`
        : "nearby";
    const headingPrefix =
      latestLightningData.phase === "overhead"
        ? "Lightning Overhead"
        : "Approaching Lightning";

    const metaParts = [];
    if (latestLightningData.movement_label) {
      metaParts.push(latestLightningData.movement_label);
    }
    if (
      latestLightningData.barometer_delta_15m !== null &&
      latestLightningData.barometer_delta_15m !== undefined &&
      Number(latestLightningData.barometer_delta_15m) <= -0.6
    ) {
      metaParts.push(
        `15m pressure ${Number(latestLightningData.barometer_delta_15m).toFixed(1)} hPa`
      );
    }
    if (latestLightningData.all_clear_remaining_min > 0 && latestLightningData.all_clear_at) {
      metaParts.push(`All-Clear at ${latestLightningData.all_clear_at}`);
    } else if (latestLightningData.guidance) {
      metaParts.push(latestLightningData.guidance);
    }

    items.push({
      sourceKey: "lightning",
      sourceLabel: isSev ? "Lightning · Overhead" : "Lightning · Near",
      severity: isSev ? "severe" : "watch",
      priority: isSev ? 95 : 65,
      title: `${headingPrefix} — Closest strike ${distTxt} (${strikes15} ${
        strikes15 === 1 ? "strike" : "strikes"
      } in 15m)`,
      meta: metaParts.join(" · "),
      extHref: null,
      extLabel: null,
      scrollTarget: "card-lightning",
      scrollLabel: "View Lightning ↓",
    });
  }

  if (items.length === 0) {
    banner.hidden = true;
    banner.innerHTML = "";
    updateNavAlertDot(false, false);
    return;
  }

  items.sort((a, b) => b.priority - a.priority);

  const hasSevere = items.some((it) => it.severity === "severe");
  updateNavAlertDot(hasSevere, true);
  banner.className = `warnings-banner ${hasSevere ? "sev-severe" : "sev-watch"}`;
  banner.innerHTML = "";

  const head = document.createElement("div");
  head.className = "warnings-head";

  const titleWrap = document.createElement("div");
  titleWrap.className = "warnings-title-wrap";
  const pulse = document.createElement("span");
  pulse.className = "warn-pulse";
  pulse.setAttribute("aria-hidden", "true");
  const titleText = document.createElement("span");
  const bomOnly = activeSources.size === 1 && activeSources.has("BOM");
  if (bomOnly) {
    titleText.textContent = hasSevere
      ? `Active BOM Weather Warning (${items.length})`
      : `BOM Weather Watch / Advisory (${items.length})`;
  } else {
    titleText.textContent = hasSevere
      ? `Active Local Hazard Alert (${items.length})`
      : `Local Hazard Watch / Advisory (${items.length})`;
  }
  titleWrap.append(pulse, titleText);

  const source = document.createElement("div");
  source.className = "warnings-source";
  const checkedStr =
    latestBomWarnings?.updated_display ||
    latestFireData?.updated_display ||
    latestCreekData?.updated_display ||
    "";
  source.textContent = `Sources: ${Array.from(activeSources).join(" · ")}${
    checkedStr ? ` · Checked ${checkedStr}` : ""
  }`;

  head.append(titleWrap, source);

  const list = document.createElement("div");
  list.className = "warnings-list";

  items.forEach((it) => {
    const row = document.createElement("div");
    row.className = `warning-item ${it.severity === "severe" ? "is-severe" : "is-watch"}`;

    const textWrap = document.createElement("div");
    textWrap.className = "warning-text";

    const titleRow = document.createElement("div");
    titleRow.className = "warning-title-row";

    const tag = document.createElement("span");
    tag.className = `warning-source-tag src-${it.sourceKey}`;
    tag.textContent = it.sourceLabel;
    titleRow.appendChild(tag);

    if (it.extHref && !it.scrollTarget) {
      const nameLink = document.createElement("a");
      nameLink.className = "warning-name";
      nameLink.href = it.extHref;
      nameLink.target = "_blank";
      nameLink.rel = "noopener noreferrer";
      nameLink.textContent = it.title;
      titleRow.appendChild(nameLink);
    } else {
      const nameSpan = document.createElement("span");
      nameSpan.className = "warning-name";
      nameSpan.textContent = it.title;
      titleRow.appendChild(nameSpan);
    }

    textWrap.appendChild(titleRow);

    if (it.meta) {
      const metaEl = document.createElement("div");
      metaEl.className = "warning-issued";
      metaEl.textContent = it.meta;
      textWrap.appendChild(metaEl);
    }

    const actions = document.createElement("div");
    actions.className = "warning-actions";

    if (it.scrollTarget) {
      const onThisPage = Boolean(resolveLocalCardId(it.scrollTarget));
      const baseLabel = (it.scrollLabel || "View").replace(/\s*[↓→]\s*$/, "");
      const jumpBtn = document.createElement("button");
      jumpBtn.type = "button";
      jumpBtn.className = "warning-link-btn";
      jumpBtn.textContent = `${baseLabel} ${onThisPage ? "↓" : "→"}`;
      jumpBtn.addEventListener("click", () => scrollToCard(it.scrollTarget));
      actions.appendChild(jumpBtn);
    }

    if (it.extHref) {
      const extBtn = document.createElement("a");
      extBtn.className = "warning-link-btn";
      extBtn.href = it.extHref;
      extBtn.target = "_blank";
      extBtn.rel = "noopener noreferrer";
      extBtn.textContent = it.extLabel || "Details ↗";
      actions.appendChild(extBtn);
    }

    row.append(textWrap, actions);
    list.appendChild(row);
  });

  banner.append(head, list);
  banner.hidden = false;
}

function renderWarnings(data) {
  latestBomWarnings = data;
  renderUnifiedWarnings();
}

async function fetchWarnings() {
  try {
    const pageParams = new URLSearchParams(window.location.search);
    const preview = pageParams.get("preview");
    const url =
      preview === "storm" || preview === "all"
        ? "/api/warnings?preview=storm"
        : "/api/warnings";

    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderWarnings(data);
  } catch (err) {
    console.error("BOM warnings fetch failed:", err);
  }
}

async function fetchCapitals() {
  const grid = document.getElementById("capitals-grid");
  if (!grid) return;

  try {
    const res = await fetch("/api/capitals", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();

    setText("capitals-updated", data.updated_display || "--");
    grid.innerHTML = "";

    data.cities.forEach((city) => {
      const tile = document.createElement("div");
      tile.className = "capital-tile";

      const top = document.createElement("div");
      top.className = "capital-top";

      const title = document.createElement("div");
      const nameSpan = document.createElement("span");
      nameSpan.className = "capital-name";
      nameSpan.textContent = city.name;
      const stateSpan = document.createElement("span");
      stateSpan.className = "capital-state";
      stateSpan.textContent = city.state;
      title.append(nameSpan, stateSpan);

      const nowWrap = document.createElement("div");
      nowWrap.className = "capital-now";
      if (city.icon) {
        const img = document.createElement("img");
        img.src = city.icon;
        img.alt = city.condition;
        img.loading = "lazy";
        nowWrap.appendChild(img);
      }
      const tempSpan = document.createElement("span");
      tempSpan.className = "capital-temp";
      tempSpan.textContent = `${city.temp_c}°`;
      nowWrap.appendChild(tempSpan);

      top.append(title, nowWrap);

      const cond = document.createElement("div");
      cond.className = "capital-cond";
      cond.textContent = city.condition;

      const forecast = document.createElement("div");
      forecast.className = "capital-forecast";
      const rangeSpan = document.createElement("span");
      rangeSpan.textContent = `Today: ${city.min_c}° / ${city.max_c}°`;
      const rainSpan = document.createElement("span");
      rainSpan.textContent = `Rain: ${city.rain_chance}%`;
      forecast.append(rangeSpan, rainSpan);

      tile.append(top, cond, forecast);
      grid.appendChild(tile);
    });
  } catch (err) {
    console.error("Capitals fetch failed:", err);
    grid.innerHTML = `<div class="muted small">Unable to load capital city forecasts.</div>`;
  }
}

let activeInlineVideo = null;

function createExpandButton(ariaLabel, onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "media-expand-btn";
  btn.setAttribute("aria-label", ariaLabel);
  btn.title = ariaLabel;
  btn.innerHTML = `
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" />
    </svg>
    <span>Expand</span>
  `;
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    onClick();
  });
  return btn;
}

let corridorCamsCache = null;
let activeCorridorCamId = null;

function hideLightboxCamBar() {
  const bar = document.getElementById("lightbox-cam-bar");
  if (bar) {
    bar.hidden = true;
    bar.innerHTML = "";
  }
  activeCorridorCamId = null;
}

function openImageLightbox(imgEl) {
  const overlay = document.getElementById("media-lightbox");
  const lbImg = document.getElementById("lightbox-img");
  const lbVideo = document.getElementById("lightbox-video");
  if (!overlay || !lbImg || !lbVideo || !imgEl) return;

  const src = imgEl.currentSrc || imgEl.getAttribute("src");
  if (!src) return;

  hideLightboxCamBar();

  // Reset video element when switching to image view
  lbVideo.pause();
  lbVideo.removeAttribute("src");
  lbVideo.load();
  lbVideo.hidden = true;
  activeInlineVideo = null;

  lbImg.src = src;
  lbImg.alt = imgEl.alt || "Full-size Weather Cam snapshot";
  lbImg.hidden = false;

  const customTitle = imgEl.dataset.lightboxTitle?.trim();
  const customSubtitle = imgEl.dataset.lightboxSubtitle?.trim();
  if (customTitle) {
    setText("lightbox-title", customTitle);
    setText("lightbox-subtitle", customSubtitle || "");
  } else {
    setText("lightbox-title", "Weather Cam — Ferny Grove");
    const camTs = document.getElementById("cam-timestamp")?.textContent?.trim() || "";
    setText("lightbox-subtitle", camTs);
  }

  overlay.hidden = false;
  document.body.classList.add("lightbox-open");
}

function openVideoLightbox(videoEl) {
  const overlay = document.getElementById("media-lightbox");
  const lbImg = document.getElementById("lightbox-img");
  const lbVideo = document.getElementById("lightbox-video");
  if (!overlay || !lbImg || !lbVideo || !videoEl) return;

  const sourceEl = videoEl.querySelector("source");
  const src = videoEl.currentSrc || sourceEl?.getAttribute("src") || videoEl.getAttribute("src");
  if (!src) return;

  hideLightboxCamBar();

  const resumeTime = Number.isFinite(videoEl.currentTime) ? videoEl.currentTime : 0;
  videoEl.pause();
  activeInlineVideo = videoEl;

  lbImg.hidden = true;
  lbImg.removeAttribute("src");

  lbVideo.hidden = false;
  lbVideo.src = src;
  lbVideo.load();

  const seekAndPlay = () => {
    if (resumeTime > 0 && Number.isFinite(lbVideo.duration) && resumeTime < lbVideo.duration) {
      lbVideo.currentTime = resumeTime;
    }
    lbVideo.play().catch(() => {});
  };

  if (lbVideo.readyState >= 1) {
    seekAndPlay();
  } else {
    lbVideo.addEventListener("loadedmetadata", seekAndPlay, { once: true });
  }

  setText("lightbox-title", "Daily Timelapse — Ferny Grove");
  const tlTs = document.getElementById("timelapse-updated")?.textContent?.trim() || "";
  setText("lightbox-subtitle", tlTs && tlTs !== "--" ? `Updated ${tlTs}` : "");

  overlay.hidden = false;
  document.body.classList.add("lightbox-open");
}

function selectCorridorCam(cam, attribution, forceRefresh = false) {
  const lbImg = document.getElementById("lightbox-img");
  const bar = document.getElementById("lightbox-cam-bar");
  if (!lbImg || !cam) return;

  activeCorridorCamId = cam.id;

  if (bar) {
    bar.querySelectorAll(".lightbox-cam-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.camId === cam.id);
    });
  }

  const nowStr = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  setText("lightbox-title", cam.title);
  setText("lightbox-subtitle", `Loaded ${nowStr} · ${attribution || "QLDTraffic"}`);

  const forceParam = forceRefresh ? "&force=1" : "";
  lbImg.alt = cam.title;
  lbImg.src = `/api/creek/cam/${encodeURIComponent(cam.id)}?t=${Date.now()}${forceParam}`;
  lbImg.hidden = false;
}

async function openCorridorCamsLightbox(initialCamId = null) {
  const overlay = document.getElementById("media-lightbox");
  const lbImg = document.getElementById("lightbox-img");
  const lbVideo = document.getElementById("lightbox-video");
  const bar = document.getElementById("lightbox-cam-bar");
  if (!overlay || !lbImg || !lbVideo || !bar) return;

  // Reset video element
  lbVideo.pause();
  lbVideo.removeAttribute("src");
  lbVideo.load();
  lbVideo.hidden = true;
  activeInlineVideo = null;

  if (!corridorCamsCache) {
    try {
      const res = await fetch("/api/creek/cameras", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      corridorCamsCache = await res.json();
    } catch (err) {
      console.error("Corridor cameras load failed:", err);
      return;
    }
  }

  const cams = corridorCamsCache?.cameras || [];
  const attribution = corridorCamsCache?.attribution || "QLDTraffic";
  if (!cams.length) return;

  bar.innerHTML = "";
  const pillsWrap = document.createElement("div");
  pillsWrap.className = "lightbox-cam-pills";

  cams.forEach((cam) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "lightbox-cam-pill";
    btn.dataset.camId = cam.id;
    btn.textContent = cam.label;
    btn.addEventListener("click", () => selectCorridorCam(cam, attribution, false));
    pillsWrap.appendChild(btn);
  });

  const refreshBtn = document.createElement("button");
  refreshBtn.type = "button";
  refreshBtn.className = "btn-subtle";
  refreshBtn.textContent = "Refresh Shot";
  refreshBtn.addEventListener("click", () => {
    const cur = cams.find((c) => c.id === activeCorridorCamId) || cams[0];
    selectCorridorCam(cur, attribution, true);
  });

  bar.append(pillsWrap, refreshBtn);
  bar.hidden = false;

  const chosen = cams.find((c) => c.id === initialCamId) || cams[0];
  selectCorridorCam(chosen, attribution, false);

  overlay.hidden = false;
  document.body.classList.add("lightbox-open");
}

function closeMediaLightbox() {
  const overlay = document.getElementById("media-lightbox");
  const lbImg = document.getElementById("lightbox-img");
  const lbVideo = document.getElementById("lightbox-video");
  if (!overlay || overlay.hidden) return;

  if (lbVideo && !lbVideo.hidden) {
    if (activeInlineVideo && Number.isFinite(lbVideo.currentTime)) {
      try {
        activeInlineVideo.currentTime = lbVideo.currentTime;
      } catch (_err) {
        // Ignore seek errors if inline video metadata is not loaded
      }
    }
    lbVideo.pause();
    lbVideo.removeAttribute("src");
    lbVideo.load();
    lbVideo.hidden = true;
  }

  if (lbImg) {
    lbImg.hidden = true;
    lbImg.removeAttribute("src");
  }

  hideLightboxCamBar();
  activeInlineVideo = null;
  overlay.hidden = true;
  document.body.classList.remove("lightbox-open");
}

function initMediaLightbox() {
  const overlay = document.getElementById("media-lightbox");
  const closeBtn = document.getElementById("lightbox-close");
  if (!overlay) return;

  // Close on X button, backdrop tap/click, or Escape key
  closeBtn?.addEventListener("click", closeMediaLightbox);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeMediaLightbox();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !overlay.hidden) closeMediaLightbox();
  });

  // Wire Weather Cam snapshot
  const camImg = document.getElementById("cam-image");
  if (camImg) {
    camImg.classList.add("media-clickable");
    camImg.title = "Click to view full size";
    camImg.addEventListener("click", () => openImageLightbox(camImg));

    const camHost = camImg.parentElement;
    if (camHost && !camHost.querySelector(".media-expand-btn")) {
      camHost.classList.add("media-zoom-host");
      camHost.appendChild(
        createExpandButton("Expand Weather Cam snapshot", () => openImageLightbox(camImg))
      );
    }
  }

  // Wire Daily Timelapse video
  const tlVideo =
    document.getElementById("timelapse-video") ||
    document.querySelector(".card-timelapse video");
  if (tlVideo) {
    tlVideo.setAttribute("playsinline", "");
    tlVideo.classList.add("media-clickable");

    // Clicking the picture area (above the bottom ~54px playback bar) opens the overlay
    tlVideo.addEventListener("click", (e) => {
      const rect = tlVideo.getBoundingClientRect();
      const clickY = e.clientY - rect.top;
      if (rect.height > 100 && clickY < rect.height - 54) {
        e.preventDefault();
        openVideoLightbox(tlVideo);
      }
    });

    const tlHost = tlVideo.parentElement;
    if (tlHost && !tlHost.querySelector(".media-expand-btn")) {
      tlHost.classList.add("media-zoom-host");
      tlHost.appendChild(
        createExpandButton("Expand Daily Timelapse video", () => openVideoLightbox(tlVideo))
      );
    }
  }
}

function buildCreekSparklineSvg(points, minorM) {
  if (!Array.isArray(points) || points.length < 2) {
    return `<div class="muted small" style="display:flex;align-items:center;height:100%;">No 24h series</div>`;
  }

  const w = 320;
  const h = 48;
  const padX = 4;
  const padY = 5;

  const vals = points.map((p) => Number(p.v));
  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const mid = (rawMin + rawMax) / 2;
  // Enforce a 0.50m minimum Y-span so calm baseflow doesn't exaggerate 1cm sensor noise
  const span = Math.max(0.5, (rawMax - rawMin) * 1.25);
  let yMin = mid - span / 2;
  let yMax = mid + span / 2;

  // Include the Minor Flood line only if water is within 0.5m of it
  const showMinor = Number.isFinite(minorM) && rawMax >= minorM - 0.5;
  if (showMinor && minorM > yMax) {
    yMax = minorM + 0.1;
  }

  const xFor = (i) => padX + (i / (points.length - 1)) * (w - padX * 2);
  const yFor = (v) => padY + (1 - (v - yMin) / Math.max(0.01, yMax - yMin)) * (h - padY * 2);

  const coords = points.map((p, i) => `${xFor(i).toFixed(1)},${yFor(Number(p.v)).toFixed(1)}`);
  const linePath = `M ${coords.join(" L ")}`;
  const areaPath = `${linePath} L ${xFor(points.length - 1).toFixed(1)},${(h - padY).toFixed(1)} L ${xFor(0).toFixed(1)},${(h - padY).toFixed(1)} Z`;

  const lastX = xFor(points.length - 1).toFixed(1);
  const lastY = yFor(vals[vals.length - 1]).toFixed(1);

  let minorLine = "";
  if (showMinor) {
    const my = yFor(minorM).toFixed(1);
    minorLine = `<line x1="${padX}" y1="${my}" x2="${w - padX}" y2="${my}" stroke="#fb923c" stroke-width="1" stroke-dasharray="4 3" opacity="0.8" />`;
  }

  return `
    <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-label="24-hour stream height trend">
      ${minorLine}
      <path d="${areaPath}" fill="rgba(56, 189, 248, 0.14)" />
      <path d="${linePath}" fill="none" stroke="#38bdf8" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />
      <circle cx="${lastX}" cy="${lastY}" r="3" fill="#f8fafc" stroke="#38bdf8" stroke-width="1.5" />
    </svg>
  `;
}

function renderCreek(data) {
  const grid = document.getElementById("creek-grid");
  const badge = document.getElementById("creek-overall-badge");
  if (!grid || !data) return;

  latestCreekData = data;
  renderUnifiedWarnings();

  if (badge && data.highest_status) {
    badge.textContent = data.highest_status.label || "Normal";
    badge.className = `badge creek-badge sev-${data.highest_status.code || "normal"}`;
  }

  setText(
    "creek-updated",
    data.updated_display
      ? `Checked ${data.updated_display} · Brisbane City Council`
      : "Brisbane City Council"
  );

  const gauges = Array.isArray(data.gauges) ? data.gauges : [];
  if (!gauges.length) {
    grid.innerHTML = `<div class="muted small">No Kedron Brook gauge readings available.</div>`;
    return;
  }

  grid.innerHTML = "";
  gauges.forEach((g) => {
    const sev = g.status?.code || "normal";
    const tile = document.createElement("div");
    tile.className = `creek-tile sev-${sev}`;

    if (!g.available) {
      tile.innerHTML = `
        <div class="creek-top">
          <div>
            <div class="creek-name">${g.name}</div>
            <div class="creek-sub">${g.subtitle}</div>
          </div>
          <span class="creek-badge">No Data</span>
        </div>
        <div class="muted small">Waiting for gauge telemetry from Brisbane City Council.</div>
      `;
      grid.appendChild(tile);
      return;
    }

    const th = g.thresholds || {};
    const baseM = Number(th.base_m ?? g.min_24h ?? 0);
    const minorM = Number(th.minor_m ?? 0);
    const majorM = Number(th.major_m ?? minorM + 2);
    const barSpan = Math.max(0.5, majorM - baseM);
    const fillPct = Math.max(4, Math.min(100, ((Number(g.current_m) - baseM) / barSpan) * 100));

    const headroomTxt =
      g.headroom_minor_m > 0
        ? `${Number(g.headroom_minor_m).toFixed(2)} m below Minor`
        : `${Math.abs(Number(g.headroom_minor_m)).toFixed(2)} m above Minor`;

    const ageTxt = g.age_minutes <= 1 ? "just now" : `${g.age_minutes}m ago`;

    tile.innerHTML = `
      <div class="creek-top">
        <div>
          <div class="creek-name">${g.name}</div>
          <div class="creek-sub">${g.subtitle}</div>
        </div>
        <span class="creek-badge sev-${sev}">${g.status?.label || "Normal"}</span>
      </div>

      <div class="creek-reading-row">
        <div class="creek-val">${Number(g.current_m).toFixed(2)}<small>m AHD</small></div>
        <span class="creek-trend trend-${g.trend || "steady"}">${g.trend_label || "Steady"}</span>
      </div>

      <div class="creek-spark-wrap" title="Last 24h range: ${Number(g.min_24h).toFixed(2)} m – ${Number(g.max_24h).toFixed(2)} m">
        ${buildCreekSparklineSvg(g.sparkline, minorM)}
      </div>

      <div class="creek-bar-wrap">
        <div class="creek-bar-track">
          <div class="creek-bar-fill" style="width:${fillPct.toFixed(1)}%"></div>
        </div>
        <div class="creek-bar-labels">
          <span>${headroomTxt}</span>
          <span>Minor ${Number(th.minor_m).toFixed(1)}m · Mod ${Number(th.moderate_m).toFixed(1)}m · Maj ${Number(th.major_m).toFixed(1)}m</span>
        </div>
      </div>

      <div class="creek-footer">
        <span>24h Range: <strong>${Number(g.min_24h).toFixed(2)} – ${Number(g.max_24h).toFixed(2)} m</strong></span>
        <span>Gauge reading: <strong>${g.measured_display}</strong> (${ageTxt})</span>
      </div>
    `;
    grid.appendChild(tile);
  });
}

async function fetchCreek() {
  try {
    const pageParams = new URLSearchParams(window.location.search);
    const preview = pageParams.get("preview");
    const url =
      preview === "flood" || preview === "all"
        ? `/api/creek?preview=${encodeURIComponent(preview)}`
        : "/api/creek";

    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderCreek(data);
  } catch (err) {
    console.error("Kedron Brook fetch failed:", err);
    setText("creek-updated", "Unavailable");
    const grid = document.getElementById("creek-grid");
    if (grid) {
      grid.innerHTML = `<div class="muted small">Unable to load Kedron Brook stream heights.</div>`;
    }
  }
}

function scrollToFireCard() {
  scrollToCard("card-fire");
}

function renderFire(data) {
  if (!data) return;

  latestFireData = data;
  renderFireSmoke();
  renderUnifiedWarnings();

  const today = data.today || {
    code: "none",
    label: "No Rating",
    action: "No proactive action required",
  };
  const nearbyCount = Number(data.nearby_count || 0);
  const radiusKm = Number(data.radius_km || 25);

  // 1. Compact clickable Fire Danger bar inside Forecast card
  const promptBar = document.getElementById("fire-prompt-bar");
  const promptPill = document.getElementById("fire-prompt-pill");
  const promptText = document.getElementById("fire-prompt-text");
  const promptCta = document.getElementById("fire-prompt-cta");

  if (promptBar && promptPill && promptText) {
    let barCode = today.code || "none";
    const incRank = data.highest_incident_level?.rank || 0;
    if (incRank >= 4) barCode = "catastrophic";
    else if (incRank === 3 && (today.rank || 0) < 3) barCode = "extreme";
    else if (incRank === 2 && (today.rank || 0) < 2) barCode = "high";

    promptBar.className = `fire-prompt-bar fdr-${barCode}`;
    promptPill.className = `fdr-pill fdr-${today.code || "none"}`;
    promptPill.textContent = `Fire Danger: ${today.label}`;

    if (nearbyCount > 0) {
      const noun = nearbyCount === 1 ? "incident" : "incidents";
      promptText.textContent = `${nearbyCount} active ${noun} within ${radiusKm} km · ${today.action}`;
    } else {
      promptText.textContent = `${today.action} · No active incidents within ${radiusKm} km`;
    }

    if (promptCta) {
      promptCta.textContent =
        nearbyCount > 0 ? `View ${nearbyCount} nearby ↓` : "4-day outlook & map ↓";
    }
    promptBar.hidden = false;
  }

  // 2. Full-width Fire Danger card header
  const todayBadge = document.getElementById("fire-today-badge");
  if (todayBadge) {
    todayBadge.className = `fdr-pill fdr-${today.code || "none"}`;
    todayBadge.textContent = `Today: ${today.label}`;
  }

  setText(
    "fire-updated",
    data.updated_display ? `Checked ${data.updated_display} · BOM & QFD` : "BOM & QFD"
  );

  // 3. 4-Day AFDRS Outlook tiles
  const outlookGrid = document.getElementById("fire-outlook-grid");
  if (outlookGrid) {
    outlookGrid.innerHTML = "";
    const days = Array.isArray(data.outlook) ? data.outlook : [];
    if (!days.length) {
      outlookGrid.innerHTML = `<div class="muted small">Fire Danger outlook currently unavailable.</div>`;
    } else {
      days.forEach((d, idx) => {
        const tile = document.createElement("div");
        tile.className = `fire-day-tile fdr-${d.code || "none"}${idx === 0 ? " is-today" : ""}`;

        const head = document.createElement("div");
        head.className = "fire-day-head";
        const nameEl = document.createElement("span");
        nameEl.className = "fire-day-name";
        nameEl.textContent = d.day_label;
        const dateEl = document.createElement("span");
        dateEl.className = "fire-day-date";
        dateEl.textContent = d.date_short;
        head.append(nameEl, dateEl);

        const pill = document.createElement("span");
        pill.className = `fdr-pill fdr-${d.code || "none"}`;
        pill.style.alignSelf = "flex-start";
        pill.textContent = d.label;

        const actionEl = document.createElement("div");
        actionEl.className = "fire-day-action";
        actionEl.textContent = d.action || "";

        tile.append(head, pill, actionEl);
        outlookGrid.appendChild(tile);
      });
    }
  }

  // 4. Nearby QFD Bushfire Incidents (within 25 km)
  setText("fire-incidents-heading", `Active Incidents Within ${radiusKm} km`);
  const statewide = Number(data.statewide_count || 0);
  setText(
    "fire-incidents-summary",
    nearbyCount > 0
      ? `${nearbyCount} nearby · ${statewide} statewide (QFD)`
      : `0 nearby · ${statewide} statewide (QFD)`
  );

  const list = document.getElementById("fire-incidents-list");
  if (!list) return;
  list.innerHTML = "";

  const incidents = Array.isArray(data.incidents) ? data.incidents : [];
  if (!incidents.length) {
    const clear = document.createElement("div");
    clear.className = "fire-all-clear";
    clear.textContent = `All clear — no active bushfire warnings or vegetation fire incidents reported within ${radiusKm} km of Ferny Grove.`;
    list.appendChild(clear);
    return;
  }

  incidents.forEach((inc) => {
    const lvlCode = inc.level?.code || "info";
    const row = document.createElement("div");
    row.className = `fire-incident-item lvl-${lvlCode}`;

    const top = document.createElement("div");
    top.className = "fire-inc-top";

    const badges = document.createElement("div");
    badges.className = "fire-inc-badges";

    const lvlPill = document.createElement("span");
    lvlPill.className = `qfd-lvl-pill lvl-${lvlCode}`;
    lvlPill.textContent = inc.level?.label || "Information";
    badges.appendChild(lvlPill);

    const distEl = document.createElement("span");
    distEl.className = "fire-inc-dist";
    distEl.textContent = `${Number(inc.distance_km).toFixed(1)} km ${inc.bearing || ""}`.trim();
    badges.appendChild(distEl);

    const typeEl = document.createElement("span");
    typeEl.className = "muted small";
    typeEl.textContent = inc.incident_type || "Vegetation Fire";

    top.append(badges, typeEl);

    const titleEl = document.createElement("div");
    titleEl.className = "fire-inc-title";
    titleEl.textContent = inc.title;

    row.append(top, titleEl);

    if (inc.call_to_action) {
      const ctaEl = document.createElement("div");
      ctaEl.className = "fire-inc-cta";
      ctaEl.textContent = inc.call_to_action;
      row.appendChild(ctaEl);
    }

    const meta = document.createElement("div");
    meta.className = "fire-inc-meta";
    const parts = [];
    if (inc.status) parts.push(`Status: ${inc.status}`);
    if (inc.vehicles_on_scene > 0 || inc.vehicles_enroute > 0) {
      const enroute = inc.vehicles_enroute > 0 ? `, ${inc.vehicles_enroute} en route` : "";
      parts.push(`Crews: ${inc.vehicles_on_scene} on scene${enroute}`);
    }
    if (inc.updated) parts.push(`Updated: ${inc.updated}`);
    parts.forEach((txt) => {
      const sp = document.createElement("span");
      sp.textContent = txt;
      meta.appendChild(sp);
    });
    if (parts.length) row.appendChild(meta);

    list.appendChild(row);
  });
}

async function fetchFire() {
  try {
    const pageParams = new URLSearchParams(window.location.search);
    const preview = pageParams.get("preview");
    const url =
      preview === "fire" || preview === "all"
        ? `/api/fire?preview=${encodeURIComponent(preview)}`
        : "/api/fire";

    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderFire(data);
  } catch (err) {
    console.error("Fire status fetch failed:", err);
    setText("fire-updated", "Unavailable");
    setText("fire-incidents-summary", "Unavailable");
  }
}

function setLtgTileLevel(tileId, level) {
  const tile = document.getElementById(tileId);
  if (!tile) return;
  tile.classList.remove("is-warn", "is-alert");
  if (level === "warn") tile.classList.add("is-warn");
  else if (level === "alert") tile.classList.add("is-alert");
}

function renderLightningChart(points, thresholds) {
  const canvas = document.getElementById("lightning-chart");
  if (!canvas || typeof Chart === "undefined") return;

  if (lightningChart) {
    lightningChart.destroy();
    lightningChart = null;
  }

  const overheadKm = Number(thresholds?.overhead_km || 10);
  const nearLimitKm = 20;
  const maxDist = points.reduce((acc, p) => Math.max(acc, Number(p.dist_km || 0)), 0);
  const yMax = Math.max(40, Math.ceil((maxDist + 4) / 5) * 5);

  const scatterData = points.map((p) => ({
    x: -Number(p.age_min || 0),
    y: Number(p.dist_km || 0),
    count: Number(p.count || 1),
    timeLabel: p.time_label || "",
  }));

  const zoneBandsPlugin = {
    id: "ltgZoneBands",
    beforeDraw(chart) {
      const { ctx, chartArea, scales } = chart;
      if (!chartArea || !scales?.y) return;
      const { left, right, top, bottom } = chartArea;
      const yScale = scales.y;

      const y0 = yScale.getPixelForValue(0);
      const yOverhead = yScale.getPixelForValue(overheadKm);
      const yNear = yScale.getPixelForValue(nearLimitKm);

      ctx.save();
      // 0 - 10 km Overhead zone
      ctx.fillStyle = "rgba(239, 68, 68, 0.11)";
      ctx.fillRect(left, yOverhead, right - left, Math.max(0, y0 - yOverhead));

      // 10 - 20 km Near zone
      ctx.fillStyle = "rgba(249, 115, 22, 0.08)";
      ctx.fillRect(left, yNear, right - left, Math.max(0, yOverhead - yNear));

      // 20+ km Distant zone
      ctx.fillStyle = "rgba(250, 204, 21, 0.035)";
      ctx.fillRect(left, top, right - left, Math.max(0, yNear - top));

      // Dashed threshold dividers at 10 km and 20 km
      ctx.setLineDash([5, 5]);
      ctx.lineWidth = 1;

      ctx.strokeStyle = "rgba(248, 113, 113, 0.45)";
      ctx.beginPath();
      ctx.moveTo(left, yOverhead);
      ctx.lineTo(right, yOverhead);
      ctx.stroke();

      ctx.strokeStyle = "rgba(251, 146, 60, 0.35)";
      ctx.beginPath();
      ctx.moveTo(left, yNear);
      ctx.lineTo(right, yNear);
      ctx.stroke();

      ctx.restore();
    },
  };

  lightningChart = new Chart(canvas.getContext("2d"), {
    type: "scatter",
    data: {
      datasets: [
        {
          label: "Lightning Strikes",
          data: scatterData,
          pointRadius: (ctx) => {
            const cnt = ctx.raw?.count || 1;
            return Math.min(13, Math.max(5, 4 + Math.sqrt(cnt) * 2.1));
          },
          pointHoverRadius: (ctx) => {
            const cnt = ctx.raw?.count || 1;
            return Math.min(15, Math.max(7, 6 + Math.sqrt(cnt) * 2.1));
          },
          pointBackgroundColor: (ctx) => {
            const d = ctx.raw?.y ?? 40;
            if (d <= overheadKm) return "rgba(248, 113, 113, 0.85)";
            if (d <= nearLimitKm) return "rgba(251, 146, 60, 0.85)";
            return "rgba(250, 204, 21, 0.82)";
          },
          pointBorderColor: (ctx) => {
            const d = ctx.raw?.y ?? 40;
            if (d <= overheadKm) return "#fecaca";
            if (d <= nearLimitKm) return "#ffedd5";
            return "#fef9c3";
          },
          pointBorderWidth: 1.5,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: "rgba(15, 23, 42, 0.94)",
          borderColor: "rgba(148, 163, 184, 0.35)",
          borderWidth: 1,
          titleColor: "#f8fafc",
          bodyColor: "#cbd5e1",
          callbacks: {
            label(ctx) {
              const raw = ctx.raw || {};
              const cnt = raw.count || 1;
              const noun = cnt === 1 ? "strike" : "strikes";
              return `${raw.timeLabel} · ${Number(raw.y).toFixed(1)} km (${cnt} ${noun})`;
            },
          },
        },
      },
      scales: {
        x: {
          type: "linear",
          min: -180,
          max: 0,
          ticks: {
            stepSize: 30,
            color: "#94a3b8",
            font: { size: 11 },
            callback(val) {
              if (val === 0) return "Now";
              if (val % 60 === 0) return `${val / 60}h`;
              return `${val}m`;
            },
          },
          grid: {
            color: "rgba(148, 163, 184, 0.12)",
          },
        },
        y: {
          min: 0,
          max: yMax,
          ticks: {
            stepSize: 10,
            color: "#94a3b8",
            font: { size: 11 },
            callback: (val) => `${val} km`,
          },
          grid: {
            color: "rgba(148, 163, 184, 0.12)",
          },
        },
      },
    },
    plugins: [zoneBandsPlugin],
  });
}

function renderLightning(data) {
  if (!data) return;

  latestLightningData = data;
  renderUnifiedWarnings();

  const phase = data.phase || "quiet";
  const card = document.getElementById("card-lightning");
  if (card) {
    card.classList.remove(
      "phase-quiet",
      "phase-clearing",
      "phase-distant",
      "phase-approaching",
      "phase-overhead"
    );
    card.classList.add(`phase-${phase}`);
  }

  // Header pills
  const phasePill = document.getElementById("lightning-phase-pill");
  if (phasePill) {
    phasePill.className = `ltg-phase-pill phase-${phase}`;
    phasePill.textContent = data.phase_label || "Quiet";
  }

  const trendPill = document.getElementById("lightning-trend-pill");
  if (trendPill) {
    if (data.movement_label) {
      trendPill.className = `ltg-trend-pill trend-${data.movement || "none"}`;
      trendPill.textContent = data.movement_label;
      trendPill.hidden = false;
    } else {
      trendPill.hidden = true;
    }
  }

  const clearPill = document.getElementById("lightning-clear-pill");
  if (clearPill) {
    const remMin = Number(data.all_clear_remaining_min || 0);
    if (remMin > 0) {
      clearPill.textContent = data.all_clear_at
        ? `All-Clear in ${remMin}m (${data.all_clear_at})`
        : `All-Clear in ${remMin}m`;
      clearPill.hidden = false;
    } else {
      clearPill.hidden = true;
    }
  }

  setText(
    "lightning-updated",
    data.updated_display ? `Checked ${data.updated_display} · WeeWX` : "WeeWX"
  );
  setText("lightning-guidance", data.guidance || "");

  // 1. Closest Strike (30m)
  const overheadKm = Number(data.thresholds?.overhead_km || 10);
  const nearKm = Number(data.thresholds?.near_km || 25);

  if (data.closest_30m_km !== null && data.closest_30m_km !== undefined) {
    const cKm = Number(data.closest_30m_km);
    const cAge = Number(data.closest_30m_age_min ?? 0);
    setText("ltg-closest-val", `${cKm.toFixed(1)} km`);
    setText(
      "ltg-closest-sub",
      `${cAge <= 1 ? "Just now" : `${cAge}m ago`}${
        data.closest_30m_time ? ` · ${data.closest_30m_time}` : ""
      }`
    );
    setLtgTileLevel(
      "ltg-tile-closest",
      cKm <= overheadKm ? "alert" : cKm <= nearKm ? "warn" : ""
    );
  } else {
    setText("ltg-closest-val", "--");
    if (data.last_strike_km !== null && data.last_strike_km !== undefined) {
      setText(
        "ltg-closest-sub",
        `Last: ${Number(data.last_strike_km).toFixed(1)} km · ${data.last_strike_time || ""}`
      );
    } else {
      setText("ltg-closest-sub", "No recent strikes");
    }
    setLtgTileLevel("ltg-tile-closest", "");
  }

  // 2. Strike Activity
  const s15 = Number(data.strikes_15m || 0);
  const s1h = Number(data.strikes_1h || 0);
  const sToday = Number(data.strikes_today || 0);

  if (s15 > 0) {
    setText("ltg-activity-val", `${s15} / 15m`);
    setText("ltg-activity-sub", `${s1h} in 1h · ${sToday} today`);
    setLtgTileLevel("ltg-tile-activity", s15 >= 15 ? "alert" : s15 >= 3 ? "warn" : "");
  } else if (s1h > 0) {
    setText("ltg-activity-val", `${s1h} / 1h`);
    setText("ltg-activity-sub", `0 in 15m · ${sToday} today`);
    setLtgTileLevel("ltg-tile-activity", "warn");
  } else {
    setText("ltg-activity-val", "0");
    setText(
      "ltg-activity-sub",
      `Today: ${sToday} ${sToday === 1 ? "strike" : "strikes"}`
    );
    setLtgTileLevel("ltg-tile-activity", "");
  }

  // 3. 15-Min Pressure Delta
  if (data.barometer_delta_15m !== null && data.barometer_delta_15m !== undefined) {
    const d15 = Number(data.barometer_delta_15m);
    const sign = d15 > 0 ? "+" : "";
    setText("ltg-barom-val", `${sign}${d15.toFixed(1)} hPa`);
    const hpaTxt =
      data.barometer_hpa !== null && data.barometer_hpa !== undefined
        ? ` · ${Number(data.barometer_hpa).toFixed(1)} hPa`
        : "";
    setText("ltg-barom-sub", `${data.pressure_cue || "Steady"}${hpaTxt}`);
    setLtgTileLevel(
      "ltg-tile-barom",
      d15 <= -1.5 || data.pressure_cue === "Rapid Drop"
        ? "alert"
        : d15 <= -0.6
        ? "warn"
        : ""
    );
  } else {
    setText("ltg-barom-val", "--");
    setText("ltg-barom-sub", "Waiting for pressure history");
    setLtgTileLevel("ltg-tile-barom", "");
  }

  // 4. Peak Gust (15m)
  if (data.peak_gust_15m_kmh !== null && data.peak_gust_15m_kmh !== undefined) {
    const gust = Number(data.peak_gust_15m_kmh);
    setText("ltg-gust-val", `${gust.toFixed(1)} km/h`);
    const tag =
      gust >= 60 ? "Severe outflow" : gust >= 40 ? "Storm outflow" : "Peak gust";
    setText(
      "ltg-gust-sub",
      data.peak_gust_15m_time ? `${tag} · ${data.peak_gust_15m_time}` : tag
    );
    setLtgTileLevel(
      "ltg-tile-gust",
      gust >= 60 ? "alert" : gust >= 40 ? "warn" : ""
    );
  } else {
    setText("ltg-gust-val", "--");
    setText("ltg-gust-sub", "No gust reading");
    setLtgTileLevel("ltg-tile-gust", "");
  }

  // Quiet bar vs 3-Hour Proximity Scatter Chart
  const points = Array.isArray(data.points) ? data.points : [];
  const quietBar = document.getElementById("lightning-quiet-bar");
  const chartWrap = document.getElementById("lightning-chart-wrap");

  if (points.length > 0) {
    if (quietBar) quietBar.hidden = true;
    if (chartWrap) chartWrap.hidden = false;
    renderLightningChart(points, data.thresholds);
  } else {
    if (chartWrap) chartWrap.hidden = true;
    if (lightningChart) {
      lightningChart.destroy();
      lightningChart = null;
    }
    if (quietBar) {
      const lastNote =
        data.last_strike_km !== null && data.last_strike_km !== undefined && data.last_strike_time
          ? ` Last recorded strike: ${Number(data.last_strike_km).toFixed(1)} km (${data.last_strike_time}).`
          : "";
      setText(
        "lightning-quiet-text",
        `Quiet skies — no lightning strikes detected in the past 3 hours.${lastNote}`
      );
      quietBar.hidden = false;
    }
  }
}

async function fetchLightning() {
  try {
    const pageParams = new URLSearchParams(window.location.search);
    const preview = pageParams.get("preview");
    const url =
      preview === "lightning" || preview === "all"
        ? `/api/lightning?preview=${encodeURIComponent(preview)}`
        : "/api/lightning";

    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderLightning(data);
  } catch (err) {
    console.error("Lightning proximity fetch failed:", err);
    setText("lightning-updated", "Unavailable");
  }
}

let pressureTrackerChart = null;

function formatSignedHpa(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "--";
  const n = Math.abs(Number(val)) < 0.05 ? 0 : Number(val);
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(1)} hPa`;
}

const pressureAnnotationsPlugin = {
  id: "pressureAnnotations",
  afterDatasetsDraw(chart, _args, opts) {
    const events = Array.isArray(opts?.events) ? opts.events : [];
    const { ctx, chartArea, scales } = chart;
    const xScale = scales?.x;
    const yScale = scales?.y;
    if (!chartArea || !xScale || !yScale) return;

    const { left, right, top, bottom } = chartArea;
    ctx.save();

    // Subtle 1013.2 hPa standard-atmosphere reference line when in range
    const stdY = yScale.getPixelForValue(1013.2);
    if (Number.isFinite(stdY) && stdY >= top + 6 && stdY <= bottom - 6) {
      ctx.beginPath();
      ctx.setLineDash([4, 4]);
      ctx.lineWidth = 1;
      ctx.strokeStyle = "rgba(148, 163, 184, 0.28)";
      ctx.moveTo(left, stdY);
      ctx.lineTo(right, stdY);
      ctx.stroke();

      ctx.setLineDash([]);
      ctx.font = "600 10px system-ui, -apple-system, sans-serif";
      ctx.fillStyle = "rgba(148, 163, 184, 0.7)";
      ctx.textAlign = "right";
      ctx.textBaseline = "bottom";
      ctx.fillText("1013 hPa", right - 6, stdY - 3);
    }

    // Ridge (H) and Trough (L) callout markers
    events.forEach((ev) => {
      const x = xScale.getPixelForValue(ev.index);
      const y = yScale.getPixelForValue(ev.hpa);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      if (x < left - 2 || x > right + 2) return;

      const isRidge = ev.type === "ridge";
      const accent = isRidge ? "#34d399" : "#fb923c";
      const fillBg = isRidge ? "rgba(16, 185, 129, 0.22)" : "rgba(249, 115, 22, 0.24)";
      const textCol = isRidge ? "#a7f3d0" : "#fed7aa";

      // Vertical stem to the curve point
      const offset = isRidge ? -26 : 26;
      const badgeY = Math.max(top + 14, Math.min(bottom - 14, y + offset));

      ctx.beginPath();
      ctx.setLineDash([3, 3]);
      ctx.lineWidth = 1.2;
      ctx.strokeStyle = accent;
      ctx.moveTo(x, y);
      ctx.lineTo(x, badgeY + (isRidge ? 10 : -10));
      ctx.stroke();
      ctx.setLineDash([]);

      // Point dot on pressure line
      ctx.beginPath();
      ctx.arc(x, y, 4.2, 0, Math.PI * 2);
      ctx.fillStyle = "#0f172a";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = accent;
      ctx.stroke();

      // Compact callout pill: "H 1021.6" or "L 1007.3"
      const pillText = `${ev.code} ${Number(ev.hpa).toFixed(1)}`;
      ctx.font = "700 11px system-ui, -apple-system, sans-serif";
      const textW = ctx.measureText(pillText).width;
      const pillW = textW + 14;
      const pillH = 20;
      const pillX = Math.max(left + 4, Math.min(right - pillW - 4, x - pillW / 2));
      const pillY = badgeY - pillH / 2;

      ctx.fillStyle = "rgba(15, 23, 42, 0.92)";
      ctx.beginPath();
      if (typeof ctx.roundRect === "function") {
        ctx.roundRect(pillX, pillY, pillW, pillH, 999);
      } else {
        ctx.rect(pillX, pillY, pillW, pillH);
      }
      ctx.fill();

      ctx.fillStyle = fillBg;
      ctx.fill();
      ctx.lineWidth = 1.2;
      ctx.strokeStyle = accent;
      ctx.stroke();

      ctx.fillStyle = textCol;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(pillText, pillX + pillW / 2, pillY + pillH / 2 + 0.5);
    });

    ctx.restore();
  },
};

function renderPressureTrackerChart(data) {
  const canvas = document.getElementById("pressure-tracker-chart");
  if (!canvas || typeof Chart === "undefined") return;

  const series = data.series || {};
  const labels = series.labels || [];
  const rawHpa = series.hpa || [];
  const smoothHpa = series.smooth_hpa || [];
  const rainMm = series.rain_mm || [];
  const events = Array.isArray(data.events) ? data.events : [];

  if (pressureTrackerChart) {
    pressureTrackerChart.destroy();
    pressureTrackerChart = null;
  }

  const validHpa = rawHpa.filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
  const minVal = validHpa.length ? Math.min(...validHpa) : 1005;
  const maxVal = validHpa.length ? Math.max(...validHpa) : 1025;
  const yMin = Math.floor(minVal - 2.5);
  const yMax = Math.ceil(maxVal + 2.5);

  const maxRain = rainMm.reduce((acc, v) => Math.max(acc, Number(v || 0)), 0);
  const rainAxisMax = Math.max(10, Math.ceil(maxRain * 3.2));

  pressureTrackerChart = new Chart(canvas.getContext("2d"), {
    type: "bar",
    plugins: [pressureAnnotationsPlugin],
    data: {
      labels,
      datasets: [
        {
          type: "bar",
          label: "Hourly Rain (mm)",
          data: rainMm.map((v) => (v && v > 0 ? v : null)),
          yAxisID: "yRain",
          backgroundColor: "rgba(96, 165, 250, 0.34)",
          borderColor: "rgba(96, 165, 250, 0.65)",
          borderWidth: 1,
          borderRadius: 2,
          barPercentage: 0.9,
          categoryPercentage: 0.9,
          order: 3,
        },
        {
          type: "line",
          label: "Hourly Pressure (hPa)",
          data: rawHpa,
          yAxisID: "y",
          borderColor: "#38bdf8",
          backgroundColor: "rgba(56, 189, 248, 0.10)",
          borderWidth: 1.8,
          tension: 0.25,
          fill: true,
          spanGaps: true,
          pointRadius: 0,
          pointHoverRadius: 4,
          order: 2,
        },
        {
          type: "line",
          label: "13h Tide-Filtered Trend (hPa)",
          data: smoothHpa,
          yAxisID: "y",
          borderColor: "rgba(248, 250, 252, 0.86)",
          backgroundColor: "transparent",
          borderWidth: 2,
          borderDash: [6, 4],
          tension: 0.35,
          fill: false,
          spanGaps: true,
          pointRadius: 0,
          pointHoverRadius: 4,
          order: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        pressureAnnotations: { events },
        tooltip: {
          backgroundColor: "rgba(15, 23, 42, 0.94)",
          borderColor: "rgba(148, 163, 184, 0.3)",
          borderWidth: 1,
          titleColor: "#f8fafc",
          bodyColor: "#e2e8f0",
          padding: 10,
          callbacks: {
            label(ctx) {
              const v = ctx.parsed.y;
              if (v === null || v === undefined) return null;
              if (ctx.dataset.yAxisID === "yRain") {
                return `Hourly Rain: ${Number(v).toFixed(1)} mm`;
              }
              return `${ctx.dataset.label}: ${Number(v).toFixed(1)} hPa`;
            },
          },
        },
      },
      scales: {
        x: {
          ticks: {
            color: "#94a3b8",
            autoSkip: true,
            maxTicksLimit: 8,
            maxRotation: 0,
            font: { size: 11 },
          },
          grid: { color: "rgba(148, 163, 184, 0.08)" },
        },
        y: {
          position: "left",
          min: yMin,
          max: yMax,
          ticks: {
            color: "#94a3b8",
            font: { size: 11 },
            callback: (val) => `${val}`,
          },
          grid: { color: "rgba(148, 163, 184, 0.1)" },
        },
        yRain: {
          position: "right",
          display: false,
          beginAtZero: true,
          max: rainAxisMax,
          grid: { drawOnChartArea: false },
        },
      },
    },
  });
}

function renderPressureTracker(data) {
  const card = document.getElementById("card-pressure-tracker");
  if (!card || !data) return;

  const regime = data.regime || { code: "neutral", label: "Settled", detail: "" };
  const regimeCode = regime.code || "neutral";

  card.classList.remove("regime-neutral", "regime-good", "regime-fair", "regime-warn", "regime-storm");
  card.classList.add(`regime-${regimeCode}`);

  const pill = document.getElementById("pressure-regime-pill");
  if (pill) {
    pill.textContent = regime.label || "--";
    pill.className = `pressure-regime-pill regime-${regimeCode}`;
  }

  setText(
    "pressure-updated",
    data.updated_display ? `Updated ${data.updated_display} · WeeWX` : "WeeWX"
  );
  setText("pressure-regime-detail", regime.detail || "");

  // 1. Current Barometer + 3h delta
  setText(
    "pres-now-val",
    data.current_hpa !== null && data.current_hpa !== undefined
      ? `${Number(data.current_hpa).toFixed(1)} hPa`
      : "--"
  );
  setText("pres-now-sub", `3h change: ${formatSignedHpa(data.delta_3h)}`);

  // 2. 24-Hour Synoptic Change
  const d24 = data.delta_24h;
  const tile24 = document.getElementById("pres-tile-24h");
  if (tile24) {
    tile24.classList.remove("is-rise", "is-drop", "is-steep-drop");
    if (d24 !== null && d24 !== undefined) {
      if (Number(d24) <= -4.0) tile24.classList.add("is-steep-drop");
      else if (Number(d24) <= -2.0) tile24.classList.add("is-drop");
      else if (Number(d24) >= 2.0) tile24.classList.add("is-rise");
    }
  }
  setText("pres-24h-val", formatSignedHpa(d24));
  setText(
    "pres-24h-sub",
    data.range_hpa !== null && data.range_hpa !== undefined
      ? `7d span: ${Number(data.range_hpa).toFixed(1)} hPa`
      : "Tide-free synoptic shift"
  );

  // 3. 7-Day High & Low
  if (data.max_7d) {
    setText("pres-max-val", `${Number(data.max_7d.hpa).toFixed(1)} hPa`);
    setText("pres-max-sub", data.max_7d.time || "--");
  } else {
    setText("pres-max-val", "--");
    setText("pres-max-sub", "--");
  }

  if (data.min_7d) {
    setText("pres-min-val", `${Number(data.min_7d.hpa).toFixed(1)} hPa`);
    setText("pres-min-sub", data.min_7d.time || "--");
  } else {
    setText("pres-min-val", "--");
    setText("pres-min-sub", "--");
  }

  // 4. Detected Ridges & Troughs list
  const evWrap = document.getElementById("pressure-events-wrap");
  const evList = document.getElementById("pressure-events-list");
  const events = Array.isArray(data.events) ? data.events : [];

  if (evWrap && evList) {
    evList.innerHTML = "";
    if (!events.length) {
      evWrap.hidden = true;
    } else {
      events.forEach((ev) => {
        const chip = document.createElement("div");
        chip.className = `pressure-event-chip is-${ev.type}`;

        const badge = document.createElement("span");
        badge.className = `pres-ev-badge is-${ev.type}`;
        badge.textContent = ev.code;

        const body = document.createElement("div");
        body.className = "pres-ev-body";

        const top = document.createElement("strong");
        top.textContent = `${ev.label} · ${Number(ev.hpa).toFixed(1)} hPa`;

        const sub = document.createElement("span");
        sub.textContent = ev.full_time || ev.short_time || "";

        body.append(top, sub);
        chip.append(badge, body);
        evList.appendChild(chip);
      });
      evWrap.hidden = false;
    }
  }

  renderPressureTrackerChart(data);
}

async function fetchPressureTracker() {
  try {
    const res = await fetch("/api/pressure/tracker", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderPressureTracker(data);
  } catch (err) {
    console.error("Pressure tracker fetch failed:", err);
    setText("pressure-updated", "Unavailable");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const page = getCurrentPage();
  applyPreviewToLinks();
  highlightHashTarget();

  if (page === "live") {
    document.getElementById("btn-refresh-cam")?.addEventListener("click", refreshCam);
    initMediaLightbox();

    fetchWeather();
    refreshCam();
    fetchHazardsSummary();

    setInterval(fetchWeather, 60 * 1000);
    setInterval(refreshCam, 5 * 60 * 1000);
    setInterval(updateSunCountdown, 30 * 1000);
    setInterval(fetchHazardsSummary, 2 * 60 * 1000);
    return;
  }

  if (page === "forecast") {
    document.getElementById("fire-prompt-bar")?.addEventListener("click", scrollToFireCard);

    document.querySelectorAll(".range-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextRange = btn.dataset.range;
        if (!nextRange || nextRange === activeRange) return;

        activeRange = nextRange;
        document.querySelectorAll(".range-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        setText("chart-title", nextRange === "7d" ? "7-Day Trends" : "24-Hour Trends");
        fetchHistory(activeRange);
      });
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMetric = btn.dataset.metric;
        if (!nextMetric || !METRIC_CONFIG[nextMetric]) return;

        activeMetric = nextMetric;
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        renderChart(activeMetric);
      });
    });

    document.querySelectorAll(".forecast-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextView = btn.dataset.view;
        if (!nextView || nextView === activeForecastView) return;

        activeForecastView = nextView;
        document.querySelectorAll(".forecast-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        renderForecast();
      });
    });

    fetchHeaderWeather();
    fetchHazardsSummary();
    fetchForecast();
    fetchHistory(activeRange, true);
    fetchPressureTracker();
    fetchCapitals();

    setInterval(fetchHeaderWeather, 60 * 1000);
    setInterval(fetchHazardsSummary, 2 * 60 * 1000);
    setInterval(fetchForecast, 30 * 60 * 1000);
    setInterval(() => fetchHistory(activeRange, true), HISTORY_TTL_MS);
    setInterval(fetchPressureTracker, 5 * 60 * 1000);
    setInterval(fetchCapitals, 15 * 60 * 1000);
    return;
  }

  if (page === "storms") {
    document.getElementById("btn-creek-cams")?.addEventListener("click", () => openCorridorCamsLightbox());
    initMediaLightbox();

    document.querySelectorAll(".radar-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextLayer = btn.dataset.layer;
        if (!nextLayer || nextLayer === activeRadarLayer) return;

        document.querySelectorAll(".radar-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        loadRadarLayer(nextLayer);
      });
    });

    document.getElementById("btn-reset-radar")?.addEventListener("click", () => {
      loadRadarLayer(activeRadarLayer, true);
    });

    fetchHeaderWeather();
    fetchWarnings();
    fetchLightning();
    fetchCreek();
    fetchStormEvent();
    fetchFire();

    setInterval(fetchHeaderWeather, 60 * 1000);
    setInterval(fetchWarnings, 10 * 60 * 1000);
    setInterval(fetchLightning, 60 * 1000);
    setInterval(fetchCreek, 10 * 60 * 1000);
    setInterval(fetchStormEvent, 60 * 1000);
    setInterval(fetchFire, 10 * 60 * 1000);
    return;
  }

  if (page === "climate") {
    document.querySelectorAll(".period-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextPeriod = btn.dataset.period;
        if (!nextPeriod || nextPeriod === activeRecordsPeriod) return;

        activeRecordsPeriod = nextPeriod;
        document.querySelectorAll(".period-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        setText("records-title", RECORDS_TITLES[nextPeriod] || "Station Records");
        fetchRecords(activeRecordsPeriod);
      });
    });

    document.querySelectorAll(".matrix-metric-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMetric = btn.dataset.metric;
        if (!nextMetric || nextMetric === activeMatrixMetric) return;

        activeMatrixMetric = nextMetric;
        document.querySelectorAll(".matrix-metric-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        renderClimateMatrix();
      });
    });

    fetchHeaderWeather();
    fetchHazardsSummary();
    fetchRainfall();
    fetchStormEvent();
    fetchClimateMatrix();
    fetchRecords(activeRecordsPeriod, true);
    fetchOnThisDay();

    setInterval(fetchHeaderWeather, 60 * 1000);
    setInterval(fetchHazardsSummary, 2 * 60 * 1000);
    setInterval(fetchRainfall, 10 * 60 * 1000);
    setInterval(fetchStormEvent, 60 * 1000);
    setInterval(fetchClimateMatrix, 15 * 60 * 1000);
    setInterval(() => fetchRecords(activeRecordsPeriod, true), 15 * 60 * 1000);
    setInterval(fetchOnThisDay, 10 * 60 * 1000);
    return;
  }

  if (page === "station") {
    if (typeof initMediaLightbox === "function") {
      const overlay = document.getElementById("media-lightbox");
      if (overlay && overlay.dataset.lbBound !== "1") {
        overlay.dataset.lbBound = "1";
        initMediaLightbox();
      }
    }

    document.querySelectorAll("[data-station-lightbox]").forEach((trigger) => {
      trigger.addEventListener("click", () => {
        const img = trigger.matches("img") ? trigger : trigger.querySelector("img");
        if (img) openImageLightbox(img);
      });
    });

    fetchHeaderWeather();
    fetchHazardsSummary();

    setInterval(fetchHeaderWeather, 60 * 1000);
    setInterval(fetchHazardsSummary, 2 * 60 * 1000);
    return;
  }

  if (page === "weather-log") {
    fetchHeaderWeather();
    fetchHazardsSummary();

    setInterval(fetchHeaderWeather, 60 * 1000);
    setInterval(fetchHazardsSummary, 2 * 60 * 1000);
  }
});