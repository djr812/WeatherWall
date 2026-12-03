(() => {
  const TZ = "Australia/Brisbane";
  const LOCATION = "Ferny Grove, Brisbane";

  // Redirect cleanly to /home/login if any background /api/home poll returns 401
  if (typeof window.fetch === "function" && !window.__homeAuthFetchWrapped) {
    window.__homeAuthFetchWrapped = true;
    const origFetch = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const res = await origFetch(...args);
      if (res.status === 401) {
        const reqUrl = typeof args[0] === "string" ? args[0] : (args[0] && args[0].url) || "";
        if (reqUrl.includes("/api/home")) {
          const nextPath = `${window.location.pathname}${window.location.search}`;
          window.location.replace(`/home/login?next=${encodeURIComponent(nextPath)}&reason=expired`);
        }
      }
      return res;
    };
  }

  const hour24Fmt = new Intl.DateTimeFormat("en-AU", {
    timeZone: TZ,
    hour: "2-digit",
    hourCycle: "h23",
  });

  const time12Fmt = new Intl.DateTimeFormat("en-AU", {
    timeZone: TZ,
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  });

  function getGreetingPrefix(hour24) {
    if (hour24 < 12) return "Good Morning";
    if (hour24 < 18) return "Good Afternoon";
    return "Good Evening";
  }

  function formatBrisbaneTime(date) {
    const parts = time12Fmt.formatToParts(date);
    const hour = parts.find((p) => p.type === "hour")?.value || "";
    const minute = parts.find((p) => p.type === "minute")?.value || "";
    const period = (parts.find((p) => p.type === "dayPeriod")?.value || "").toUpperCase();
    return `${hour}:${minute} ${period}`.trim();
  }

  function renderGreeting() {
    const bar = document.getElementById("home-greeting");
    const target = document.getElementById("home-greeting-text");
    if (!bar || !target) return;

    const user = (bar.dataset.user || "").trim();
    const now = new Date();
    const hour24 = Number.parseInt(hour24Fmt.format(now), 10);
    const prefix = getGreetingPrefix(Number.isNaN(hour24) ? now.getHours() : hour24);
    const timeStr = formatBrisbaneTime(now);

    const frag = document.createDocumentFragment();
    frag.append(document.createTextNode(prefix));
    if (user) {
      frag.append(document.createTextNode(", "));
      const userEl = document.createElement("strong");
      userEl.textContent = user;
      frag.append(userEl);
    }
    frag.append(document.createTextNode(". It is currently "));
    const timeEl = document.createElement("strong");
    timeEl.textContent = timeStr;
    frag.append(timeEl);
    frag.append(document.createTextNode(` in ${LOCATION}.`));

    target.replaceChildren(frag);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", renderGreeting, { once: true });
  } else {
    renderGreeting();
  }

  window.setInterval(renderGreeting, 15000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) renderGreeting();
  });
})();