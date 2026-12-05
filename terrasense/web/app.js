const get = (id) => document.getElementById(id);
const map = get("map");
const world = get("map-world");
const markerLayer = get("markers");
const canvas = get("mesh");
const layerButtons = [...document.querySelectorAll("[data-layer]")];
const format = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
const measure = (value, unit) => value == null ? "—" : format.format(value) + unit;
const state = {
  dataset: "ladakh", revision: 0, layer: "relief", study: null, screening: null, brief: null,
  apiKey: "", imageUrl: "", mapRequest: 0, profileRequest: 0, pointRequest: 0,
  mode: "2d", mesh: null, angle: -.18, zoom: 1, offsetX: 0, offsetY: 0,
  selected: null, probe: null, transect: [[.08, .64], [.84, .3]], draw: false,
  sites: null, customSites: false, placing: false, screenRequest: 0,
  datasetNames: {}, lastCall: 0, calls: 0,
};
const MAX_SITES = 8;
const SITE_IDS = "ABCDEFGH";
// Elevation reads best in whole metres; slope and roughness keep a decimal.
const legendValue = (value, unit) => value == null ? "—"
  : (unit === "m" && Math.abs(value) >= 100 ? Math.round(value).toLocaleString() : format.format(value))
    + (unit === "°" || !unit ? unit : " " + unit);

async function request(path, params = {}, init) {
  const query = new URLSearchParams(params);
  const response = await fetch(path + (query.size ? "?" + query : ""), init);
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : "TerraSense could not complete this request.");
  }
  return response;
}

async function data(path, params, init) {
  return (await request(path, params, init)).json();
}

function report(error) {
  const banner = get("workspace-error");
  banner.hidden = !error;
  banner.textContent = error?.message ?? "";
}

function element(tag, content, className) {
  const node = document.createElement(tag);
  if (content != null) node.textContent = content;
  if (className) node.className = className;
  return node;
}

function updateStudy() {
  const study = state.study;
  get("map-name").textContent = study.name;
  get("crumb-dataset").textContent = study.name;
  get("map-source").textContent = study.synthetic ? "Synthetic elevation model" : study.source;
  get("elevation-range").textContent = measure(study.min_m, "") + "–" + measure(study.max_m, " m");
  get("analysis-area").textContent = measure(study.area_km2, " km²");
  get("mean-slope").textContent = measure(study.mean_slope_deg, "°");
  get("grid-resolution").textContent = study.cell_m[0] === study.cell_m[1]
    ? measure(study.cell_m[0], " m") : study.cell_m.map((size) => measure(size, "")).join(" × ") + " m";
  get("projection").textContent = study.crs + "  ·  " + measure(study.coverage_pct, "% valid");
}

async function loadLayer() {
  const id = ++state.mapRequest;
  const revision = state.revision;
  const layer = state.layer;
  const limits = state.screening;
  const params = { dataset: state.dataset };
  if (layer === "screening" && limits) {
    Object.assign(params, { slope: limits.slope_limit_deg, roughness: limits.roughness_limit_m });
  }
  const response = await request("/api/map/" + layer, params);
  const blob = await response.blob();
  if (id !== state.mapRequest || revision !== state.revision) return;
  if (state.imageUrl) URL.revokeObjectURL(state.imageUrl);
  state.imageUrl = URL.createObjectURL(blob);
  get("map-image").src = state.imageUrl;
  map.classList.remove("loading");
  const { legend, unit, palette } = JSON.parse(response.headers.get("X-Terrain-Legend"));
  const colors = layer === "screening" ? [palette[0] + " 50%", palette[1] + " 50%"] : palette;
  get("legend-ramp").style.background = "linear-gradient(90deg," + colors.join(",") + ")";
  const label = (value) => typeof value === "string" ? value : legendValue(value, unit);
  get("legend-min").textContent = label(legend[0]);
  get("legend-max").textContent = label(legend[1]);
  for (const button of layerButtons) button.setAttribute("aria-pressed", button.dataset.layer === state.layer);
}

function renderSites() {
  const sites = state.screening?.sites ?? [];
  const removable = state.customSites && sites.length > 1;
  const rows = sites.map((site, index) => {
    const row = element("div", null, "site-row-wrap");
    const button = element("button", null, "site-row");
    button.type = "button";
    button.classList.toggle("selected", state.selected === site.id);
    const info = element("span");
    info.append(element("strong", site.name),
      element("small", measure(site.slope_deg, "°") + " slope · " + measure(site.roughness_m, " m") + " roughness"));
    const qualifies = site.status === "Within limits" ? " qualifies" : site.status === "No data" ? " nodata" : "";
    button.append(element("span", site.id, "site-id"), info,
      element("span", site.status, "site-status" + qualifies));
    button.onclick = () => selectSite(site, true);
    row.append(button);
    if (removable) {
      const remove = element("button", null, "site-remove");
      remove.type = "button";
      remove.title = "Remove " + site.name;
      remove.setAttribute("aria-label", "Remove " + site.name);
      remove.innerHTML = '<svg><use href="#close"/></svg>';
      remove.onclick = () => removeSite(index);
      row.append(remove);
    }
    return row;
  });
  get("site-list").replaceChildren(...rows);
  const full = (state.sites?.length ?? 0) >= MAX_SITES;
  get("add-site").disabled = !state.study || full;
  get("add-site").querySelector("span").textContent = state.placing ? "Click the map…"
    : full ? "Site limit reached" : "Place a site";
  get("add-site").classList.toggle("armed", state.placing);
  get("reset-sites").hidden = !state.customSites;
  renderMap();
}

function limits() {
  const valid = get("brief-form").checkValidity();
  return { slope: valid ? Number(get("slope").value) : 18, roughness: valid ? Number(get("roughness").value) : 15 };
}

async function rescreen() {
  const id = ++state.screenRequest;
  const revision = state.revision;
  const body = { dataset: state.dataset, ...limits() };
  if (state.customSites) body.sites = state.sites;
  const screening = await data("/api/screen", {}, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (id !== state.screenRequest || revision !== state.revision) return;
  state.screening = screening;
  state.brief = null;
  updateBrief();
  renderSites();
  if (state.layer === "screening") await loadLayer();
}

function placeSite(x, y) {
  if (!state.sites) return;
  const used = new Set(state.sites.map((site) => site.name));
  const label = [...SITE_IDS].find((letter) => !used.has("Site " + letter)) ?? String(state.sites.length + 1);
  state.sites = [...state.sites, { name: "Site " + label, x: +x.toFixed(4), y: +y.toFixed(4) }];
  state.customSites = true;
  state.placing = false;
  get("map-hint").textContent = "Site placed · screening…";
  rescreen().then(() => {
    const site = state.screening?.sites.at(-1);
    if (site) selectSite(site);
  }).catch(report);
}

function removeSite(index) {
  state.sites = state.sites.filter((_, i) => i !== index);
  state.selected = null;
  rescreen().catch(report);
}

function selectSite(site, focusMap = false) {
  if (state.mode === "2d" && focusMap) resetMap();
  state.selected = site.id;
  state.probe = null;
  showPoint(site, site.name);
  renderSites();
}

function showPoint(point, title) {
  const values = [title, measure(point.elevation_m, " m"), measure(point.slope_deg, "°") + " slope"];
  if (point.latitude != null && point.longitude != null) {
    values.push(point.latitude.toFixed(4) + ", " + point.longitude.toFixed(4));
  }
  get("map-hint").textContent = values.join(" · ");
}

function resetMap() {
  Object.assign(state, { zoom: 1, offsetX: 0, offsetY: 0, angle: -.18 });
  renderMap();
}

function flatSize() {
  const aspect = state.study ? state.study.columns * state.study.cell_m[0]
    / (state.study.rows * state.study.cell_m[1]) : 1;
  const fitWidth = Math.max(map.clientWidth, map.clientHeight * aspect);
  return [fitWidth * state.zoom, fitWidth * state.zoom / aspect];
}

function renderMap() {
  if (!map.clientWidth) return;
  const perspective = state.mode === "3d";
  const width = map.clientWidth;
  const height = map.clientHeight;
  const [flatWidth, flatHeight] = perspective ? [width, height] : flatSize();
  Object.assign(world.style, {
    left: (width - flatWidth) / 2 + (perspective ? 0 : state.offsetX) + "px",
    top: (height - flatHeight) / 2 + (perspective ? 0 : state.offsetY) + "px",
    width: flatWidth + "px", height: flatHeight + "px",
    right: "auto", bottom: "auto",
  });
  const project = perspective ? drawMesh(width, height) : (x, y) => [x * flatWidth, y * flatHeight];
  markerLayer.replaceChildren();
  if (!project) return;
  if (!perspective && state.transect.length === 2) {
    const [a, b] = state.transect.map(([x, y]) => project(x, y));
    const line = element("span", null, "transect");
    Object.assign(line.style, {
      left: a[0] + "px", top: a[1] + "px",
      width: Math.hypot(b[0] - a[0], b[1] - a[1]) + "px",
      transform: "rotate(" + Math.atan2(b[1] - a[1], b[0] - a[0]) + "rad)",
    });
    markerLayer.append(line);
    for (const [index, point] of [a, b].entries()) {
      const end = element("span", index ? "2" : "1", "transect-end");
      [end.style.left, end.style.top] = point.map((value) => value + "px");
      markerLayer.append(end);
    }
  }
  function place(node, x, y) {
    const position = project(x, y);
    if (!position) return;
    [node.style.left, node.style.top] = position.map((value) => value + "px");
    markerLayer.append(node);
  }
  if (state.probe) place(element("span", null, "probe"), ...state.probe);
  for (const site of state.screening?.sites ?? []) {
    const marker = element("button", site.id, "marker");
    marker.type = "button";
    marker.title = site.name;
    marker.setAttribute("aria-label", "Inspect " + site.name);
    marker.classList.toggle("selected", site.id === state.selected);
    marker.classList.add(site.status === "Within limits" ? "ok" : site.status === "No data" ? "nodata" : "review");
    marker.title = site.name + " · " + site.status;
    marker.onclick = () => selectSite(site);
    place(marker, site.x, site.y);
  }
}

function drawMesh(width, height) {
  const heights = state.mesh;
  if (!heights || !state.study) return null;
  const density = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * density);
  canvas.height = Math.round(height * density);
  const context = canvas.getContext("2d");
  context.scale(density, density);
  const rows = heights.length;
  const cols = heights[0].length;
  const min = state.study.min_m;
  const range = Math.max(1, state.study.max_m - min);
  const span = Math.min(width * .75, height * 1.06) * state.zoom;
  const eastWest = state.study.columns * state.study.cell_m[0];
  const northSouth = state.study.rows * state.study.cell_m[1];
  const maxLength = Math.max(eastWest, northSouth);
  const sin = Math.sin(state.angle);
  const cos = Math.cos(state.angle);
  function project(x, y, elevation) {
    const dx = (x - .5) * eastWest / maxLength;
    const dy = (y - .5) * northSouth / maxLength;
    const depth = dx * sin + dy * cos;
    return [width / 2 + (dx * cos - dy * sin) * span,
      height * .57 + (depth * .53 - ((elevation - min) / range - .35) * .31) * span, depth];
  }
  const vertices = heights.map((row, i) => row.map((z, j) =>
    z == null ? null : project(j / (cols - 1), i / (rows - 1), z)));
  const faces = [];
  for (let y = 0; y < rows - 1; y++) {
    for (let x = 0; x < cols - 1; x++) {
      const points = [vertices[y][x], vertices[y][x + 1], vertices[y + 1][x + 1], vertices[y + 1][x]];
      if (points.some((point) => !point)) continue;
      const z = heights[y][x];
      const south = heights[y + 1][x] ?? z;
      const east = heights[y][x + 1] ?? z;
      const sunlight = (south - east) / range;
      const light = Math.max(19, Math.min(80, 28 + (z - min) / range * 49 + sunlight * 145));
      faces.push({ points, light, depth: points.reduce((sum, point) => sum + point[2], 0) });
    }
  }
  faces.sort((a, b) => a.depth - b.depth);
  for (const { points, light } of faces) {
    context.beginPath();
    context.moveTo(...points[0].slice(0, 2));
    for (const point of points.slice(1)) context.lineTo(...point.slice(0, 2));
    context.closePath();
    context.fillStyle = "hsl(" + (191 - light * .67) + " 32% " + light + "%)";
    context.strokeStyle = context.fillStyle;
    context.lineWidth = .65;
    context.fill();
    context.stroke();
  }
  return (x, y) => {
    const z = heights[Math.round(y * (rows - 1))][Math.round(x * (cols - 1))];
    return z == null ? null : project(x, y, z).slice(0, 2);
  };
}

async function setMode(mode) {
  const revision = state.revision;
  if (state.draw) {
    state.transect = state.previousTransect;
    state.probe = null;
  }
  state.mode = mode;
  state.draw = false;
  state.placing = false;
  get("draw-profile").textContent = "Draw transect";
  get("flat").setAttribute("aria-pressed", mode === "2d");
  get("perspective").setAttribute("aria-pressed", mode === "3d");
  map.classList.toggle("is-3d", mode === "3d");
  canvas.hidden = mode !== "3d";
  get("map-image").hidden = mode !== "2d";
  get("north").hidden = mode !== "2d";
  document.querySelector(".legend").hidden = mode !== "2d";
  layerButtons.forEach((button) => { button.disabled = mode === "3d"; });
  get("map-hint").textContent = mode === "3d" ? "Drag to rotate terrain" : "Click terrain to inspect";
  resetMap();
  if (mode === "3d" && !state.mesh) {
    try {
      const mesh = await data("/api/mesh", { dataset: state.dataset });
      if (revision !== state.revision) return;
      state.mesh = mesh.heights_m;
      renderMap();
    } catch (error) {
      if (revision === state.revision && state.mode === "3d") {
        report(error);
        await setMode("2d");
      }
    }
  }
}

async function loadProfile() {
  const id = ++state.profileRequest;
  const revision = state.revision;
  const [[x1, y1], [x2, y2]] = state.transect;
  const profile = await data("/api/profile", { dataset: state.dataset, x1, y1, x2, y2 });
  if (id !== state.profileRequest || revision !== state.revision) return;
  const valid = profile.samples.map((sample) => sample.elevation_m).filter((value) => value != null);
  const chart = get("profile-chart");
  chart.replaceChildren();
  get("profile-distance").textContent = measure(profile.distance_m / 1000, " km");
  if (!valid.length) {
    chart.textContent = "No elevation samples along this transect.";
    return;
  }
  const min = Math.min(...valid);
  const range = Math.max(Math.max(...valid) - min, 1);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 300 55");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Elevation profile from " + measure(min, " m") + " to " + measure(Math.max(...valid), " m"));
  const path = document.createElementNS(svg.namespaceURI, "path");
  let penDown = false;
  const commands = profile.samples.map(({ elevation_m: z }, i) => {
    if (z == null) {
      penDown = false;
      return "";
    }
    const command = (penDown ? "L" : "M") + i * 300 / (profile.samples.length - 1)
      + " " + (45 - (z - min) / range * 39);
    penDown = true;
    return command;
  });
  path.setAttribute("d", commands.join(" "));
  path.setAttribute("vector-effect", "non-scaling-stroke");
  path.style.color = "#70d8ed";
  const cursor = document.createElementNS(svg.namespaceURI, "line");
  cursor.setAttribute("class", "profile-cursor");
  cursor.setAttribute("y1", "0");
  cursor.setAttribute("y2", "55");
  cursor.setAttribute("vector-effect", "non-scaling-stroke");
  cursor.style.display = "none";
  svg.append(path, cursor);
  const scale = element("div", null, "profile-scale");
  scale.append(element("span", legendValue(Math.max(...valid), "m")), element("span", legendValue(min, "m")));
  chart.append(scale, svg);
  const readout = get("profile-readout");
  readout.textContent = "Hover the profile to read it";
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const t = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width));
    const i = Math.round(t * (profile.samples.length - 1));
    const sample = profile.samples[i];
    cursor.setAttribute("x1", String(i * 300 / (profile.samples.length - 1)));
    cursor.setAttribute("x2", String(i * 300 / (profile.samples.length - 1)));
    cursor.style.display = "";
    readout.textContent = measure(sample.distance_m / 1000, " km") + " · " + legendValue(sample.elevation_m, "m");
  });
  svg.addEventListener("pointerleave", () => {
    cursor.style.display = "none";
    readout.textContent = "Hover the profile to read it";
  });
}

async function loadDataset(dataset) {
  const revision = ++state.revision;
  Object.assign(state, { dataset, study: null, screening: null, brief: null, mesh: null, draw: false,
    selected: null, probe: null, transect: [[.08, .64], [.84, .3]], sites: null, customSites: false,
    placing: false });
  if (state.imageUrl) {
    URL.revokeObjectURL(state.imageUrl);
    state.imageUrl = "";
    get("map-image").removeAttribute("src");
  }
  get("map-name").textContent = get("dataset").selectedOptions[0]?.textContent ?? "Terrain";
  get("crumb-dataset").textContent = get("map-name").textContent;
  map.classList.add("loading");
  get("map-source").textContent = "";
  get("legend-min").textContent = "—";
  get("legend-max").textContent = "—";
  get("legend-ramp").style.removeProperty("background");
  report(null);
  get("generate").disabled = true;
  get("site-list").replaceChildren(element("p", "Loading site evidence…"));
  get("profile-chart").replaceChildren();
  get("profile-distance").textContent = "";
  get("profile-readout").textContent = "";
  for (const key of ["elevation-range", "analysis-area", "mean-slope", "grid-resolution", "projection"]) {
    get(key).textContent = "—";
  }
  updateBrief();
  await setMode("2d");
  const params = { dataset, slope: get("slope").value, roughness: get("roughness").value };
  if (!get("brief-form").checkValidity()) Object.assign(params, { slope: 18, roughness: 15 });
  try {
    const [study, screening] = await Promise.all([
      data("/api/overview", { dataset }), data("/api/screen", params),
    ]);
    if (revision !== state.revision) return;
    Object.assign(state, { study, screening,
      sites: screening.sites.map(({ name, x, y }) => ({ name, x, y })) });
    updateStudy();
    renderSites();
    await Promise.all([loadLayer(), loadProfile()]);
  } catch (error) {
    if (revision !== state.revision) return;
    get("site-list").replaceChildren(element("p", "Site evidence is unavailable."));
    report(error);
  } finally {
    if (revision === state.revision) get("generate").disabled = !state.study;
  }
}

function renderStats() {
  const box = get("brief-stats");
  const sites = state.brief?.screening.sites ?? [];
  box.hidden = !sites.length;
  box.replaceChildren();
  if (!sites.length) return;
  const count = (status) => sites.filter((site) => site.status === status).length;
  const ok = count("Within limits");
  const bar = element("div", null, "stat-bar");
  for (const site of sites) {
    const tone = site.status === "Within limits" ? "ok" : site.status === "No data" ? "nodata" : "review";
    const segment = element("span", site.id, tone);
    segment.title = site.name + " · " + site.status;
    bar.append(segment);
  }
  const line = element("p");
  line.append(element("strong", ok + " of " + sites.length), " sites within limits · "
    + measure(state.brief.screening.eligible_km2, " km²") + " of qualifying terrain");
  box.append(line, bar);
}

const fixed = (values, digits = 2) => values.map((value) => value.toFixed(digits)).join(", ");

/** One line per MCP call, in the user's terms rather than raw JSON. */
function describeCall({ tool, arguments: args }) {
  const name = state.datasetNames[args.dataset] ?? args.dataset;
  const limits = args.slope_limit == null ? ""
    : "slope ≤ " + format.format(args.slope_limit) + "° · roughness ≤ " + format.format(args.roughness_limit) + " m";
  switch (tool) {
    case "list_terrain_datasets": return "available elevation datasets";
    case "describe_terrain": return "terrain summary · " + name;
    case "screen_survey_sites": return (args.sites ? args.sites + " candidate sites" : "3 reference sites") + " · " + limits;
    case "render_terrain_layer": return args.layer + " layer" + (args.layer === "screening" ? " · " + limits : "");
    case "inspect_terrain_point": return "map point " + fixed([args.x, args.y], 3);
    case "sample_elevation_profile": return "transect (" + fixed(args.start) + ") → (" + fixed(args.end) + ")";
    case "sample_terrain_mesh": return "3D elevation mesh · " + name;
    default: return Object.entries(args).map(([key, value]) => key + " " + value).join(" · ");
  }
}

function callRow(call, tag = "li") {
  const row = element(tag, null, call.ok ? "ok" : "error");
  row.title = call.ok ? "Completed" : "Failed";
  row.append(element("code", call.tool), element("span", describeCall(call)), element("em", format.format(call.ms) + " ms"));
  return row;
}

function renderTrail(result) {
  const trail = get("trail");
  const calls = result?.trace ?? [];
  trail.hidden = !calls.length;
  trail.replaceChildren();
  if (!calls.length) return;
  const head = element("div", null, "trail-head");
  const total = calls.reduce((sum, call) => sum + call.ms, 0);
  head.append(element("h4", "Evidence trail"), element("span", calls.length + " MCP calls · " + format.format(total) + " ms"));
  const list = element("ol");
  list.append(...calls.map((call) => callRow(call)));
  trail.append(head, list, element("p",
    "Each figure in this brief comes from the tool calls above. TerraSense recommends; the decision is yours after field checks.",
    "trail-note"));
}

function updateBrief() {
  const result = state.brief;
  get("brief-mode").textContent = (result?.mode ?? "Local MCP").toUpperCase();
  get("export").hidden = !result;
  get("result-label").textContent = result
    ? measure(result.screening.eligible_pct, "%") + " of terrain within limits"
    : state.customSites ? "Candidate sites" : "Reference sites";
  renderStats();
  renderTrail(result);
  const output = get("narrative");
  output.hidden = !result;
  output.replaceChildren();
  if (!result) return;
  const steps = element("ol");
  steps.append(...result.next_steps.map((step) => element("li", step)));
  output.append(element("h3", result.headline), element("p", result.summary), steps,
    element("p", result.screening.limitations));
  if (result.notice) output.append(element("p", result.notice, "notice"));
}

get("brief-form").onsubmit = async (event) => {
  event.preventDefault();
  const revision = state.revision;
  const button = get("generate");
  button.disabled = true;
  button.querySelector("span").textContent = "Building brief…";
  report(null);
  const payload = {
    dataset: state.dataset, objective: get("objective").value, slope: Number(get("slope").value),
    roughness: Number(get("roughness").value), api_key: state.apiKey || null,
  };
  if (state.customSites) payload.sites = state.sites;
  try {
    const result = await data("/api/brief", {}, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    if (revision !== state.revision) return;
    Object.assign(state, { brief: result, screening: result.screening });
    renderSites();
    updateBrief();
    if (state.layer === "screening") await loadLayer();
  } catch (error) {
    if (revision === state.revision) report(error);
  } finally {
    button.querySelector("span").textContent = "Generate decision brief";
    if (revision === state.revision) button.disabled = false;
  }
};

function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = element("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function reportMarkdown(brief) {
  const study = brief.overview;
  const screening = brief.screening;
  const cell = (value) => value == null ? "—" : String(value);
  const lines = [
    "# " + brief.headline, "",
    "TerraSense brief · " + new Date().toLocaleString() + " · " + brief.mode, "",
    brief.summary, "",
    "## Brief", "",
    "| | |", "| --- | --- |",
    "| Objective | " + brief.objective + " |",
    "| Dataset | " + study.name + (study.synthetic ? " (synthetic)" : "") + " |",
    "| Source | " + study.source + ", " + study.crs + " |",
    "| Area | " + cell(study.area_km2) + " km² at " + study.cell_m.join(" × ") + " m |",
    "| Limits | slope ≤ " + screening.slope_limit_deg + "°, roughness ≤ " + screening.roughness_limit_m + " m |",
    "| Terrain within limits | " + cell(screening.eligible_pct) + "% (" + cell(screening.eligible_km2) + " km²) |", "",
    "## Sites", "",
    "| Site | Status | Elevation (m) | Slope (°) | Roughness (m) | Latitude | Longitude |",
    "| --- | --- | --- | --- | --- | --- | --- |",
    ...screening.sites.map((s) => "| " + [s.name, s.status, s.elevation_m, s.slope_deg, s.roughness_m,
      s.latitude, s.longitude].map(cell).join(" | ") + " |"), "",
    "## Next steps", "",
    ...brief.next_steps.map((step, i) => (i + 1) + ". " + step), "",
    "## Evidence trail", "",
    "The MCP tool calls this brief was built from:", "",
    ...(brief.trace ?? []).map((call) => "- `" + call.tool + "`: " + describeCall(call) + " (" + format.format(call.ms) + " ms"
      + (call.ok ? "" : ", failed") + ")"), "",
    "## Method and limits", "",
    screening.method, "", screening.limitations, "",
  ];
  return lines.join("\n");
}

get("export-json").onclick = () => {
  if (state.brief) download("terrasense-brief.json", JSON.stringify(state.brief, null, 2), "application/json");
};
get("export-report").onclick = () => {
  if (state.brief) download("terrasense-brief.md", reportMarkdown(state.brief), "text/markdown");
};
get("add-site").onclick = async () => {
  if (!state.study) return;
  if (state.placing) {
    state.placing = false;
    get("map-hint").textContent = "Click terrain to inspect";
  } else {
    if (state.mode === "3d") await setMode("2d");
    if (state.draw) get("draw-profile").click();
    state.placing = true;
    get("map-hint").textContent = "Click the map to place a site";
    map.scrollIntoView({ block: "nearest" });
  }
  renderSites();
};
get("reset-sites").onclick = () => {
  state.sites = state.screening ? null : state.sites;
  state.customSites = false;
  state.selected = null;
  rescreen().then(() => {
    state.sites = state.screening.sites.map(({ name, x, y }) => ({ name, x, y }));
  }).catch(report);
};
for (const id of ["slope", "roughness"]) {
  get(id).addEventListener("change", () => {
    if (state.study && get("brief-form").checkValidity()) rescreen().catch(report);
  });
}

function mapClick(event) {
  if (!state.study || state.mode !== "2d") return;
  const bounds = world.getBoundingClientRect();
  const x = (event.clientX - bounds.left) / bounds.width;
  const y = (event.clientY - bounds.top) / bounds.height;
  if (x < 0 || x > 1 || y < 0 || y > 1) return;
  if (state.placing) {
    placeSite(x, y);
    return;
  }
  if (state.draw) {
    state.transect.push([x, y]);
    state.probe = [x, y];
    if (state.transect.length === 2) {
      state.draw = false;
      get("draw-profile").textContent = "Draw transect";
      get("map-hint").textContent = "Transect selected";
      loadProfile().catch(report);
    } else {
      get("map-hint").textContent = "Click the transect end point";
    }
    renderMap();
    return;
  }
  const id = ++state.pointRequest;
  const revision = state.revision;
  data("/api/point", { dataset: state.dataset, x, y }).then((point) => {
    if (id !== state.pointRequest || revision !== state.revision) return;
    state.probe = [x, y];
    state.selected = null;
    showPoint(point, "Map point");
    renderSites();
  }).catch(report);
}

let drag;
map.addEventListener("pointerdown", (event) => {
  if (event.button !== 0 || event.target.closest("button")) return;
  drag = { x: event.clientX, y: event.clientY, moved: false };
  map.setPointerCapture(event.pointerId);
});
map.addEventListener("pointermove", (event) => {
  if (!drag) return;
  const x = event.clientX - drag.x;
  const y = event.clientY - drag.y;
  if (!drag.moved && Math.hypot(x, y) < 4) return;
  drag = { x: event.clientX, y: event.clientY, moved: true };
  if (state.mode === "3d") state.angle += x * .008;
  if (state.mode === "2d") {
    const [width, height] = flatSize();
    const limitX = Math.max(0, (width - map.clientWidth) / 2);
    const limitY = Math.max(0, (height - map.clientHeight) / 2);
    state.offsetX = Math.max(-limitX, Math.min(limitX, state.offsetX + x));
    state.offsetY = Math.max(-limitY, Math.min(limitY, state.offsetY + y));
  }
  renderMap();
});
map.addEventListener("pointerup", (event) => {
  if (drag && !drag.moved) mapClick(event);
  drag = null;
});
map.addEventListener("pointercancel", () => { drag = null; });
new ResizeObserver(renderMap).observe(map);

get("flat").onclick = () => setMode("2d");
get("perspective").onclick = () => setMode("3d");
get("reset").onclick = resetMap;
function zoom(factor) {
  state.zoom = Math.min(4, Math.max(.45, state.zoom * factor));
  const [width, height] = flatSize();
  const x = Math.max(0, (width - map.clientWidth) / 2);
  const y = Math.max(0, (height - map.clientHeight) / 2);
  state.offsetX = Math.max(-x, Math.min(x, state.offsetX));
  state.offsetY = Math.max(-y, Math.min(y, state.offsetY));
  renderMap();
}
get("zoom-in").onclick = () => zoom(1.24);
get("zoom-out").onclick = () => zoom(1 / 1.24);
get("draw-profile").onclick = async () => {
  if (!state.study) return;
  if (state.draw) {
    state.draw = false;
    state.transect = state.previousTransect;
    state.probe = null;
    get("draw-profile").textContent = "Draw transect";
    get("map-hint").textContent = "Click terrain to inspect";
  } else {
    if (state.mode === "3d") await setMode("2d");
    state.placing = false;
    state.draw = true;
    state.previousTransect = state.transect;
    state.transect = [];
    get("draw-profile").textContent = "Cancel transect";
    get("map-hint").textContent = "Click the transect start point";
    map.scrollIntoView({ block: "nearest" });
  }
  renderMap();
};
get("dataset").onchange = (event) => loadDataset(event.target.value);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || document.querySelector("dialog[open]")) return;
  if (state.placing) get("add-site").click();
  else if (state.draw) get("draw-profile").click();
});
for (const button of layerButtons) {
  button.onclick = () => {
    state.layer = button.dataset.layer;
    loadLayer().catch(report);
  };
}

const keyDialog = get("api-dialog");
const keyInput = get("api-input");
function openKeySettings() {
  keyInput.value = state.apiKey;
  keyDialog.showModal();
}
get("key-nav").onclick = openKeySettings;
get("key-button").onclick = openKeySettings;
function setKey(key) {
  state.apiKey = key;
  keyInput.value = "";
  get("key-button").querySelector("span").textContent = key ? "API key set" : "API key";
  keyDialog.close();
}
get("key-form").onsubmit = (event) => {
  event.preventDefault();
  setKey(keyInput.value.trim());
};
keyDialog.addEventListener("close", () => { keyInput.value = ""; });
get("clear-key").onclick = () => setKey("");
const toolsDialog = get("tools-dialog");
const tabs = [...toolsDialog.querySelectorAll("[role=tab]")];
function showTab(tab) {
  for (const other of tabs) {
    other.setAttribute("aria-selected", other === tab);
    get(other.getAttribute("aria-controls")).hidden = other !== tab;
  }
  if (tab.id === "tab-activity") pollActivity().catch(() => {});
}
for (const tab of tabs) tab.onclick = () => showTab(tab);
get("tools-nav").onclick = () => {
  showTab(tabs[0]);
  toolsDialog.showModal();
};

const activityRows = [];
async function pollActivity() {
  const { calls } = await data("/api/activity", { after: state.lastCall });
  if (!calls.length) return;
  state.lastCall = calls[0].id;
  state.calls += calls.length;
  const count = get("call-count");
  count.hidden = false;
  count.textContent = state.calls;
  const list = get("activity-list");
  const rows = calls.map((call) => {
    const row = callRow(call);
    const time = element("time", new Date(call.at * 1000).toLocaleTimeString());
    time.dateTime = new Date(call.at * 1000).toISOString();
    row.prepend(time);
    if (activityRows.length) row.classList.add("fresh");
    return row;
  });
  activityRows.unshift(...rows);
  activityRows.splice(60).forEach((row) => row.remove());
  list.prepend(...rows);
}
setInterval(() => { if (!document.hidden) pollActivity().catch(() => {}); }, 1500);

get("connect-config").textContent = JSON.stringify({ mcpServers: { terrasense: {
  command: "C:/path/to/python.exe", args: ["-m", "terrasense.mcp_server"], cwd: "C:/path/to/Atlas-TerraSense-RTM",
} } }, null, 2);
get("copy-config").onclick = async () => {
  const label = get("copy-config").querySelector("span");
  try {
    await navigator.clipboard.writeText(get("connect-config").textContent);
    label.textContent = "Copied";
  } catch {
    label.textContent = "Select the text to copy";
  }
  setTimeout(() => { label.textContent = "Copy configuration"; }, 1800);
};
for (const close of document.querySelectorAll("[data-close]")) {
  close.onclick = () => close.closest("dialog").close();
}
for (const link of document.querySelectorAll("nav a")) {
  link.onclick = () => {
    document.querySelector("nav a.active").classList.remove("active");
    link.classList.add("active");
  };
}

async function start() {
  try {
    const session = await data("/api/session");
    get("connection-dot").classList.add("ready");
    get("connection-title").textContent = "MCP connected";
    get("dataset").replaceChildren(...session.datasets.map(({ id, name }) => new Option(name, id)));
    state.datasetNames = Object.fromEntries(session.datasets.map(({ id, name }) => [id, name]));
    get("tools-title").textContent = "MCP tools · " + session.tools.length;
    const tools = session.tools.map((tool) => {
      const details = element("details");
      const inputs = Object.keys(tool.inputSchema.properties ?? {});
      details.append(element("summary", tool.title ?? tool.name), element("p", tool.description),
        element("code", tool.name + "(" + inputs.join(", ") + ")"));
      return details;
    });
    get("tool-list").replaceChildren(...tools);
    await loadDataset(get("dataset").value);
  } catch (error) {
    get("connection-title").textContent = "MCP unavailable";
    get("tool-list").textContent = "No MCP tools are available.";
    get("generate").disabled = true;
    report(error);
  }
}

start();
