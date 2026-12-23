/* Boot, filters, KPIs, live refresh and URL state. */
window.Worklog = window.Worklog || {};

(function (W) {
  const POLL_MS = 10000;
  const FILTERS = [
    ["campaign", "Campaign"],
    ["modelFamily", "Model group"],
    ["task", "Task"],
    ["family", "Benchmark"],
    ["language", "Language"],
  ];
  const GROUP_ORDER = ["baseline", "melt", "smurf", "other"];
  const TASK_LABELS = { asr: "ASR", st: "ST", audio_mcq: "QA" };
  // `/test` serves the same shell; the path, not a server flag, says which split.
  const SPLIT = location.pathname === "/test" ? "test" : "validation";

  let snapshot = null;
  let lastRefresh = null;
  let loadSequence = 0;
  const state = {
    metric: {},
    excluded: W.DEFAULT_EXCLUDED_LANGUAGES.slice(),
    excludedModels: [],
    directionFamily: "",
    directionLanguage: "",
  };

  function readHash() {
    const params = new URLSearchParams(location.hash.replace(/^#/, ""));
    for (const [key] of FILTERS) state[key] = params.get(key) || "";
    state.heatmap = params.get("heatmap") || "";
    state.directionFamily = params.get("dirFamily") || "";
    state.directionLanguage = params.get("dirLang") || "";
    state.metric = {};
    state.common = {};
    state.excluded = params.has("excluded")
      ? params.get("excluded").split(",").filter(Boolean)
      : W.DEFAULT_EXCLUDED_LANGUAGES.slice();
    state.excludedModels = params.has("excludedModels")
      ? params.get("excludedModels").split(",").filter(Boolean)
      : [];
    for (const [key, value] of params.entries()) {
      if (key.startsWith("metric-") && value) state.metric[key.slice("metric-".length)] = value;
      if (key.startsWith("common-") && value === "1") state.common[key.slice("common-".length)] = true;
    }
    state.showAllCheckpoints = params.get("showAll") === "1";
  }

  function writeHash() {
    const params = new URLSearchParams();
    for (const [key] of FILTERS) if (state[key]) params.set(key, state[key]);
    for (const [task, name] of Object.entries(state.metric || {})) {
      if (name) params.set(`metric-${task}`, name);
    }
    for (const [task, on] of Object.entries(state.common || {})) {
      if (on) params.set(`common-${task}`, "1");
    }
    params.set("excluded", W.excludedLanguages(state).join(","));
    if (W.excludedModels(state).length) params.set("excludedModels", W.excludedModels(state).join(","));
    if (state.showAllCheckpoints) params.set("showAll", "1");
    if (state.heatmap) params.set("heatmap", state.heatmap);
    if (state.directionFamily) params.set("dirFamily", state.directionFamily);
    if (state.directionLanguage) params.set("dirLang", state.directionLanguage);
    const hash = params.toString();
    history.replaceState(null, "", hash ? `#${hash}` : location.pathname + location.search);
  }

  function option(value, label, selected) {
    return `<option value="${W.escape(value)}"${value === selected ? " selected" : ""}>${W.escape(label)}</option>`;
  }

  function choices(key) {
    if (!snapshot) return [];
    if (key === "campaign") return snapshot.filters.campaigns;
    if (key === "modelFamily") {
      const present = new Set(Object.values(snapshot.model_families));
      return GROUP_ORDER.filter((kind) => present.has(kind)).map((kind) => [kind, W.familyLabel(kind)]);
    }
    if (key === "task") return Object.keys(snapshot.matrix).map((task) => [task, TASK_LABELS[task] || task]);
    if (key === "family") return snapshot.filters.families;
    if (key === "language") return snapshot.filters.languages;
    if (key === "model") return snapshot.filters.models;
    return [];
  }

  function buildFilters() {
    const box = document.getElementById("filters");
    box.innerHTML = "";
    for (const [key, label] of FILTERS) {
      const values = choices(key).map((item) => (Array.isArray(item) ? item : [item, item]));
      if (!values.length) continue;
      const field = document.createElement("div");
      field.className = "field";
      const id = `filter-${key}`;
      field.innerHTML = `<label for="${id}">${label}</label>
        <select id="${id}">${option("", key === "family" ? "Auto" : "All", state[key])}${values
          .map(([value, text]) => option(value, text, state[key]))
          .join("")}</select>`;
      field.querySelector("select").addEventListener("change", async (event) => {
        state[key] = event.target.value;
        if (key === "task") state.family = "";
        writeHash();
        if (key === "campaign") {
          try {
            await load();
          } catch (error) {
            document.getElementById("statusline").textContent = `refresh failed: ${error.message}`;
          }
          return;
        }
        renderAll();
      });
      box.appendChild(field);
    }
    const languages = choices("language");
    if (languages.length) {
      const excluded = new Set(W.excludedLanguages(state));
      const field = document.createElement("div");
      field.className = "field";
      const label = document.createElement("span");
      label.className = "field-label";
      label.textContent = "Languages";
      field.appendChild(label);
      const details = document.createElement("details");
      details.id = "language-menu";
      details.className = "lineage-menu language-menu";
      const summary = document.createElement("summary");
      summary.id = "language-summary";
      const options = document.createElement("div");
      options.id = "language-toggles";
      options.className = "lineage-options language-options";
      options.setAttribute("aria-label", "Visible languages");
      let checked = 0;
      for (const lang of languages) {
        const toggle = document.createElement("label");
        toggle.className = "check language-toggle";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.className = "language-toggle";
        input.id = `language-toggle-${lang}`;
        input.value = lang;
        input.dataset.lang = lang;
        input.checked = !excluded.has(lang);
        if (input.checked) checked += 1;
        input.addEventListener("change", () => {
          const hidden = new Set(W.excludedLanguages(state));
          if (input.checked) hidden.delete(lang);
          else hidden.add(lang);
          state.excluded = [...hidden].sort();
          summary.textContent = `Languages (${options.querySelectorAll("input:checked").length}/${languages.length})`;
          writeHash();
          renderResults();
        });
        toggle.appendChild(input);
        toggle.appendChild(document.createTextNode(` ${lang}`));
        options.appendChild(toggle);
      }
      summary.textContent = `Languages (${checked}/${languages.length})`;
      details.appendChild(summary);
      details.appendChild(options);
      field.appendChild(details);
      box.appendChild(field);
    }
    const models = choices("model");
    if (models.length) {
      const excluded = new Set(W.excludedModels(state));
      const field = document.createElement("div");
      field.className = "field";
      const label = document.createElement("span");
      label.className = "field-label";
      label.textContent = "Models";
      field.appendChild(label);
      const details = document.createElement("details");
      details.id = "model-menu";
      details.className = "lineage-menu model-menu";
      const summary = document.createElement("summary");
      summary.id = "model-summary";
      const options = document.createElement("div");
      options.id = "model-toggles";
      options.className = "lineage-options model-options";
      options.setAttribute("aria-label", "Visible models");
      let checked = 0;
      for (const model of models) {
        const toggle = document.createElement("label");
        toggle.className = "check model-toggle";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.className = "model-toggle";
        input.id = `model-toggle-${model.replace(/[^a-zA-Z0-9_-]+/g, "-")}`;
        input.value = model;
        input.dataset.model = model;
        input.checked = !excluded.has(model);
        if (input.checked) checked += 1;
        input.addEventListener("change", () => {
          const hidden = new Set(W.excludedModels(state));
          if (input.checked) hidden.delete(model);
          else hidden.add(model);
          state.excludedModels = [...hidden].sort();
          summary.textContent = `Models (${options.querySelectorAll("input:checked").length}/${models.length})`;
          writeHash();
          renderResults();
        });
        toggle.appendChild(input);
        toggle.appendChild(document.createTextNode(` ${model}`));
        options.appendChild(toggle);
      }
      summary.textContent = `Models (${checked}/${models.length})`;
      details.appendChild(summary);
      details.appendChild(options);
      field.appendChild(details);
      box.appendChild(field);
    }
    const reset = document.createElement("button");
    reset.className = "btn ghost";
    reset.type = "button";
    reset.textContent = "Reset";
    reset.addEventListener("click", async () => {
      for (const [key] of FILTERS) state[key] = "";
      state.metric = {};
      state.common = {};
      state.excluded = W.DEFAULT_EXCLUDED_LANGUAGES.slice();
      state.excludedModels = [];
      state.showAllCheckpoints = false;
      state.heatmap = "";
      state.directionFamily = "";
      state.directionLanguage = "";
      writeHash();
      try {
        await load();
      } catch (error) {
        document.getElementById("statusline").textContent = `refresh failed: ${error.message}`;
        buildFilters();
        renderAll();
      }
    });
    box.appendChild(reset);
  }

  function kpi(label, value, cls) {
    return `<div class="kpi"><div class="label">${W.escape(label)}</div><div class="value ${cls || ""}">${W.escape(value)}</div></div>`;
  }

  function renderKpis() {
    const k = snapshot.kpis;
    document.getElementById("kpis").innerHTML = [
      kpi("Models", k.models),
      kpi("Slices", k.slices, "good"),
      kpi("Pending metrics", k.pending, k.pending ? "warn" : ""),
      kpi("Failed runs", k.failed, k.failed ? "bad" : ""),
      kpi("Benchmark families", k.families),
      kpi("Source warnings", k.warnings, k.warnings ? "warn" : ""),
    ].join("");
  }

  function renderStatus() {
    const el = document.getElementById("statusline");
    const time = lastRefresh ? lastRefresh.toLocaleTimeString() : "—";
    const warnings = snapshot ? snapshot.kpis.warnings : 0;
    el.textContent = `updated ${time} · ${snapshot ? snapshot.kpis.slices : 0} slices${warnings ? ` · ${warnings} warning(s)` : ""}`;
  }

  function renderResults() {
    if (!snapshot) return;
    const showAll = document.getElementById("show-all-checkpoints");
    if (showAll) showAll.checked = !!state.showAllCheckpoints;
    renderKpis();
    renderStatus();
    W.matrix.render(snapshot, state);
    W.charts.render(snapshot, state);
    W.feed.render(snapshot);
  }

  function renderAll() {
    if (!snapshot) return;
    buildFilters();
    renderResults();
  }

  async function load(version) {
    const sequence = ++loadSequence;
    const params = new URLSearchParams({ split: SPLIT });
    if (state.campaign) params.set("campaign", state.campaign);
    if (version) params.set("version", version);
    const response = await fetch(`/api/snapshot?${params.toString()}`, { cache: "no-store" });
    if (response.status === 401) {
      W.loginRedirect();
      return false;
    }
    if (response.status === 204) return false;
    if (!response.ok) throw new Error(`snapshot: HTTP ${response.status}`);
    const payload = await response.json();
    if (sequence !== loadSequence) return false;
    snapshot = payload;
    state.aggregate = snapshot.aggregate || "macro";
    lastRefresh = new Date();
    renderAll();
    return true;
  }

  async function poll() {
    if (!snapshot) return;
    try {
      await load(snapshot.version);
    } catch (error) {
      document.getElementById("statusline").textContent = `refresh failed: ${error.message}`;
    }
  }

  async function refreshNow() {
    const button = document.getElementById("refresh");
    button.disabled = true;
    button.textContent = "Scanning…";
    try {
      await fetch("/api/refresh", { method: "POST" });
      await load();
    } catch (error) {
      document.getElementById("statusline").textContent = `refresh failed: ${error.message}`;
    } finally {
      button.disabled = false;
      button.textContent = "Refresh";
    }
  }

  async function boot() {
    W.theme.init();
    for (const link of document.querySelectorAll(".nav a")) {
      const current = link.getAttribute("href") === (SPLIT === "test" ? "/test" : "/");
      if (current) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    const badge = document.getElementById("split-badge");
    if (badge) badge.hidden = SPLIT !== "test";
    window.addEventListener("worklog:theme", () => {
      if (snapshot) renderAll();
    });
    readHash();
    try {
      await load();
    } catch (error) {
      document.getElementById("matrix").innerHTML = `<div class="placeholder">Could not load results: ${W.escape(error.message)}</div>`;
      return;
    }
    document.getElementById("refresh").addEventListener("click", refreshNow);
    document.getElementById("show-all-checkpoints").addEventListener("change", (event) => {
      state.showAllCheckpoints = event.target.checked;
      writeHash();
      renderAll();
    });
    setInterval(poll, POLL_MS);
  }

  W.app = {
    setMetric(task, name) {
      state.metric[task] = name;
      writeHash();
      renderAll();
    },
    setCommon(task, on) {
      if (!state.common) state.common = {};
      state.common[task] = !!on;
      writeHash();
      renderAll();
    },
    setHeatmapFamily(family) {
      state.heatmap = family;
      writeHash();
      if (snapshot) W.charts.render(snapshot, state);
    },
    setDirectionFamily(family) {
      state.directionFamily = family;
      state.directionLanguage = "";
      writeHash();
      if (snapshot) W.charts.render(snapshot, state);
    },
    setDirectionLanguage(language) {
      state.directionLanguage = language;
      writeHash();
      if (snapshot) W.charts.render(snapshot, state);
    },
  };

  document.addEventListener("DOMContentLoaded", boot);
})(window.Worklog);
