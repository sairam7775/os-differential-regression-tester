"use strict";

if (location.protocol === "http:") {
  initialiseDashboard();
}

function initialiseDashboard() {
  const byId = id => document.getElementById(id);
  const form = byId("test-form");
  const fields = byId("mode-fields");
  const platformField = byId("platform");
  const start = byId("start");
  const readinessButton = byId("check-readiness");
  const mapButton = byId("map-screens");
  const approveButton = byId("approve-map");
  const savedFields = new Map();
  const appLists = new Map();
  let currentFormKey = "";
  let inventory = null;
  let token = "";
  let running = false;
  let submitting = false;
  let lastJob = "";
  let lastChecks = "";
  let selectedRun = "";
  let runs = [];
  let catalog = [];
  let catalogRequest = 0;
  let review = null;
  let mapDocument = null;

  byId("file-notice").hidden = true;
  byId("workspace").hidden = false;

  async function request(path, data) {
    const options = data === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OSDiff-Token": token },
      body: JSON.stringify(data),
    };
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "The local service returned an error.");
    return result;
  }

  function showError(message = "") {
    const error = byId("form-error");
    error.textContent = message;
    error.hidden = !message;
  }

  function mode() {
    return form.elements.mode.value;
  }

  function formValues() {
    return Object.fromEntries([...fields.querySelectorAll("[name]")].map(control =>
      [control.name, control.type === "checkbox" ? control.checked : control.value]
    ));
  }

  function options(select, choices, placeholder, value = select.value) {
    select.replaceChildren(new Option(placeholder, ""));
    for (const [key, label] of choices) select.add(new Option(label, key));
    select.value = choices.some(([key]) => key === value) ? value : "";
    select.disabled = choices.length === 0;
  }

  function control(name, label, values, details = {}) {
    const wrapper = document.createElement("div");
    wrapper.className = details.wide ? "field wide" : "field";
    const caption = document.createElement("label");
    caption.htmlFor = "field-" + name;
    caption.textContent = label;
    const input = document.createElement(details.choices ? "select" : "input");
    input.id = caption.htmlFor;
    input.name = name;
    input.required = !details.optional;
    if (details.choices) {
      options(input, details.choices, details.placeholder || "Choose an option", values[name]);
    } else {
      input.value = values[name] || "";
      input.placeholder = details.placeholder || "";
      input.spellcheck = false;
    }
    wrapper.append(caption, input);
    fields.append(wrapper);
    return input;
  }

  function appSelector(name, label, values, wide = false) {
    const input = control(name, label, values, { wide, placeholder: "Search by app name or enter its ID" });
    input.dataset.appSelector = "true";
    const list = document.createElement("datalist");
    list.id = name + "-apps";
    input.setAttribute("list", list.id);
    const hint = document.createElement("small");
    hint.id = name + "-app-hint";
    input.setAttribute("aria-describedby", hint.id);
    input.parentElement.append(list, hint);
    return { list, hint };
  }

  function appChoice(app) {
    return app.name === app.id ? app.id : app.name + " · " + app.id;
  }

  async function loadApps(system, device, selectors) {
    const generation = ++catalogRequest;
    catalog = [];
    for (const { list, hint } of selectors) {
      list.replaceChildren();
      hint.textContent = device ? "Reading installed apps…" : "Choose a device to search its installed apps.";
    }
    if (!device) return;
    const key = system + ":" + device;
    if (!appLists.has(key)) appLists.set(key, request("/api/apps", { platform: system, device }));
    const pending = appLists.get(key);
    try {
      const { apps } = await pending;
      if (generation !== catalogRequest) return;
      catalog = apps;
      for (const { list, hint } of selectors) {
        list.replaceChildren(...apps.map(app => new Option(appChoice(app), appChoice(app))));
        hint.textContent = apps.length ? "Start typing the name, or enter a package or bundle ID." :
          "No apps listed. Enter a package or bundle ID.";
      }
    } catch (error) {
      if (appLists.get(key) === pending) appLists.delete(key);
      if (generation !== catalogRequest) return;
      for (const { hint } of selectors) hint.textContent = error.message + " You can enter an app ID.";
    }
  }

  function resolveAppNames(spec, baselineOnly = false) {
    const idPattern = /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$/;
    for (const input of fields.querySelectorAll("[data-app-selector]")) {
      if (baselineOnly && input.name === "candidateAppId") continue;
      const value = input.value.trim();
      if (!value || catalog.some(app => app.id === value)) {
        spec[input.name] = value;
        continue;
      }
      const selected = catalog.find(app => appChoice(app) === value);
      const named = catalog.filter(app => app.name.toLowerCase() === value.toLowerCase());
      if (selected || named.length === 1) {
        spec[input.name] = (selected || named[0]).id;
      } else if (named.length > 1) {
        throw new Error("More than one installed app has that name. Choose the entry with the intended app ID.");
      } else if (idPattern.test(value)) {
        spec[input.name] = value;
      } else {
        throw new Error("Choose an installed app from the list or enter its package or bundle ID.");
      }
    }
  }

  function checkbox(name, label, checked) {
    const wrapper = document.createElement("label");
    wrapper.className = "checkbox wide";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = name;
    input.checked = !!checked;
    input.required = true;
    wrapper.append(input, document.createTextNode(label));
    fields.append(wrapper);
  }

  function deviceLabel(device, system) {
    const api = device.api ? " · API " + device.api : "";
    const patch = device.patch ? " · Patch " + device.patch : "";
    const kind = device.virtual ? " · Virtual" : "";
    return device.name + " · " + (system === "ios" ? "iOS" : "Android") +
      " " + (device.version || "version unavailable") + api + patch + kind;
  }

  function deviceChoices(source, system, physicalOnly) {
    const seen = new Map();
    return source.filter(device => !physicalOnly || !device.virtual).map(device => {
      const name = deviceLabel(device, system);
      const index = (seen.get(name) || 0) + 1;
      seen.set(name, index);
      return [device.id, index === 1 ? name : name + " · Device " + index];
    });
  }

  function renderStore() {
    const android = platformField.value === "android";
    const input = byId("store-id");
    if (input.dataset.platform !== platformField.value) input.value = "";
    input.dataset.platform = platformField.value;
    input.placeholder = android ? "com.example.app" : "1234567890";
    byId("store-label").textContent = android ? "Google Play package ID" : "App Store listing ID";
    const device = byId("store-device");
    if (android) options(device, deviceChoices(inventory?.android.devices || [], "android", false), "Choose an Android device");
    byId("store-target").hidden = !android || device.disabled;
    byId("open-on-device").hidden = !android || device.disabled;
    byId("open-on-device").disabled = running;
    byId("store-message").textContent = android ? "" : "Use the official listing on the target iPhone to install the app.";
  }

  function render() {
    if (currentFormKey) savedFields.set(currentFormKey, formValues());
    const system = platformField.value;
    const workflow = mode();
    currentFormKey = system + ":" + workflow;
    const values = savedFields.get(currentFormKey) || {};
    fields.replaceChildren();
    catalog = [];
    catalogRequest++;
    const available = inventory?.[system];
    let hint = "Checking local tools…";
    let ready = false;
    let canMap = false;

    if (available && !available.supported) {
      hint = "iOS testing requires macOS with Xcode.";
    } else if (available && workflow === "compare-installed") {
      const targets = deviceChoices(available.devices, system, false);
      const device = control("device", "Device and OS version", values, { wide: true, choices: targets, placeholder: "Choose a device" });
      const selectors = [appSelector("baselineAppId", "Baseline app", values),
                         appSelector("candidateAppId", "Candidate app", values)];
      device.addEventListener("change", () => loadApps(system, device.value, selectors));
      loadApps(system, device.value, selectors);
      ready = targets.length > 0;
      canMap = ready;
      hint = ready ? "Both apps must already be installed on the selected device." : "Connect a device or boot a simulator, then refresh.";
    } else if (available && workflow === "run") {
      const android = system === "android";
      control("appPath", android ? "Local APK path" : "Local Simulator .app path", values,
        { wide: true, placeholder: android ? "apps/my-app.apk" : "apps/MyApp.app" });
      control("appId", "App ID (optional)", values, { wide: true, optional: true, placeholder: "com.example.app" });
      if (android) {
        const variants = new Map();
        for (const image of available.images) {
          const key = image.tag + "/" + image.abi;
          if (!variants.has(key)) variants.set(key, []);
          variants.get(key).push(image.version);
        }
        const choices = [...variants].map(([key]) => [key, key.replace("/", " / ")]);
        const variant = control("variant", "Android image variant", values, { wide: true, choices });
        const versions = (variants.get(variant.value) || []).map(version => [version, "Android API " + version]);
        control("baselineOS", "Baseline OS version", values, { choices: versions });
        control("candidateOS", "Candidate OS version", values, { choices: versions });
        variant.addEventListener("change", render);
        const enough = new Set(versions.map(([version]) => version.split(".")[0])).size >= 2;
        ready = available.virtualTools && enough;
        canMap = available.virtualTools && choices.length > 0;
        hint = !available.virtualTools ? "Install the Android command-line tools, emulator, and ADB." :
          enough ? "Both versions must use the same locally installed image variant." :
            "For comparison, select an image variant with two installed Android API levels.";
      } else {
        const models = available.profiles.filter(name =>
          (available.profileVersions?.[name] || available.versions).length > 0);
        const model = control("simulatorModel", "Simulator model", values, { wide: true, choices: models.map(name => [name, name]) });
        const versions = (available.profileVersions?.[model.value] || available.versions).map(version => [version, "iOS " + version]);
        model.addEventListener("change", render);
        control("baselineOS", "Baseline OS version", values, { choices: versions });
        control("candidateOS", "Candidate OS version", values, { choices: versions });
        ready = versions.length >= 2 && models.length > 0;
        canMap = models.length > 0;
        hint = ready ? "Only installed Xcode Simulator runtimes are listed." : "For comparison, select a Simulator model with two installed runtimes.";
      }
    } else if (available && workflow === "market-run") {
      const targets = deviceChoices(available.devices, system, true);
      const baseline = control("baselineDevice", "Baseline phone and OS", values, { choices: targets, placeholder: "Choose baseline phone" });
      control("candidateDevice", "Candidate phone and OS", values, { choices: targets, placeholder: "Choose candidate phone" });
      const selector = appSelector("appId", "Store app on baseline phone", values, true);
      baseline.addEventListener("change", () => loadApps(system, baseline.value, [selector]));
      loadApps(system, baseline.value, [selector]);
      if (system === "ios") checkbox("appStoreConfirmed", "I confirmed the app came from the App Store on both phones.", values.appStoreConfirmed);
      ready = targets.length >= 2;
      canMap = targets.length > 0;
      hint = ready ? "Both phones need the same app version and build and a verified OS difference." :
        "Connect and authorize two physical phones, then refresh.";
    }
    start.dataset.ready = ready ? "yes" : "no";
    mapButton.dataset.ready = canMap ? "yes" : "no";
    updateButtons();
    byId("form-hint").textContent = hint;
    renderStore();
  }

  function updateButtons() {
    start.disabled = start.dataset.ready !== "yes" || running || submitting || !token;
    readinessButton.disabled = start.disabled;
    mapButton.disabled = mapButton.dataset.ready !== "yes" || running || submitting || !token;
    approveButton.disabled = !review?.canApprove || !mapDocument || running || submitting || !token;
    byId("open-on-device").disabled = running || submitting;
  }

  async function refreshDevices() {
    const button = byId("refresh");
    button.disabled = true;
    button.textContent = "Refreshing…";
    showError();
    try {
      const data = await request("/api/inventory");
      inventory = data.inventory;
      token = data.token;
      appLists.clear();
      const picker = byId("scenario-picker");
      options(picker, inventory.scenarios.map(path => [path, path]), "Choose a scenario file");
      byId("add-scenario").disabled = picker.disabled;
      render();
    } catch (error) {
      showError(error.message);
    } finally {
      button.textContent = "Refresh devices";
      button.disabled = false;
    }
  }

  function selectRun(id) {
    const run = runs.find(item => item.id === id);
    if (!run) return;
    selectedRun = id;
    const root = "/reports/" + encodeURIComponent(id);
    const html = root + "/index.html";
    const pdf = root + "/test-details.pdf";
    byId("report-frame").src = html;
    byId("report-frame").hidden = false;
    byId("result-links").hidden = false;
    byId("result-html").href = html;
    byId("result-pdf").href = pdf;
    byId("result-pdf").hidden = !run.pdf;
    byId("results-description").textContent = run.status + " · " + run.checkpoints +
      " checkpoint(s) · " + run.mode;
  }

  function formattedRun(id) {
    const match = id.match(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/);
    if (!match) return id;
    const [, year, month, day, hour, minute, second] = match;
    return year + "-" + month + "-" + day + " " + hour + ":" + minute + ":" + second;
  }

  async function refreshHistory(preferred) {
    runs = (await request("/api/history")).runs;
    const picker = byId("run-select");
    const preferredId = preferred || selectedRun;
    const chosen = runs.some(run => run.id === preferredId) ? preferredId : runs[0]?.id || "";
    options(picker, runs.map(run =>
      [run.id, formattedRun(run.id) + " · " + run.status + " · " + (run.platform || run.mode)]
    ), runs.length ? "Choose a report" : "No saved reports", chosen);
    if (picker.value && (preferred || selectedRun !== picker.value)) selectRun(picker.value);
  }

  async function poll() {
    let delay = 1200;
    try {
      const { job, mapping } = await request("/api/state");
      if (job) {
        running = job.status === "RUNNING";
        const badge = byId("activity-status");
        badge.dataset.status = job.status;
        badge.textContent = job.status === "AWAITING_REVIEW" ? "Ready for review" : job.status;
        const phase = { readiness: "Readiness", mapping: "Screen mapping", comparison: "Comparison" }[job.phase];
        byId("activity-meta").textContent = phase + " · " + job.platform +
          (job.exitCode === null ? "" : " · Exit " + job.exitCode);
        renderChecks(job.checks || []);
        const log = byId("log");
        const content = job.log.join("\n");
        if (log.textContent !== content) {
          const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 25;
          log.textContent = content;
          if (atBottom) log.scrollTop = log.scrollHeight;
        }
        const key = job.status + ":" + (job.report || "") + ":" + job.log.length;
        if (!running && key !== lastJob) {
          await refreshHistory(job.report);
          lastJob = key;
        }
      }
      await renderMap(mapping);
      updateButtons();
    } catch (error) {
      showError("The local dashboard service is unavailable. " + error.message);
      delay = 2500;
    }
    window.setTimeout(poll, delay);
  }

  function showMapError(message = "") {
    const error = byId("map-error");
    error.textContent = message;
    error.hidden = !message;
  }

  function renderMapScreen(id) {
    const screens = mapDocument.screenMap.screens;
    const screen = screens.find(entry => entry.id === id);
    if (!screen) return;
    const capture = "/maps/" + encodeURIComponent(review.id) + "/" + screen.capture;
    byId("map-capture-link").href = capture;
    byId("map-capture").src = capture;
    byId("map-capture").alt = screen.title + " screen capture";
    byId("map-path").textContent = ["Launch", ...screen.path.map(action => action.label)].join(" → ");
    const list = byId("map-control-list");
    list.replaceChildren();
    if (!screen.controls.length) {
      const cell = list.insertRow().insertCell();
      cell.colSpan = 3;
      cell.textContent = "No native controls were exposed on this screen.";
    }
    const statuses = { mapped: "Reached", unchanged: "No change", blocked: "Blocked", failed: "Failed", unexplored: "Unexplored" };
    const labels = { tap: "Tap", scroll_down: "Scroll", swipe_left: "Swipe", swipe_right: "Swipe",
      surface: "Surface", input: "Input" };
    for (const control of screen.controls) {
      const row = list.insertRow();
      const label = row.insertCell();
      label.textContent = control.label;
      const detail = document.createElement("small");
      detail.textContent = labels[control.kind] || "Control";
      if (control.locators?.length) detail.textContent += " · " + control.locators[0].value;
      label.append(detail);
      row.insertCell().textContent = statuses[control.status] || control.status;
      const outcome = row.insertCell();
      const destination = screens.find(entry => entry.id === control.destination);
      if (destination) {
        const link = document.createElement("button");
        link.type = "button";
        link.className = "map-destination";
        link.textContent = destination.title + " · " + destination.id;
        link.addEventListener("click", () => {
          byId("map-screen-select").value = destination.id;
          renderMapScreen(destination.id);
          byId("map-screen-select").focus();
        });
        outcome.append(link);
      } else {
        outcome.textContent = control.reason || "Unexplored";
      }
    }
  }

  async function renderMap(mapping) {
    const panel = byId("screen-map");
    const changed = mapping?.id !== review?.id;
    review = mapping;
    if (changed) {
      mapDocument = null;
      panel.hidden = true;
      byId("review-link").hidden = true;
      showMapError();
    }
    if (!mapping) return;
    const root = "/maps/" + encodeURIComponent(mapping.id);
    byId("map-approved").hidden = !mapping.approved;
    byId("map-approved").href = root + "/approved-scenario.json";
    approveButton.textContent = mapping.approved ? "Start comparison with approved scenario" : "Approve scenario and start comparison";
    if (mapDocument) return;
    mapDocument = await request(root + "/scenario.json");
    const map = mapDocument.screenMap;
    const controls = map.screens.flatMap(screen => screen.controls);
    const gaps = controls.filter(control => ["blocked", "failed", "unexplored"].includes(control.status));
    panel.hidden = false;
    byId("review-link").hidden = false;
    byId("map-draft").href = root + "/scenario.json";
    byId("map-summary").textContent = [map.appId, map.screens.length + " screen states", controls.length + " controls",
      gaps.length + " blocked, failed, or unexplored", "Partial coverage"].filter(Boolean).join(" · ");
    byId("map-details").hidden = map.screens.length === 0;
    showMapError(map.error || "");
    if (map.screens.length) {
      const picker = byId("map-screen-select");
      options(picker, map.screens.map(screen => [screen.id, screen.title + " · " + screen.id]),
        "Choose a screen state", map.screens[0].id);
      renderMapScreen(picker.value);
    }
  }

  function renderChecks(checks) {
    const signature = JSON.stringify(checks);
    if (lastChecks === signature) return;
    lastChecks = signature;
    byId("readiness-results").hidden = checks.length === 0;
    const list = byId("readiness-list");
    list.replaceChildren();
    for (const result of checks) {
      const item = document.createElement("li");
      const row = document.createElement("div");
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.dataset.status = result.status;
      badge.textContent = result.status;
      const name = document.createElement("strong");
      name.textContent = result.check;
      const message = document.createElement("p");
      message.textContent = result.message;
      row.append(badge, name);
      item.append(row, message);
      list.append(item);
    }
  }

  async function launch(path) {
    showError();
    const mappingOnly = path === "/api/map-screens";
    const approving = path === "/api/approve-map";
    if (approving) showMapError();
    submitting = true;
    updateButtons();
    const spec = { ...formValues(), mode: mode(), platform: platformField.value,
      scenarios: byId("scenarios").value.split(/\r?\n/).map(value => value.trim()).filter(Boolean) };
    if (spec.variant) [spec.imageTag, spec.abi] = spec.variant.split("/");
    if (approving && review) [spec.mapId, spec.mapDigest] = [review.id, review.digest];
    try {
      resolveAppNames(spec, mappingOnly);
      await request(path, spec);
      running = true;
      renderChecks([]);
      const badge = byId("activity-status");
      badge.textContent = "RUNNING";
      badge.dataset.status = "RUNNING";
      byId("activity-meta").textContent = (mappingOnly ? "Screen mapping" : "Readiness") + " · " + spec.platform;
      byId("log").textContent = mappingOnly ? "Mapping screens on the baseline…" : "Checking readiness…";
    } catch (error) {
      if (approving) showMapError(error.message);
      else showError(error.message);
    } finally {
      submitting = false;
      updateButtons();
    }
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    launch("/api/start");
  });
  readinessButton.addEventListener("click", () => launch("/api/readiness"));
  mapButton.addEventListener("click", () => launch("/api/map-screens"));
  approveButton.addEventListener("click", () => launch("/api/approve-map"));
  byId("map-screen-select").addEventListener("change", event => renderMapScreen(event.target.value));

  function storeIdentity() {
    const value = byId("store-id").value.trim();
    if (platformField.value === "android") {
      if (!/^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$/.test(value)) throw new Error("Enter the Google Play package ID.");
    } else if (!/^\d{5,15}$/.test(value)) {
      throw new Error("Enter the numeric App Store listing ID.");
    }
    return value;
  }

  byId("store-form").addEventListener("submit", event => {
    event.preventDefault();
    const message = byId("store-message");
    try {
      const id = storeIdentity();
      const url = platformField.value === "android" ?
        "https://play.google.com/store/apps/details?id=" + encodeURIComponent(id) :
        "https://apps.apple.com/app/id" + id;
      window.open(url, "_blank", "noopener,noreferrer");
      message.textContent = platformField.value === "android" ?
        "Complete installation in Google Play." : "Open the listing on the target iPhone to complete installation.";
    } catch (error) {
      message.textContent = error.message;
    }
  });

  byId("open-on-device").addEventListener("click", async () => {
    const message = byId("store-message");
    try {
      const device = byId("store-device").value;
      if (!device) throw new Error("Choose an Android device.");
      await request("/api/store", { device, appId: storeIdentity() });
      message.textContent = "Google Play opened on the selected device. Complete installation there.";
    } catch (error) {
      message.textContent = error.message;
    }
  });

  form.querySelectorAll("[name=mode]").forEach(input => input.addEventListener("change", render));
  platformField.addEventListener("change", render);
  byId("refresh").addEventListener("click", refreshDevices);
  byId("add-scenario").addEventListener("click", () => {
    const value = byId("scenario-picker").value;
    const box = byId("scenarios");
    if (value && !box.value.split(/\r?\n/).includes(value)) {
      box.value = [box.value.trim(), value].filter(Boolean).join("\n");
    }
  });
  byId("run-select").addEventListener("change", event => selectRun(event.target.value));
  refreshDevices();
  refreshHistory().catch(error => showError(error.message));
  poll();
}
