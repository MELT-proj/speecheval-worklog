/* Language heatmap: models x languages (or benchmarks) for one dataset family. */
window.Worklog = window.Worklog || {};

(function (W) {
  let chart = null;
  let directionCharts = [];

  function taskForFamily(snapshot, family) {
    for (const [task, matrix] of Object.entries(snapshot.matrix)) {
      if (matrix.cells.some((cell) => cell.family === family)) return task;
    }
    return null;
  }

  /* Families with results under the campaign/group/language filters, in config order. */
  function familiesWithResults(snapshot, state) {
    const present = new Set(W.visibleSlices(snapshot, state).map((slice) => slice.family));
    return snapshot.filters.families.filter(
      (family) =>
        present.has(family) &&
        (!state.task || taskForFamily(snapshot, family) === state.task) &&
        (!state.family || family === state.family)
    );
  }

  function commonPrefix(values) {
    return values.reduce((prefix, value) => {
      let i = 0;
      while (i < prefix.length && i < value.length && prefix[i] === value[i]) i += 1;
      return prefix.slice(0, i);
    });
  }

  /* ``librispeech-validation-clean`` -> ``clean`` within its own family. */
  function variantLabel(names, name) {
    let prefix = commonPrefix(names);
    const cut = prefix.lastIndexOf("-");
    if (cut > 0) prefix = prefix.slice(0, cut + 1);
    return name.startsWith(prefix) && name.length > prefix.length ? name.slice(prefix.length) : name;
  }

  function columnLabel(axis, value) {
    return axis.mode === "benchmark" ? variantLabel(axis.values, value) : value;
  }

  function hexToRgb(hex) {
    let body = String(hex).replace("#", "");
    if (body.length === 3) {
      body = body
        .split("")
        .map((ch) => ch + ch)
        .join("");
    }
    return [0, 2, 4].map((index) => parseInt(body.slice(index, index + 2), 16));
  }

  /* Mirror visualMap's linear interpolation so the label knows its cell colour. */
  function colorAt(stops, value, min, max) {
    if (stops.length === 1) return stops[0];
    const clamped = max > min ? Math.min(1, Math.max(0, (value - min) / (max - min))) : 0;
    const scaled = clamped * (stops.length - 1);
    const index = Math.min(Math.floor(scaled), stops.length - 2);
    const fraction = scaled - index;
    const low = stops[index];
    const high = stops[index + 1];
    return low.map((channel, i) => Math.round(channel + (high[i] - channel) * fraction));
  }

  function heatLabelColor(stops, value, min, max) {
    const [r, g, b] = colorAt(stops, value, min, max);
    const brightness = 0.299 * r + 0.587 * g + 0.114 * b;
    return brightness < 150 ? "#ffffff" : "#071014";
  }

  function renderTabs(families, active) {
    const bar = document.getElementById("heatmap-tabs");
    if (!bar) return;
    bar.innerHTML = "";
    for (const family of families) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = family === active ? "tab active" : "tab";
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", String(family === active));
      button.textContent = family;
      button.addEventListener("click", () => W.app.setHeatmapFamily(family));
      bar.appendChild(button);
    }
  }

  function selectedMetric(snapshot, state, task, family) {
    return W.metricFor(snapshot, state, task, family);
  }

  function showPlaceholder(el, hint, message) {
    if (chart) {
      chart.dispose();
      chart = null;
    }
    if (hint) hint.textContent = "";
    el.innerHTML = `<div class="placeholder">${W.escape(message)}</div>`;
  }

  function render(snapshot, state) {
    renderDirections(snapshot, state);
    const el = document.getElementById("heatmap");
    const hint = document.getElementById("heatmap-hint");
    if (!el) return;
    const slices = W.visibleSlices(snapshot, state);
    const families = familiesWithResults(snapshot, state);
    if (!families.length) {
      renderTabs([], "");
      showPlaceholder(el, hint, "No heatmap data for the current filters.");
      return;
    }
    const family = state.heatmap && families.includes(state.heatmap) ? state.heatmap : families[0];
    renderTabs(families, family);
    const task = taskForFamily(snapshot, family);
    if (!task || !snapshot.matrix[task]) {
      showPlaceholder(el, hint, "No heatmap data for the current filters.");
      return;
    }
    const metric = selectedMetric(snapshot, state, task, family);
    const rule = (snapshot.matrix[task].metrics || []).find((item) => item.name === metric) || {
      name: metric,
      label: metric,
      lower: snapshot.matrix[task].lower,
    };

    let rows = slices.filter((slice) => slice.family === family && slice.task === task);
    if (task === "st" && rows.some((row) => row.src && row.tgt && !row.direction)) {
      showPlaceholder(
        el,
        hint,
        `${family} contains non-English X → Y pairs; use Translation directions below.`
      );
      if (hint) hint.textContent = `${family} · X → Y pairs · see Translation directions`;
      return;
    }
    const models = snapshot.filters.models.filter(
      (model) =>
        W.modelVisible(snapshot, state, model, task) && rows.some((row) => row.model === model)
    );
    const axis = W.axisFor(rows);
    const commonOn = !!(state.common && state.common[task]);
    if (commonOn) {
      const common = W.commonColumns(snapshot, state, task, (name) =>
        W.metricFor(snapshot, state, task, name)
      );
      const entry = common.get(family);
      rows = rows.filter((row) => W.keepsRow(common, row));
      axis.values = entry ? axis.values.filter((value) => entry.columns.has(value)) : [];
      if (!axis.values.length) {
        showPlaceholder(
          el,
          hint,
          `${family} · common only: no language has a result for every visible model.`
        );
        return;
      }
    }
    if (!rows.length || !axis.values.length) {
      showPlaceholder(el, hint, "No per-language results for this family yet.");
      return;
    }

    const byCell = new Map();
    let min = Infinity;
    let max = -Infinity;
    rows.forEach((row) => {
      const value = row.metrics[metric];
      if (!Number.isFinite(value)) return;
      const x = axis.values.indexOf(W.columnOf(row, axis.mode));
      const y = models.indexOf(row.model);
      if (x < 0 || y < 0) return;
      const key = `${x}|${y}`;
      if (!byCell.has(key)) byCell.set(key, []);
      byCell.get(key).push(value);
    });
    const cells = [...byCell.entries()].map(([key, values]) => {
      const [x, y] = key.split("|").map(Number);
      const value = values.reduce((sum, item) => sum + item, 0) / values.length;
      min = Math.min(min, value);
      max = Math.max(max, value);
      return [x, y, value];
    });
    if (!models.length || !cells.length) {
      showPlaceholder(
        el,
        hint,
        "No visible model has results for this dataset — tick Show all checkpoints to include older ones."
      );
      return;
    }

    el.innerHTML = "";
    el.style.height = `${Math.max(260, 46 + models.length * 38)}px`;
    if (chart) chart.dispose();
    const css = getComputedStyle(document.documentElement);
    const ink = css.getPropertyValue("--muted").trim() || "#8b98a9";
    const gridLine = css.getPropertyValue("--line").trim() || "#263041";
    const panel = css.getPropertyValue("--panel").trim() || "#161b22";
    const text = css.getPropertyValue("--text").trim() || "#e6edf3";
    const pageBg = css.getPropertyValue("--bg").trim() || "#0f1216";
    chart = echarts.init(el, null, { renderer: "canvas" });
    const percent =
      metric.includes("wer") ||
      metric.includes("cer") ||
      metric.includes("accuracy") ||
      metric.includes("unresolved");
    const colors = rule.lower
      ? ["#1f7a5a", "#3ddc97", "#f4b942", "#ff6b6b"]
      : ["#1d3557", "#2a6f97", "#4cc9f0", "#3ddc97"];
    const colorStops = colors.map(hexToRgb);
    const vmin = Number.isFinite(min) ? min : 0;
    const vmax =
      Number.isFinite(max) && Number.isFinite(min) && max > min
        ? max
        : Number.isFinite(min)
          ? min + 1e-9
          : 1;
    const data = cells.map(([x, y, value]) => ({
      value: [x, y, value],
      label: { color: heatLabelColor(colorStops, value, vmin, vmax) },
    }));
    chart.setOption({
      backgroundColor: "transparent",
      animationDuration: 350,
      tooltip: {
        backgroundColor: panel,
        borderColor: gridLine,
        textStyle: { color: text },
        formatter: (item) => {
          const model = models[item.value[1]];
          const column = columnLabel(axis, axis.values[item.value[0]]);
          const value = percent ? (item.value[2] * 100).toFixed(2) : item.value[2].toFixed(2);
          return `<b>${W.escape(model)}</b><br/>${W.escape(column)} · ${W.escape(rule.label)}: ${value}`;
        },
      },
      grid: { left: 230, right: 24, top: 18, bottom: 78 },
      xAxis: {
        type: "category",
        data: axis.values.map((value) => columnLabel(axis, value)),
        splitArea: { show: true, areaStyle: { color: ["transparent", "rgba(127,127,127,.06)"] } },
        axisLabel: { color: ink, fontSize: 11 },
        axisLine: { lineStyle: { color: gridLine } },
        axisTick: { show: false },
      },
      yAxis: {
        type: "category",
        data: models,
        axisLabel: { color: ink, fontSize: 11, fontFamily: "ui-monospace, monospace" },
        axisLine: { show: false },
        axisTick: { show: false },
      },
      visualMap: {
        min: vmin,
        max: vmax,
        calculable: false,
        orient: "horizontal",
        left: "center",
        bottom: 8,
        itemWidth: 12,
        itemHeight: 90,
        textStyle: { color: ink, fontSize: 10 },
        formatter: (value) => (percent ? (value * 100).toFixed(0) : value.toFixed(1)),
        inRange: { color: colors },
      },
      series: [
        {
          type: "heatmap",
          data,
          label: {
            show: true,
            color: "#071014",
            fontSize: 10,
            formatter: (item) => (percent ? (item.value[2] * 100).toFixed(1) : item.value[2].toFixed(1)),
          },
          itemStyle: { borderColor: pageBg, borderWidth: 2, borderRadius: 4 },
          emphasis: { itemStyle: { borderColor: "#e6edf3", borderWidth: 1 } },
        },
      ],
    });
    if (hint) {
      hint.textContent = `${family} · ${rule.label}${percent ? " (%)" : ""}${rule.lower ? " · lower is better" : ""}${commonOn ? " · common only" : ""}`;
    }
  }

  function directionField(labelText, id, values, selected, onChange) {
    const field = document.createElement("div");
    field.className = "field";
    const label = document.createElement("label");
    label.htmlFor = id;
    label.textContent = labelText;
    const select = document.createElement("select");
    select.id = id;
    for (const value of values) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      if (value === selected) option.selected = true;
      select.appendChild(option);
    }
    select.addEventListener("change", () => onChange(select.value));
    field.appendChild(label);
    field.appendChild(select);
    return field;
  }

  function renderDirectionPanel(container, options) {
    const panel = document.createElement("div");
    panel.className = "direction-panel";
    panel.dataset.direction = options.direction;
    const title = document.createElement("h3");
    title.textContent = options.title;
    panel.appendChild(title);
    const el = document.createElement("div");
    el.className = "direction-chart";
    el.id = `direction-${options.direction}-chart`;
    panel.appendChild(el);
    container.appendChild(panel);

    if (!options.models.length || !options.cols.length || !options.cells.length) {
      el.innerHTML = `<div class="placeholder">${W.escape(options.emptyMessage)}</div>`;
      return;
    }
    el.style.height = `${Math.max(260, 46 + options.models.length * 38)}px`;
    const instance = echarts.init(el, null, { renderer: "canvas" });
    directionCharts.push(instance);
    const data = options.cells.map(([x, y, value]) => ({
      value: [x, y, value],
      label: { color: heatLabelColor(options.colorStops, value, options.vmin, options.vmax) },
    }));
    instance.setOption({
      backgroundColor: "transparent",
      animationDuration: 300,
      tooltip: {
        backgroundColor: options.css.panel,
        borderColor: options.css.gridLine,
        textStyle: { color: options.css.text },
        formatter: (item) => {
          const model = options.models[item.value[1]];
          const column = options.cols[item.value[0]];
          const value = options.percent
            ? (item.value[2] * 100).toFixed(2)
            : item.value[2].toFixed(2);
          return `<b>${W.escape(model)}</b><br/>${W.escape(options.pairLabel(column))} · ${W.escape(options.rule.label)}: ${value}`;
        },
      },
      grid: { left: 230, right: 24, top: 18, bottom: 78 },
      xAxis: {
        type: "category",
        data: options.cols,
        splitArea: { show: true, areaStyle: { color: ["transparent", "rgba(127,127,127,.06)"] } },
        axisLabel: { color: options.css.ink, fontSize: 11 },
        axisLine: { lineStyle: { color: options.css.gridLine } },
        axisTick: { show: false },
      },
      yAxis: {
        type: "category",
        data: options.models,
        axisLabel: { color: options.css.ink, fontSize: 11, fontFamily: "ui-monospace, monospace" },
        axisLine: { show: false },
        axisTick: { show: false },
      },
      visualMap: {
        min: options.vmin,
        max: options.vmax,
        calculable: false,
        orient: "horizontal",
        left: "center",
        bottom: 8,
        itemWidth: 12,
        itemHeight: 90,
        textStyle: { color: options.css.ink, fontSize: 10 },
        formatter: (value) => (options.percent ? (value * 100).toFixed(0) : value.toFixed(1)),
        inRange: { color: options.colors },
      },
      series: [
        {
          type: "heatmap",
          data,
          label: {
            show: true,
            color: "#071014",
            fontSize: 10,
            formatter: (item) =>
              options.percent ? (item.value[2] * 100).toFixed(1) : item.value[2].toFixed(1),
          },
          itemStyle: { borderColor: options.css.pageBg, borderWidth: 2, borderRadius: 4 },
          emphasis: { itemStyle: { borderColor: "#e6edf3", borderWidth: 1 } },
        },
      ],
    });
  }

  function renderDirections(snapshot, state) {
    const container = document.getElementById("directions");
    const controls = document.getElementById("directions-controls");
    const hint = document.getElementById("directions-hint");
    if (!container || !controls) return;
    for (const instance of directionCharts) instance.dispose();
    directionCharts = [];
    controls.innerHTML = "";
    container.innerHTML = "";

    const slices = W.visibleSlices(snapshot, state);
    const familyRows = (family) =>
      slices.filter(
        (slice) => slice.task === "st" && slice.family === family && slice.src && slice.tgt
      );
    const present = new Set(
      slices.filter((slice) => slice.task === "st" && slice.src && slice.tgt).map((slice) => slice.family)
    );
    const families = snapshot.filters.families.filter(
      (name) =>
        present.has(name) &&
        taskForFamily(snapshot, name) === "st" &&
        (!state.task || state.task === "st") &&
        (!state.family || name === state.family)
    );
    if (!families.length) {
      if (hint) hint.textContent = "No ST direction data for the current filters.";
      container.innerHTML =
        '<div class="placeholder">No speech translation directions for the current filters.</div>';
      return;
    }

    let family = state.directionFamily;
    if (!family || !families.includes(family)) {
      const ambiguous = families.find((name) => familyRows(name).some((row) => !row.direction));
      family = ambiguous || (state.heatmap && families.includes(state.heatmap) ? state.heatmap : families[0]);
    }
    state.directionFamily = family;
    const rows = familyRows(family);
    const languages = [...new Set(rows.flatMap((row) => [row.src, row.tgt]))].sort();
    if (!languages.length) {
      if (hint) hint.textContent = "No ST direction data for the current filters.";
      container.innerHTML = '<div class="placeholder">No speech translation directions for this family.</div>';
      return;
    }
    let language = state.directionLanguage;
    if (!language || !languages.includes(language)) {
      if (state.language && languages.includes(state.language)) {
        language = state.language;
      } else {
        const counts = new Map();
        for (const row of rows) {
          counts.set(row.src, (counts.get(row.src) || 0) + 1);
          counts.set(row.tgt, (counts.get(row.tgt) || 0) + 1);
        }
        language = languages
          .slice()
          .sort((a, b) => counts.get(b) - counts.get(a) || a.localeCompare(b))[0];
      }
    }
    state.directionLanguage = language;

    const metric = selectedMetric(snapshot, state, "st", family);
    const matrix = snapshot.matrix.st || {};
    const rule = (matrix.metrics || []).find((item) => item.name === metric) || {
      name: metric,
      label: metric,
      lower: matrix.lower ?? true,
    };
    const percent =
      metric.includes("wer") ||
      metric.includes("cer") ||
      metric.includes("accuracy") ||
      metric.includes("unresolved");
    const models = snapshot.filters.models.filter(
      (model) =>
        W.modelVisible(snapshot, state, model, "st") && rows.some((row) => row.model === model)
    );
    const outgoing = rows.filter((row) => row.src === language);
    const incoming = rows.filter((row) => row.tgt === language);
    const outCols = [...new Set(outgoing.map((row) => row.tgt))].sort();
    const inCols = [...new Set(incoming.map((row) => row.src))].sort();

    const cellsFor = (panelRows, cols, mode) => {
      const byCell = new Map();
      for (const row of panelRows) {
        const value = row.metrics[metric];
        if (!Number.isFinite(value)) continue;
        const column = mode === "out" ? row.tgt : row.src;
        const x = cols.indexOf(column);
        const y = models.indexOf(row.model);
        if (x < 0 || y < 0) continue;
        const key = `${x}|${y}`;
        if (!byCell.has(key)) byCell.set(key, []);
        byCell.get(key).push({ value, samples: row.samples });
      }
      return [...byCell.entries()]
        .map(([key, values]) => {
          const [x, y] = key.split("|").map(Number);
          return [x, y, W.average(values, state.aggregate || "macro")];
        })
        .filter((cell) => Number.isFinite(cell[2]));
    };
    const outCells = cellsFor(outgoing, outCols, "out");
    const inCells = cellsFor(incoming, inCols, "in");

    controls.appendChild(
      directionField("Benchmark", "direction-family", families, family, (value) =>
        W.app.setDirectionFamily(value)
      )
    );
    controls.appendChild(
      directionField("Language", "direction-language", languages, language, (value) =>
        W.app.setDirectionLanguage(value)
      )
    );
    if (hint) {
      hint.textContent = `${family} · ${rule.label}${percent ? " (%)" : ""}${rule.lower ? " · lower is better" : ""}`;
    }

    const allValues = [...outCells.map((cell) => cell[2]), ...inCells.map((cell) => cell[2])];
    const min = allValues.length ? Math.min(...allValues) : NaN;
    const max = allValues.length ? Math.max(...allValues) : NaN;
    const vmin = Number.isFinite(min) ? min : 0;
    const vmax =
      Number.isFinite(max) && max > min ? max : Number.isFinite(min) ? min + 1e-9 : 1;
    const colors = rule.lower
      ? ["#1f7a5a", "#3ddc97", "#f4b942", "#ff6b6b"]
      : ["#1d3557", "#2a6f97", "#4cc9f0", "#3ddc97"];
    const colorStops = colors.map(hexToRgb);
    const cssRaw = getComputedStyle(document.documentElement);
    const css = {
      ink: cssRaw.getPropertyValue("--muted").trim() || "#8b98a9",
      gridLine: cssRaw.getPropertyValue("--line").trim() || "#263041",
      panel: cssRaw.getPropertyValue("--panel").trim() || "#161b22",
      text: cssRaw.getPropertyValue("--text").trim() || "#e6edf3",
      pageBg: cssRaw.getPropertyValue("--bg").trim() || "#0f1216",
    };
    const shared = {
      models,
      rule,
      percent,
      colors,
      colorStops,
      vmin,
      vmax,
      css,
    };
    renderDirectionPanel(container, {
      ...shared,
      direction: "out",
      title: `${language} → all`,
      cols: outCols,
      cells: outCells,
      pairLabel: (column) => `${language} → ${column}`,
      emptyMessage: `No results from ${language} in this benchmark.`,
    });
    renderDirectionPanel(container, {
      ...shared,
      direction: "in",
      title: `all → ${language}`,
      cols: inCols,
      cells: inCells,
      pairLabel: (column) => `${column} → ${language}`,
      emptyMessage: `No results into ${language} in this benchmark.`,
    });
  }

  window.addEventListener("resize", () => {
    if (chart) chart.resize();
    for (const instance of directionCharts) instance.resize();
  });
  W.charts = { render, renderDirections };
})(window.Worklog);
