"use strict";

const byId = (id) => document.getElementById(id);
const form = byId("trip-form");
const originInput = byId("origin");
const destinationInput = byId("destination");
const submitButton = byId("submit-plan");
const routePicker = byId("route-picker");
const places = window.SpotterPlaces;
const swapButton = byId("swap-locations");
const startingFuel = byId("starting-fuel");
const startingPriceInput = byId("starting-price");
const workspace = byId("workspace");
const status = byId("trip-status");
const fitButton = byId("fit-route");
const expandButton = byId("expand-map");
const retryButton = byId("retry-map");
const stopList = byId("fuel-stops");
const mapContainer = byId("route-map");
const preview = byId("route-preview");
const mapSubtitle = byId("map-subtitle");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const recentKey = "spotter:recent-trips:" + form.dataset.routeMode;

places.attach(form);

const distanceFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const gallonFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 3 });
const priceFormat = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 3 });
const cashFormat = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const miles = (value) => distanceFormat.format(value) + " mi";
const gallons = (value) => value > 0 && value < 0.001 ? "<0.001 gal" : gallonFormat.format(value) + " gal";
const cash = (value) => cashFormat.format(Number(value));

const markerElements = new Map();
const stopButtons = new Map();
let plan = null;
let lastPlanned = "";
let selectedStop = null;
let pending = false;
let mapLibrary;
let routeMap;
let mapReady = false;
let mapFailed = false;
let mapMarkers = [];
let mapLoadTimer;
let mapAttempt = 0;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svgElement(tag, attributes) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

function readLocation(value) {
  if (typeof value !== "string") return value;
  const pair = value.match(/^([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*,\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))$/);
  return pair ? { latitude: Number(pair[1]), longitude: Number(pair[2]) } : value;
}

function tripPayload() {
  const payload = {
    origin: readLocation(places.read(originInput)),
    destination: readLocation(places.read(destinationInput)),
    starting_fuel_gallons: startingFuel.valueAsNumber,
  };
  const startingPrice = startingPriceInput.value.trim();
  if (startingPrice) payload.starting_fuel_price_per_gallon_usd = startingPrice;
  return payload;
}

function setBusy(isBusy) {
  pending = isBusy;
  submitButton.disabled = isBusy;
  for (const option of routePicker.querySelectorAll("button")) option.disabled = isBusy;
  swapButton.disabled = isBusy;
  for (const field of [originInput, destinationInput, startingFuel, startingPriceInput]) {
    field.readOnly = isBusy;
  }
  submitButton.firstElementChild.textContent = isBusy ? "Planning…" : "Plan trip";
  workspace.setAttribute("aria-busy", String(isBusy));
  if (isBusy) {
    places.closeAll();
    routePicker.open = false;
    status.textContent = "Planning your trip.";
  }
  updateMapSubtitle();
}

function clearProblem() {
  byId("trip-problem").hidden = true;
  for (const field of [originInput, destinationInput]) {
    field.removeAttribute("aria-invalid");
    field.setAttribute("aria-describedby", "location-help");
  }
}

function showProblem(problem) {
  byId("problem-title").textContent = problem.title || "Trip planning failed";
  let detail = problem.detail || "Try again in a moment.";
  if (problem.furthest_route_mile !== undefined) {
    detail += " Furthest reachable point: " + miles(problem.furthest_route_mile) + " from the origin.";
  }
  if (plan) detail += " The route below is the last successful plan.";
  if (problem.request_id) detail += " Request " + problem.request_id + ".";
  byId("problem-detail").textContent = detail;
  const suggestions = byId("problem-suggestions");
  suggestions.replaceChildren();
  const field = { origin: originInput, destination: destinationInput }[problem.field];
  if (field) {
    field.setAttribute("aria-invalid", "true");
    field.setAttribute("aria-describedby", "location-help problem-detail");
  }
  if (field && Array.isArray(problem.alternatives)) {
    const labelCounts = new Map();
    for (const place of problem.alternatives) {
      labelCounts.set(place.label, (labelCounts.get(place.label) ?? 0) + 1);
    }
    for (const place of problem.alternatives) {
      const ambiguous = place.requires_coordinates || labelCounts.get(place.label) > 1;
      const { latitude, longitude } = place.coordinates;
      const text = ambiguous ? `${place.label} (${latitude.toFixed(5)}, ${longitude.toFixed(5)})` : place.label;
      const suggestion = element("button", "", text);
      suggestion.type = "button";
      suggestion.addEventListener("click", () => {
        places.select(field, { ...place, requires_coordinates: ambiguous }, { focus: true });
        clearProblem();
        form.requestSubmit();
      });
      suggestions.append(suggestion);
    }
  }
  const alert = byId("trip-problem");
  alert.hidden = false;
  alert.focus();
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (pending) return;
  clearProblem();
  const payload = tripPayload();
  const body = JSON.stringify(payload);
  const headers = { "Content-Type": "application/json", "Accept": "application/json, application/problem+json" };
  const token = form.elements.namedItem("csrfmiddlewaretoken");
  if (token) headers["X-CSRFToken"] = token.value;

  setBusy(true);
  try {
    const response = await fetch("/api/v1/trip-plans", {
      method: "POST",
      credentials: "same-origin",
      headers,
      body,
    });
    const result = await response.json();
    if (response.ok) {
      lastPlanned = body;
      renderPlan(result);
      rememberTrip(result, payload);
      const count = result.fuel_stops.length;
      status.textContent = count ? "Trip ready. " + count + (count === 1 ? " fuel stop." : " fuel stops.")
        : "Trip ready. No fuel stops needed.";
    } else {
      status.textContent = "";
      showProblem(result);
    }
  } catch {
    status.textContent = "";
    showProblem({
      title: "Couldn’t load a trip plan",
      detail: "Check the planner connection and try again.",
    });
  } finally {
    setBusy(false);
  }
});

let recents = readRecents();
renderRecents();

function readRecents() {
  try {
    const routes = JSON.parse(sessionStorage.getItem(recentKey));
    if (Array.isArray(routes)) {
      return routes.filter((route) => typeof route?.origin === "string"
        && typeof route.destination === "string").slice(0, 4);
    }
  } catch {
    // Keep the current page usable if browser storage is unavailable.
  }
  return [];
}

function renderRecents() {
  byId("recent-routes").hidden = recents.length === 0;
  byId("recent-route-buttons").replaceChildren(...recents.map(({ origin, destination }) => {
    const option = element("button", "route-option", origin + " → " + destination);
    option.type = "button";
    option.dataset.origin = origin;
    option.dataset.destination = destination;
    option.disabled = pending;
    return option;
  }));
}

function rememberTrip(result, payload) {
  if (typeof payload.origin !== "string" || typeof payload.destination !== "string"
      || result.origin.method !== "census_place" || result.destination.method !== "census_place") return;
  const origin = result.origin.label;
  const destination = result.destination.label;
  recents = [{ origin, destination }, ...recents.filter((route) =>
    route.origin !== origin || route.destination !== destination)].slice(0, 4);
  try {
    sessionStorage.setItem(recentKey, JSON.stringify(recents));
  } catch {
    // The recents remain available until the page is closed or reloaded.
  }
  renderRecents();
}

routePicker.addEventListener("click", (event) => {
  const option = event.target.closest("button[data-origin]");
  if (!option || pending) return;
  originInput.value = option.dataset.origin;
  destinationInput.value = option.dataset.destination;
  places.refresh(originInput);
  places.refresh(destinationInput);
  routePicker.open = false;
  clearProblem();
  submitButton.focus();
  if (option.hasAttribute("data-preset")) {
    startingFuel.value = "50";
    startingPriceInput.value = "";
    updateFuelSetting();
    form.requestSubmit();
  } else {
    updateMapSubtitle();
    status.textContent = "Recent trip loaded. Select Plan trip to calculate it.";
  }
});

document.addEventListener("pointerdown", (event) => {
  if (!routePicker.contains(event.target)) routePicker.open = false;
});
routePicker.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && routePicker.open) {
    routePicker.open = false;
    routePicker.querySelector("summary").focus();
  }
});
routePicker.addEventListener("focusout", (event) => {
  if (!routePicker.contains(event.relatedTarget)) routePicker.open = false;
});

swapButton.addEventListener("click", () => {
  places.swap(originInput, destinationInput);
  clearProblem();
  updateMapSubtitle();
  status.textContent = "Origin and destination swapped.";
});

function updateFuelSetting() {
  byId("fuel-setting-value").textContent = Number.isFinite(startingFuel.valueAsNumber)
    ? gallons(startingFuel.valueAsNumber) : "—";
}

startingFuel.addEventListener("input", updateFuelSetting);
for (const input of [originInput, destinationInput]) {
  input.addEventListener("input", () => {
    if (input.hasAttribute("aria-invalid")) clearProblem();
  });
  input.addEventListener("change", () => {
    if (input.hasAttribute("aria-invalid")) clearProblem();
  });
}
form.addEventListener("input", updateMapSubtitle);
form.addEventListener("change", updateMapSubtitle);

form.addEventListener("invalid", (event) => {
  const settings = event.target.closest(".fuel-settings");
  if (settings) settings.open = true;
}, true);

function renderPlan(result) {
  plan = result;
  selectedStop = null;
  workspace.classList.add("has-plan");
  expandButton.hidden = false;
  byId("trip-summary").hidden = false;
  const origin = typeof places.read(originInput) === "object" ? originInput.value : result.origin.label;
  const destination = typeof places.read(destinationInput) === "object" ? destinationInput.value : result.destination.label;
  byId("summary-route").textContent = origin + " → " + destination;
  byId("metric-distance").textContent = miles(result.route.distance_miles);
  byId("metric-drive-time").textContent = driveTime(result.route.duration_seconds);
  byId("metric-fuel").textContent = gallons(result.fuel.fuel_consumed_gallons);
  byId("metric-cost").textContent = cash(result.fuel.fuel_purchase_cost_usd);
  const hasValuation = result.fuel.trip_fuel_cost_usd !== null;
  byId("valuation").hidden = !hasValuation;
  if (hasValuation) byId("metric-valuation").textContent = cash(result.fuel.trip_fuel_cost_usd);
  byId("metric-stops").textContent = result.fuel_stops.length;
  byId("stop-count").textContent = result.fuel_stops.length;
  byId("stop-count").hidden = result.fuel_stops.length === 0;
  byId("stops-empty").hidden = result.fuel_stops.length > 0;
  byId("stops-empty").textContent = "No fuel stop needed. The starting tank covers this trip.";
  stopList.hidden = result.fuel_stops.length === 0;
  stopButtons.clear();
  stopList.replaceChildren(...result.fuel_stops.map((stop, index) =>
    renderStop(stop, index === result.fuel_stops.length - 1)));

  renderDetails(result);
  byId("map-placeholder").hidden = true;
  renderPreview(result.map);
  if (mapReady) {
    try {
      renderInteractiveMap();
    } catch {
      failMap();
    }
  } else {
    showPreview();
    if (!mapFailed) initializeMap();
  }
}

function renderStop(stop, last) {
  const item = element("li", "stop-entry");
  const button = element("button", "stop-button");
  button.type = "button";
  button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", () => selectStop(stop.number, "list"));
  stopButtons.set(stop.number, button);

  const info = element("span");
  info.append(
    element("strong", "stop-name", stop.name),
    element("span", "stop-address", [stop.address, stop.city, stop.state].filter(Boolean).join(", ")),
    element("span", "stop-mile", "Mile " + distanceFormat.format(stop.trip_mile) + " · "
      + miles(stop.miles_to_next_purchase_or_destination) + (last ? " to destination" : " to stop " + (stop.number + 1))),
    element("span", "stop-tank", "Arrive with " + gallons(stop.arrival_gallons)
      + " · Leave with " + gallons(stop.departure_gallons)),
  );
  const amounts = element("span", "stop-cost-line");
  const purchase = element("span", "", "Buy " + gallons(stop.gallons_purchased) + " at $"
    + priceFormat.format(Number(stop.price_per_gallon_usd)) + "/gal");
  purchase.title = "Exact price $" + stop.price_per_gallon_usd + " per gallon";
  amounts.append(
    purchase,
    element("strong", "", cash(stop.subtotal_usd)),
  );
  button.append(element("span", "stop-number", stop.number), info, amounts);
  item.append(button);
  return item;
}

function driveTime(seconds) {
  const minutes = Math.round(seconds / 60);
  return minutes >= 60 ? Math.floor(minutes / 60) + " hr " + (minutes % 60) + " min" : minutes + " min";
}

function renderDetails(result) {
  byId("plan-details").hidden = false;
  const requestDetails = [
    ["Routing calls", result.search.routing_calls],
    ["Station candidates", result.search.shortlisted_station_count + " of " + result.search.corridor_station_count],
    ["Starting fuel", gallons(result.vehicle.starting_fuel_gallons)],
    ["Fuel purchased", gallons(result.fuel.fuel_purchased_gallons)],
    ["Ending fuel", gallons(result.fuel.ending_fuel_gallons)],
    ["Base route", miles(result.route.base_distance_miles)],
    ["Drive time estimate", driveTime(result.route.duration_seconds)],
    ["Request ID", result.request_id],
  ];
  byId("plan-detail-values").replaceChildren(...requestDetails.map(([label, value]) => {
    const group = element("div");
    group.append(element("dt", "", label), element("dd", "", value));
    return group;
  }));
  const legTable = byId("route-legs");
  legTable.hidden = result.route.legs.length === 0;
  const stopNumberById = new Map(result.fuel_stops.map((stop) => [stop.station_id, stop.number]));
  const label = (point) => ({
    origin: "Origin",
    destination: "Destination",
    via: "Via point",
    fuel_stop: "Stop " + stopNumberById.get(point.station_id),
  })[point.kind];
  const rows = result.route.legs.map((leg) => {
    const row = element("tr");
    row.append(...[
      label(leg.from), label(leg.to), distanceFormat.format(leg.distance_miles),
      gallonFormat.format(leg.fuel_at_departure_gallons), gallonFormat.format(leg.fuel_at_arrival_gallons),
    ].map((value) => element("td", "", value)));
    return row;
  });
  legTable.tBodies[0].replaceChildren(...rows);
}

function routeCoordinates(geojson) {
  return geojson.features.find((feature) => feature.properties.kind === "route").geometry.coordinates;
}

function pointFeatures(geojson) {
  return geojson.features.filter((feature) => feature.geometry.type === "Point");
}

function markerLabel(marker) {
  if (marker.kind === "fuel_stop") return String(marker.stop_number);
  return marker.kind === "origin" ? "A" : "B";
}

function fitRoute() {
  if (!plan || !mapReady) return;
  const coordinates = routeCoordinates(plan.map);
  const bounds = new window.maplibregl.LngLatBounds();
  for (const point of coordinates) bounds.extend(point);
  for (const point of pointFeatures(plan.map)) bounds.extend(point.geometry.coordinates);
  routeMap.resize();
  const padding = Math.min(52, Math.max(24, Math.round(mapContainer.clientWidth / 9)));
  routeMap.fitBounds(bounds, { padding, maxZoom: 13, duration: reducedMotion.matches ? 0 : 320 });
}

fitButton.addEventListener("click", fitRoute);

expandButton.addEventListener("click", () => {
  const expanded = workspace.classList.toggle("map-expanded");
  expandButton.setAttribute("aria-pressed", String(expanded));
  expandButton.textContent = expanded ? "Restore layout" : "Expand map";
  requestAnimationFrame(fitRoute);
});

retryButton.addEventListener("click", initializeMap);

function markerOffsets(features) {
  const groups = new Map();
  const keys = features.map(({ geometry }) => geometry.coordinates.join(","));
  for (const key of keys) groups.set(key, (groups.get(key) || 0) + 1);
  const used = new Map();
  return keys.map((key) => {
    const index = used.get(key) || 0;
    used.set(key, index + 1);
    return (index - (groups.get(key) - 1) / 2) * 27;
  });
}

function renderPreview(geojson) {
  const width = 720;
  const height = 400;
  const line = routeCoordinates(geojson);
  const features = pointFeatures(geojson);
  const offsets = markerOffsets(features);
  const firstLongitude = line[0][0];
  function mercator([longitude, latitude]) {
    const shortLongitude = firstLongitude + (((longitude - firstLongitude + 540) % 360) - 180);
    const radians = Math.max(-85, Math.min(85, latitude)) * Math.PI / 180;
    return [shortLongitude, -180 / Math.PI * Math.log(Math.tan(Math.PI / 4 + radians / 2))];
  }
  const linePoints = line.map(mercator);
  const markers = features.map((feature) => mercator(feature.geometry.coordinates));
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const [x, y] of [...linePoints, ...markers]) {
    minX = Math.min(minX, x);
    maxX = Math.max(maxX, x);
    minY = Math.min(minY, y);
    maxY = Math.max(maxY, y);
  }
  const scale = Math.min((width - 100) / (maxX - minX || 1), (height - 100) / (maxY - minY || 1));
  const project = ([x, y]) => [
    (width / 2 + (x - (minX + maxX) / 2) * scale).toFixed(1),
    (height / 2 + (y - (minY + maxY) / 2) * scale).toFixed(1),
  ];
  const svg = svgElement("svg", {
    viewBox: "0 0 " + width + " " + height,
    role: "img",
    "aria-label": "Route preview with origin A, destination B, and numbered fuel stops",
  });
  const path = linePoints.map(project).map((point, index) => (index ? "L" : "M") + point.join(",")).join(" ");
  svg.append(
    svgElement("path", { d: path, class: "route-trace-outline" }),
    svgElement("path", { d: path, class: "route-trace" }),
  );
  features.forEach((feature, index) => {
    const marker = feature.properties;
    const [x, y] = project(markers[index]);
    const group = svgElement("g", {
      class: "preview-marker " + marker.kind,
      transform: "translate(" + (Number(x) + offsets[index]) + "," + y + ")",
    });
    if (marker.kind === "fuel_stop") group.dataset.stop = marker.stop_number;
    const text = svgElement("text", {});
    text.textContent = markerLabel(marker);
    group.append(svgElement("circle", { r: 15 }), text);
    svg.append(group);
  });
  preview.replaceChildren(svg);
}

function showPreview() {
  preview.hidden = !plan;
  mapContainer.classList.remove("is-visible");
  mapContainer.setAttribute("aria-hidden", "true");
  fitButton.hidden = true;
  retryButton.hidden = !mapFailed;
  updateMapSubtitle();
}

function updateMapSubtitle() {
  if (!plan) return;
  const hasDraft = !pending && JSON.stringify(tripPayload()) !== lastPlanned;
  workspace.classList.toggle("has-draft", hasDraft);
  if (pending) {
    mapSubtitle.textContent = "Planning a new trip. Showing the previous route.";
  } else if (hasDraft) {
    mapSubtitle.textContent = "Trip inputs changed. Plan again to update the route.";
  } else if (mapReady) {
    mapSubtitle.textContent = plan.fuel_stops.length
      ? "Select a stop on the map or in the itinerary."
      : "Origin A and destination B.";
  } else {
    mapSubtitle.textContent = mapFailed
      ? "Basemap unavailable. Showing the route preview."
      : "Showing the route preview while the basemap loads.";
  }
}

function loadMapLibrary() {
  if (!mapLibrary) {
    const versionRoot = "https://cdn.jsdelivr.net/npm/maplibre-gl@5.6.0/dist/";
    const stylesheet = element("link");
    stylesheet.rel = "stylesheet";
    stylesheet.href = versionRoot + "maplibre-gl.css";
    stylesheet.integrity = "sha384-Nq6PQ+9vJPvw7U/VfDELyrWoGQMsy0gi6QShhaSrGzkpF5KkM40csg2leky+YMTd";
    stylesheet.crossOrigin = "anonymous";
    const script = element("script");
    script.src = versionRoot + "maplibre-gl.js";
    script.async = true;
    script.integrity = "sha384-GfxBM9x46BaAFxtCq39Fxir8fNZ4VDnwgfi6Kzi5/F1tAFsm0amuuV8kd+Pxzuf/";
    script.crossOrigin = "anonymous";
    function whenLoaded(asset) {
      return new Promise((resolve, reject) => {
        asset.addEventListener("load", resolve, { once: true });
        asset.addEventListener("error", reject, { once: true });
      });
    }
    mapLibrary = Promise.all([whenLoaded(stylesheet), whenLoaded(script)]).catch((error) => {
      stylesheet.remove();
      script.remove();
      mapLibrary = undefined;
      throw error;
    });
    document.head.append(stylesheet, script);
  }
  return mapLibrary;
}

async function initializeMap() {
  if (mapLoadTimer !== undefined || routeMap) return;
  const attempt = ++mapAttempt;
  mapFailed = false;
  showPreview();
  mapLoadTimer = setTimeout(() => failMap(attempt), 9000);
  try {
    await loadMapLibrary();
    if (mapFailed || attempt !== mapAttempt) return;
    const maplibre = window.maplibregl;
    routeMap = new maplibre.Map({
      container: mapContainer,
      style: "https://tiles.openfreemap.org/styles/bright",
      center: [-98, 39],
      zoom: 3.5,
      cooperativeGestures: true,
      dragRotate: false,
      pitchWithRotate: false,
    });
    routeMap.addControl(new maplibre.NavigationControl({ showCompass: false }), "top-right");
    routeMap.on("webglcontextlost", () => failMap(attempt));
    routeMap.on("load", () => {
      if (mapFailed || attempt !== mapAttempt) return;
      try {
        routeMap.addSource("trip-line", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        for (const [id, color, width] of [["route-outline", "#fff", 8], ["route-line", "#126e58", 5]]) {
          routeMap.addLayer({
            id, type: "line", source: "trip-line",
            layout: { "line-join": "round", "line-cap": "round" },
            paint: { "line-color": color, "line-width": width },
          });
        }
        mapReady = true;
        renderInteractiveMap();
        clearTimeout(mapLoadTimer);
        mapLoadTimer = undefined;
      } catch {
        failMap(attempt);
      }
    });
  } catch {
    failMap(attempt);
  }
}

function failMap(attempt = mapAttempt) {
  if (mapFailed || attempt !== mapAttempt) return;
  clearTimeout(mapLoadTimer);
  mapLoadTimer = undefined;
  mapReady = false;
  mapFailed = true;
  const brokenMap = routeMap;
  routeMap = null;
  brokenMap?.remove();
  markerElements.clear();
  mapMarkers = [];
  showPreview();
}

function renderInteractiveMap() {
  if (!mapContainer.clientHeight || !mapContainer.clientWidth) {
    failMap();
    return;
  }
  const routeFeature = plan.map.features.find((feature) => feature.properties.kind === "route");
  routeMap.getSource("trip-line").setData(routeFeature);
  for (const marker of mapMarkers) marker.remove();
  mapMarkers = [];
  markerElements.clear();

  const features = pointFeatures(plan.map);
  const offsets = markerOffsets(features);
  features.forEach((feature, index) => {
    const marker = feature.properties;
    const stop = marker.kind === "fuel_stop";
    const pin = element(stop ? "button" : "span", "map-pin" + (stop ? "" : " endpoint"), markerLabel(marker));
    pin.style.translate = offsets[index] + "px 0";
    if (stop) {
      pin.type = "button";
      pin.setAttribute("aria-label", "Select fuel stop " + marker.stop_number);
      pin.setAttribute("aria-pressed", "false");
      pin.addEventListener("click", () => selectStop(marker.stop_number, "map"));
      markerElements.set(marker.stop_number, pin);
    } else {
      pin.setAttribute("aria-label", marker.kind === "origin" ? "Origin" : "Destination");
    }
    mapMarkers.push(new window.maplibregl.Marker({ element: pin }).setLngLat(feature.geometry.coordinates).addTo(routeMap));
  });

  mapContainer.classList.add("is-visible");
  mapContainer.setAttribute("aria-hidden", "false");
  preview.hidden = true;
  fitButton.hidden = false;
  retryButton.hidden = true;
  updateMapSubtitle();
  fitRoute();
  updateStopSelection();
}

function updateStopSelection() {
  for (const [number, button] of stopButtons) button.setAttribute("aria-pressed", String(number === selectedStop));
  for (const [number, marker] of markerElements) {
    marker.classList.toggle("is-selected", number === selectedStop);
    marker.setAttribute("aria-pressed", String(number === selectedStop));
  }
  for (const marker of preview.querySelectorAll("[data-stop]")) {
    marker.classList.toggle("is-selected", Number(marker.dataset.stop) === selectedStop);
  }
}

function selectStop(number, source) {
  selectedStop = selectedStop === number ? null : number;
  updateStopSelection();
  if (selectedStop === null) return;
  if (source === "map") {
    stopButtons.get(number)?.scrollIntoView({ block: "nearest", behavior: reducedMotion.matches ? "auto" : "smooth" });
  } else {
    const stop = plan.fuel_stops.find((entry) => entry.number === number);
    const { longitude, latitude } = stop.route_coordinates;
    if (mapReady) routeMap.easeTo({ center: [longitude, latitude], duration: reducedMotion.matches ? 0 : 300 });
    const stage = mapContainer.parentElement;
    const bounds = stage.getBoundingClientRect();
    const center = (bounds.top + bounds.bottom) / 2;
    if (center <= 0 || center >= window.innerHeight) {
      stage.scrollIntoView({ block: "center", behavior: reducedMotion.matches ? "auto" : "smooth" });
    }
  }
}
