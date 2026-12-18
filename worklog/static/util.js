/* Shared formatting and the one aggregation rule the client re-applies. */
window.Worklog = window.Worklog || {};

(function (W) {
  const FAMILY_LABELS = { baseline: "Baselines", melt: "MELT", smurf: "SMURF", other: "Other" };

  W.familyLabel = (key) => FAMILY_LABELS[key] || "Other";

  W.fmt = function (value, digits) {
    if (value === null || value === undefined || Number.isNaN(value)) return "–";
    const d = digits === undefined ? (Math.abs(value) < 1 ? 3 : 2) : digits;
    return Number(value).toFixed(d);
  };

  /* Macro mean or sample-weighted mean, mirroring views.aggregate. */
  W.average = function (values, kind) {
    const items = values.filter((item) => Number.isFinite(item.value));
    if (!items.length) return null;
    if (kind === "weighted") {
      const usable = items.filter((item) => (item.samples || 0) > 0);
      const total = usable.reduce((sum, item) => sum + item.samples, 0);
      if (!total) return null;
      return usable.reduce((sum, item) => sum + item.value * item.samples, 0) / total;
    }
    return items.reduce((sum, item) => sum + item.value, 0) / items.length;
  };

  /* Highest step of a model's base within the current campaign scope: a
     campaign that only ran an older checkpoint still shows it. */
  function latestInScope(snapshot, state, model) {
    const info = (snapshot.checkpoints || {})[model];
    if (!info || info.step === null) return true;
    const kind = snapshot.model_families[model] || "other";
    let highest = info.step;
    for (const [other, otherInfo] of Object.entries(snapshot.checkpoints || {})) {
      if ((snapshot.model_families[other] || "other") !== kind) continue;
      if (otherInfo.base !== info.base || otherInfo.step === null) continue;
      if (
        state.campaign &&
        !snapshot.slices.some((slice) => slice.model === other && slice.campaign === state.campaign)
      ) {
        continue;
      }
      highest = Math.max(highest, otherInfo.step);
    }
    return info.step >= highest;
  }

  /* A model shown in a task's results: it ran that task, it passes the group
     filter, and (unless Show all is ticked) it is the latest MELT/SMURF step. */
  W.modelVisible = function (snapshot, state, model, task) {
    if (W.excludedModels(state).includes(model)) return false;
    const kind = snapshot.model_families[model] || "other";
    if (state.modelFamily && kind !== state.modelFamily) return false;
    if (task && !snapshot.slices.some((slice) => slice.model === model && slice.task === task)) return false;
    if (!state.showAllCheckpoints && (kind === "melt" || kind === "smurf") && !latestInScope(snapshot, state, model)) {
      return false;
    }
    return true;
  };

  W.duration = function (start, end) {
    if (!start || !end) return "";
    const ms = new Date(end) - new Date(start);
    if (!Number.isFinite(ms) || ms < 0) return "";
    const minutes = Math.floor(ms / 60000);
    if (minutes < 1) return "<1 min";
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    return `${hours} h ${minutes % 60} min`;
  };

  W.when = function (iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString();
  };

  const ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  /* ---- theme ---------------------------------------------------------- */
  const THEME_KEY = "worklog-theme";
  const theme = (function () {
    function current() {
      return document.documentElement.dataset.theme || "dark";
    }
    function paintButton() {
      const button = document.getElementById("theme-toggle");
      if (!button) return;
      const light = current() === "light";
      const next = light ? "dark" : "light";
      button.textContent = light ? "\u2600" : "\u263E";
      button.title = `Switch to ${next} theme`;
      button.setAttribute("aria-label", `Switch to ${next} theme`);
    }
    function set(name) {
      document.documentElement.dataset.theme = name;
      try {
        localStorage.setItem(THEME_KEY, name);
      } catch (error) {
        /* private mode: the theme just will not persist */
      }
      paintButton();
      window.dispatchEvent(new Event("worklog:theme"));
    }
    function toggle() {
      set(current() === "dark" ? "light" : "dark");
    }
    function init() {
      let saved = null;
      try {
        saved = localStorage.getItem(THEME_KEY);
      } catch (error) {
        saved = null;
      }
      const prefersLight =
        window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
      set(saved || (prefersLight ? "light" : "dark"));
      const button = document.getElementById("theme-toggle");
      if (button) button.addEventListener("click", toggle);
    }
    return { init, set, toggle, current };
  })();
  W.theme = theme;

  /* Send the browser to the login page, returning to the current view. */
  W.loginRedirect = function () {
    const here = location.pathname + location.search + location.hash;
    location.assign("/login?next=" + encodeURIComponent(here));
  };

  /* ---- slice columns ---------------------------------------------------- */

  /* A slice's column within its family: its language, or its benchmark when the
     family has no language axis (LibriSpeech). Shared by the matrix, the
     heatmap and the common-languages filter so they cannot disagree. */
  W.languageOf = function (row) {
    if (row.lang) return row.lang;
    if (row.direction === "enx") return row.tgt || row.src;
    if (row.direction === "xen") return row.src || row.tgt;
    return row.tgt || row.src;
  };

  /* Columns are benchmarks when the family has no language axis (LibriSpeech). */
  W.axisFor = function (rows) {
    const languages = [...new Set(rows.map(W.languageOf).filter(Boolean))].sort();
    const benchmarks = [...new Set(rows.map((row) => row.benchmark))].sort();
    if (benchmarks.length > 1 && languages.length <= 1) {
      return { mode: "benchmark", values: benchmarks };
    }
    return { mode: "language", values: languages };
  };

  W.columnOf = function (row, mode) {
    return mode === "benchmark" ? row.benchmark : W.languageOf(row);
  };

  /* Models hidden from every chart and table. */
  W.excludedModels = function (state) {
    const raw = state ? state.excludedModels : undefined;
    if (raw === undefined || raw === null) return [];
    return [...raw];
  };

  /* Rows passing the campaign, model-group and model filters, before the language filter. */
  W.baseSlices = function (snapshot, state) {
    const excludedModels = new Set(W.excludedModels(state));
    return snapshot.slices.filter(
      (slice) =>
        (!state.campaign || slice.campaign === state.campaign) &&
        (!state.modelFamily || snapshot.model_families[slice.model] === state.modelFamily) &&
        !excludedModels.has(slice.model)
    );
  };

  /* The metric to show for one family: an explicit table choice wins, then the
     family's server-side default (MetricX for ST where it was scored, else the
     first metric the family reports). */
  W.metricFor = function (snapshot, state, task, family) {
    const matrix = snapshot.matrix[task];
    const chosen = state.metric && state.metric[task];
    if (chosen) return chosen;
    return (matrix.family_metrics || {})[family] || matrix.metric;
  };

  /* Languages hidden from every chart and table. Fresh sessions hide "ga". */
  W.DEFAULT_EXCLUDED_LANGUAGES = ["ga"];
  W.excludedLanguages = function (state) {
    const raw = state
      ? state.excluded !== undefined
        ? state.excluded
        : state.excludedLanguages
      : undefined;
    if (raw === undefined || raw === null) return W.DEFAULT_EXCLUDED_LANGUAGES.slice();
    return [...raw];
  };

  /* Drop slices that involve an excluded language. In ST a slice involves a
     language on either side, so hiding "de" also hides de->en and en->de. */
  W.withoutExcludedLanguages = function (rows, state) {
    const excluded = W.excludedLanguages(state);
    if (!excluded.length) return rows;
    const hidden = new Set(excluded);
    return rows.filter(
      (row) => !hidden.has(row.lang) && !hidden.has(row.src) && !hidden.has(row.tgt)
    );
  };

  /* The campaign / model-group / excluded-language / language filter every renderer applies. */
  W.visibleSlices = function (snapshot, state) {
    return W.withoutExcludedLanguages(W.baseSlices(snapshot, state), state).filter(
      (slice) =>
        !state.language ||
        slice.lang === state.language ||
        slice.src === state.language ||
        slice.tgt === state.language
    );
  };

  /* The columns every visible model of a task has a result on, per family.
     A model that never ran a family does not veto it; a model that ran it and
     has no finite value for that family's metric does. *metricFor* is either a
     metric name or a function from family name to metric name. */
  W.commonColumns = function (snapshot, state, task, metricFor) {
    const metricOf = typeof metricFor === "function" ? metricFor : () => metricFor;
    const group = (rows) => {
      const byFamily = new Map();
      for (const row of rows) {
        if (!byFamily.has(row.family)) byFamily.set(row.family, []);
        byFamily.get(row.family).push(row);
      }
      return byFamily;
    };
    /* Participation is decided before the single-language filter, so a model
       that ran the family but not the selected language still vetoes that
       language; excluded languages are removed first so they never veto. */
    const byFamily = group(
      W.withoutExcludedLanguages(W.baseSlices(snapshot, state), state).filter(
        (row) => row.task === task
      )
    );
    const scoped = group(W.visibleSlices(snapshot, state).filter((row) => row.task === task));
    const models = snapshot.filters.models.filter((model) =>
      W.modelVisible(snapshot, state, model, task)
    );
    const common = new Map();
    for (const [family, familyRows] of byFamily) {
      const metric = metricOf(family);
      const axis = W.axisFor(familyRows);
      const scopedRows = scoped.get(family) || [];
      let kept = null;
      for (const model of models) {
        if (!familyRows.some((row) => row.model === model)) continue;
        const columns = new Set();
        for (const row of scopedRows) {
          if (row.model === model && Number.isFinite(row.metrics[metric])) {
            columns.add(W.columnOf(row, axis.mode));
          }
        }
        kept = kept === null ? columns : new Set([...kept].filter((value) => columns.has(value)));
      }
      common.set(family, { mode: axis.mode, columns: kept || new Set() });
    }
    return common;
  };

  /* Whether a row's column survived the intersection. */
  W.keepsRow = function (common, row) {
    const entry = common.get(row.family);
    return !!entry && entry.columns.has(W.columnOf(row, entry.mode));
  };

  /* A small floating popup for extra context: attach it to a header cell with
     an array of lines (the first one becomes the heading). Mouseenter and
     keyboard focus open it; leaving or blurring hides it. */
  W.tip = (function () {
    let node = null;

    function ensure() {
      if (node) return node;
      node = document.createElement("div");
      node.className = "hover-tip";
      node.hidden = true;
      node.setAttribute("role", "tooltip");
      document.body.appendChild(node);
      return node;
    }

    function place(target) {
      const tip = ensure();
      tip.style.left = "0px";
      tip.style.top = "0px";
      const box = tip.getBoundingClientRect();
      const rect = target.getBoundingClientRect();
      const left = Math.min(
        Math.max(8, rect.left + rect.width / 2 - box.width / 2),
        Math.max(8, window.innerWidth - box.width - 8)
      );
      let top = rect.bottom + 8;
      if (top + box.height > window.innerHeight - 8) {
        top = Math.max(8, rect.top - box.height - 8);
      }
      tip.style.left = `${left}px`;
      tip.style.top = `${top}px`;
    }

    function hide() {
      if (node) node.hidden = true;
    }

    function show(target) {
      const lines = target.__tipLines || [];
      if (!lines.length) return;
      const tip = ensure();
      tip.innerHTML = lines
        .map((line, index) =>
          index === 0
            ? `<strong>${W.escape(line)}</strong>`
            : `<span>${W.escape(line)}</span>`
        )
        .join("");
      tip.hidden = false;
      place(target);
    }

    function attach(target, lines) {
      target.__tipLines = (lines || []).filter((line) => line);
      if (!target.__tipLines.length) return;
      target.classList.add("has-tip");
      target.tabIndex = 0;
      target.addEventListener("mouseenter", () => show(target));
      target.addEventListener("mouseleave", hide);
      target.addEventListener("focus", () => show(target));
      target.addEventListener("blur", hide);
    }

    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    return { attach, hide };
  })();

  W.escape = function (text) {
    return String(text === null || text === undefined ? "" : text).replace(/[&<>"']/g, (ch) => ENTITIES[ch]);
  };
})(window.Worklog);
