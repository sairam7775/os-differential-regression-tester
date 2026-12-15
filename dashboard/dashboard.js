"use strict";

if (location.protocol === "http:") {
  initialiseDashboard();
}

function initialiseDashboard() {
  const byId = id => document.getElementById(id);
  const workflow = byId("workflow");
  const fields = byId("mode-fields");
  const platformField = byId("platform");
  const start = byId("start");
  const readinessButton = byId("check-readiness");
  const mapButton = byId("map-screens");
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
  let stage = 1;
  let furthestStage = 1;
  let restoredJob = false;
  let activityPhase = "";
  let mapBinding = null;
  let pendingMapBinding = null;
  let mappingPrompt = null;
  let sendingMappingResponse = false;
  let designScreenRequest = 0;

  byId("file-notice").hidden = true;
  byId("workspace").hidden = false;
  byId("saved-results").hidden = false;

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
    return workflow.querySelector("input:checked").value;
  }

  function scenarioSource() {
    if (mode() === "compare-design") return "file";
    return byId("scenario-source").querySelector("input:checked").value;
  }

  function scenarioFiles() {
    return byId("scenarios").value.split(/\r?\n/).map(value => value.trim()).filter(Boolean);
  }

  function designSelection() {
    const navigation = byId("design-navigation").value;
    const spec = { designNavigation: navigation };
    if (platformField.value === "android" && navigation !== "current" && byId("design-match-viewport").checked) {
      spec.designViewport = "match";
      const density = byId("design-density").value;
      if (density) spec.designDensity = density;
    }
    if (navigation === "procedure") {
      spec.designManifest = byId("design-manifest").value.trim();
      if (!spec.designManifest) spec.designRevision = byId("design-workbook-revision").value.trim();
    } else {
      spec.designPng = byId("design-png").value.trim();
      spec.designRevision = byId("design-revision").value.trim();
      spec.designBudget = Number(byId("design-budget").value) / 100;
      spec.designIgnoreTop = Number(byId("design-ignore-top").value);
      spec.designIgnoreBottom = Number(byId("design-ignore-bottom").value);
      if (navigation === "screen") {
        [spec.designMap, spec.designScreenName] = byId("design-screen").value.split(":");
      } else {
        spec.designScreenName = byId("design-current-name").value.trim();
      }
    }
    return spec;
  }

  async function loadDesignScreens() {
    const requestId = ++designScreenRequest;
    const picker = byId("design-screen");
    const status = byId("design-screen-status");
    const selection = picker.value;
    const platform = platformField.value;
    options(picker, [], "Loading approved screens…");
    status.textContent = "";
    try {
      const values = formValues();
      resolveAppNames(values, true);
      if (!values.baselineAppId) throw new Error("Choose the app under test first.");
      const data = await request("/api/design-screens", { platform, appId: values.baselineAppId });
      if (requestId !== designScreenRequest || platform !== platformField.value) return;
      options(picker, data.screens.map(screen => [
        screen.run + ":" + screen.id, screen.name + " · " + (screen.route || "Launch screen") + " · " + screen.run.slice(0, 15),
      ]), data.screens.length ? "Choose a screen" : "No approved screens", selection);
      if (!data.screens.length) status.textContent = "Approve a map for this app, or use a procedure or the open screen.";
    } catch (error) {
      if (requestId !== designScreenRequest) return;
      options(picker, [], "Approved screens unavailable");
      status.textContent = error.message;
    } finally {
      updateButtons();
    }
  }

  function setText(id, message) {
    const element = byId(id);
    if (element.textContent !== message) element.textContent = message;
  }

  function setStage(step, focus = true) {
    stage = step;
    if (step < 5) furthestStage = Math.max(step, furthestStage);
    for (const panel of document.querySelectorAll("[data-step-panel]")) {
      const active = Number(panel.dataset.stepPanel) === step;
      panel.hidden = !active;
      if (active && focus) panel.querySelector("h2").focus();
    }
    if (step === 3 || step === 4) {
      byId(step === 3 ? "mapping-activity" : "comparison-activity").append(byId("activity"));
    }
    showError();
    updateButtons();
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
      updateButtons();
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
    const testType = mode();
    currentFormKey = system + ":" + testType;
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
    } else if (available && (testType === "compare-installed" || testType === "compare-design")) {
      const targets = deviceChoices(available.devices, system, false);
      const device = control("device", "Device and OS version", values, { wide: true, choices: targets, placeholder: "Choose a device" });
      const design = testType === "compare-design";
      const selectors = [appSelector("baselineAppId", design ? "App under test" : "Baseline app", values)];
      if (!design) selectors.push(appSelector("candidateAppId", "Candidate app", values));
      device.addEventListener("change", () => loadApps(system, device.value, selectors));
      loadApps(system, device.value, selectors);
      ready = targets.length > 0;
      canMap = ready;
      hint = ready ? (design ? "Choose an app already installed on the device." :
        "Both apps must already be installed on the selected device.") : "Connect a device or boot a simulator, then refresh.";
    } else if (available && testType === "run") {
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
    } else if (available && testType === "market-run") {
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
        canMap ? "You can map the baseline now. Connect a second phone for comparison." :
          "Connect and authorize a baseline phone, then refresh.";
    }
    if (system === "android" && testType !== "run") {
      const issues = available?.connectionIssues;
      if (issues?.offline) {
        hint += " ADB reports an offline Android device. Reconnect its USB cable, then refresh.";
      }
      if (issues?.unauthorized) {
        hint += " Unlock the Android device and allow USB debugging, then refresh.";
      }
    }
    start.dataset.ready = ready ? "yes" : "no";
    mapButton.dataset.ready = canMap ? "yes" : "no";
    byId("form-hint").textContent = hint;
    byId("store-tools").hidden = testType === "run";
    renderStore();
    updateButtons();
  }

  function targetError(baselineOnly, diagnose = false) {
    if (!inventory) return "Wait for the local device list to load.";
    if (!inventory[platformField.value]?.supported) return byId("form-hint").textContent;
    const testType = mode();
    const values = formValues();
    if (testType === "compare-design") {
      if (!values.device) return "Select the device that has the app installed.";
      if (!values.baselineAppId?.trim()) return "Choose the app under test.";
    } else if (testType === "compare-installed") {
      if (!values.device) return "Select the device that has the apps installed.";
      if (!values.baselineAppId?.trim()) return "Choose the baseline app.";
      if (!baselineOnly && !diagnose && !values.candidateAppId?.trim()) return "Choose the candidate app.";
    } else if (testType === "market-run") {
      if (!values.baselineDevice) return "Choose the baseline phone.";
      if (!values.appId?.trim()) return "Choose the store app on the baseline phone.";
      if (!baselineOnly && !values.candidateDevice) return "Choose the candidate phone.";
      if (!baselineOnly && values.baselineDevice === values.candidateDevice) return "Choose two different phones.";
      if (!baselineOnly && platformField.value === "ios" && !values.appStoreConfirmed) {
        return "Confirm the app came from the App Store on both phones.";
      }
    } else {
      if (mapButton.dataset.ready !== "yes") return byId("form-hint").textContent;
      if (!values.appPath?.trim()) return "Enter the path to the local app.";
      if (!values.baselineOS) return "Choose the baseline OS version.";
      if (!baselineOnly && !values.candidateOS) return "Choose the candidate OS version.";
      const osLevel = version => platformField.value === "android" ? version?.split(".")[0] : version;
      if (!baselineOnly && (osLevel(values.baselineOS) === osLevel(values.candidateOS) || start.dataset.ready !== "yes")) {
        return "Choose two different OS versions supported by the selected image or simulator model.";
      }
    }
    try {
      resolveAppNames(values, baselineOnly);
    } catch (error) {
      return error.message;
    }
    if (!baselineOnly && testType === "compare-installed" && values.baselineAppId === values.candidateAppId) {
      return "Choose two different installed apps.";
    }
    return "";
  }

  function baselineKey(spec) {
    const keys = { "compare-installed": ["device", "baselineAppId"], "market-run": ["baselineDevice", "appId"],
      run: ["appPath", "appId", "variant", "simulatorModel", "baselineOS"] }[spec.mode];
    return JSON.stringify([spec.mode, spec.platform, ...keys.map(key => String(spec[key] || "").trim())]);
  }

  function scenarioError() {
    if (mode() === "compare-design") {
      const spec = designSelection();
      if (spec.designDensity && !byId("design-density").validity.valid) return "Enter a density from 72 to 1000 dpi.";
      if (spec.designNavigation === "procedure") {
        if (!spec.designManifest && !scenarioFiles().some(path => /\.xlsx$/i.test(path))) {
          return "Add an Excel procedure with Figma PNG references or enter a design manifest.";
        }
      } else {
        if (!spec.designScreenName) return "Choose or name the target screen.";
        if (!spec.designPng || !spec.designRevision) return "Enter the reference PNG path and design revision.";
        if (!byId("design-budget").value || !byId("design-budget").validity.valid) {
          return "Enter a changed-pixel limit from 0 to 10%.";
        }
        if (!byId("design-ignore-top").validity.valid || !byId("design-ignore-bottom").validity.valid) {
          return "Enter whole pixels for the ignored edges.";
        }
        return "";
      }
    }
    if (scenarioSource() === "file") return scenarioFiles().length ? "" : "Add at least one scenario file.";
    if (!review?.canApprove || !mapDocument) return "Map the baseline app and review its draft first.";
    if (mapBinding?.id === review.id) {
      const values = { ...formValues(), mode: mode(), platform: platformField.value };
      try {
        resolveAppNames(values, true);
      } catch (error) {
        return error.message;
      }
      if (baselineKey(values) !== mapBinding.key) return "The baseline changed. Map it again or restore the original selection.";
    }
    return "";
  }

  function renderSelection() {
    const summary = byId("run-selection");
    summary.replaceChildren();
    const values = formValues();
    const chosen = key => {
      const input = byId("field-" + key);
      return values[key] && (input?.selectedOptions?.[0]?.textContent || values[key]);
    };
    const design = mode() === "compare-design" ? designSelection() : null;
    const designScreen = design?.designNavigation === "screen" ?
      byId("design-screen").selectedOptions[0]?.textContent : design?.designScreenName;
    const pairs = design ? [["Device", chosen("device")], ["App under test", values.baselineAppId],
      design.designManifest ? ["Design manifest", design.designManifest] : design.designPng ?
        ["Reference PNG", design.designPng] : ["Design references", "Excel checkpoint rows"],
      ["Viewport", design.designViewport === "match" ?
        (design.designDensity ? "Match Figma at " + design.designDensity + " dpi" : "Match Figma, keeping device density") : "Current device viewport"]]
      : mode() === "compare-installed" ? [["Device", chosen("device")],
      ["Baseline app", values.baselineAppId], ["Candidate app", values.candidateAppId]] :
      mode() === "market-run" ? [["Baseline phone", chosen("baselineDevice")],
        ["Candidate phone", chosen("candidateDevice")], ["Store app", values.appId]] :
        [["App", values.appPath], ["Virtual target", chosen("simulatorModel") || chosen("variant")],
          ["Baseline OS", chosen("baselineOS")], ["Candidate OS", chosen("candidateOS")]];
    const scenario = scenarioSource() === "file" ? scenarioFiles().join(", ") :
      mapDocument && "Screen map · " + mapDocument.screenMap.screens.length + " states · Partial coverage";
    const platformName = platformField.value === "ios" ? "iOS" : "Android";
    for (const [name, value] of [["Platform", platformName], ...pairs, designScreen ? ["Screen", designScreen] : ["Scenario", scenario]]) {
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = name;
      detail.textContent = value || "Not selected";
      summary.append(term, detail);
    }
  }

  function updateButtons() {
    const busy = running || submitting || !token;
    const mapping = scenarioSource() === "map";
    const design = mode() === "compare-design";
    const navigation = design ? byId("design-navigation").value : "";
    const currentDesign = navigation === "current";
    const scenarioProblem = scenarioError();
    const readinessProblem = targetError(false, true);
    const runProblem = targetError(false) || scenarioProblem;
    const hasDraft = !!review?.canApprove && !!mapDocument;
    const baselineProblem = targetError(true);
    const keepOpenAvailable = !!inventory?.keepOpenMapping && mode() !== "run";
    byId("keep-open-field").hidden = !keepOpenAvailable;
    byId("keep-app-open").disabled = busy || !keepOpenAvailable;
    byId("keep-open-note").hidden = !keepOpenAvailable || !byId("keep-app-open").checked;
    byId("scenario-map").hidden = !mapping;
    byId("scenario-files").hidden = mapping || (design && navigation !== "procedure");
    byId("scenario-source").hidden = design;
    byId("design-field").hidden = !design;
    byId("design-procedure").hidden = navigation !== "procedure";
    byId("design-workbook-revision").disabled = !!byId("design-manifest").value.trim();
    byId("design-map-field").hidden = navigation !== "screen";
    byId("design-reference").hidden = !design || navigation === "procedure";
    byId("design-current-field").hidden = !currentDesign;
    byId("design-open-note").hidden = !currentDesign;
    byId("design-viewport-field").hidden = !design || platformField.value !== "android" || currentDesign;
    byId("design-density-field").hidden = !byId("design-match-viewport").checked;
    byId("load-design-screens").disabled = busy || !!baselineProblem;
    setText("scenario-hint", design ? scenarioProblem : mapping ? baselineProblem || (hasDraft ? scenarioProblem : "") : "");
    mapButton.disabled = busy || !!baselineProblem;
    mapButton.className = hasDraft ? "secondary" : "primary";
    mapButton.textContent = hasDraft ? "Map baseline again" : "Map baseline screens";
    byId("review-run").hidden = mapping && !hasDraft;
    byId("review-run").disabled = busy;
    const canExportMap = !!inventory?.mappedWorkbook;
    byId("map-excel").hidden = !canExportMap;
    byId("map-export-status").hidden = !canExportMap;
    byId("approve-map-only").hidden = !canExportMap || !hasDraft || !!review?.approved;
    byId("approve-map-only").disabled = busy || !!baselineProblem || !!scenarioProblem;
    byId("check-setup").disabled = busy || !!readinessProblem || currentDesign;
    readinessButton.disabled = busy || !!readinessProblem || currentDesign;
    start.textContent = design ? "Compare with Figma" : mapping && !review?.approved ? "Approve scenario and run" : "Start comparison";
    start.disabled = busy || !!runProblem;
    if (stage === 4) {
      renderSelection();
      setText("run-hint", runProblem || (mapping && !review.approved ?
        "Starting this comparison approves the reviewed draft." : ""));
    }
    byId("activity").hidden = (stage === 3 && activityPhase !== "mapping") || (stage === 4 && activityPhase === "mapping");
    for (const button of document.querySelectorAll(".wizard-progress [data-go-step]")) {
      const step = Number(button.dataset.goStep);
      button.disabled = step !== 5 && step > furthestStage && !(step === 3 && mapDocument);
      if (step === stage) button.setAttribute("aria-current", "step");
      else button.removeAttribute("aria-current");
    }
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
      picker.replaceChildren(...inventory.scenarios.map(path => new Option(path, path)));
      picker.disabled = inventory.scenarios.length === 0;
      byId("add-scenario").disabled = true;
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

  function renderMappingPrompt(prompt) {
    const dialog = byId("mapping-prompt");
    if (!prompt) {
      mappingPrompt = null;
      if (dialog.open) dialog.close();
      return;
    }
    if (prompt.id !== mappingPrompt?.id) {
      mappingPrompt = prompt;
      byId("mapping-prompt-error").hidden = true;
      setText("mapping-prompt-message", prompt.message);
      setText("mapping-prompt-route", prompt.route);
      setText("mapping-skip", prompt.canSkip ? "Skip this route" : "Stop mapping");
    }
    byId("mapping-continue").disabled = sendingMappingResponse || !token;
    byId("mapping-skip").disabled = sendingMappingResponse || !token;
    if (!dialog.open) dialog.showModal();
  }

  async function respondToMapping(decision) {
    if (!mappingPrompt || sendingMappingResponse) return;
    sendingMappingResponse = true;
    renderMappingPrompt(mappingPrompt);
    const error = byId("mapping-prompt-error");
    error.hidden = true;
    try {
      await request("/api/mapping-input", { promptId: mappingPrompt.id, decision });
      renderMappingPrompt(null);
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
    } finally {
      sendingMappingResponse = false;
      renderMappingPrompt(mappingPrompt);
    }
  }

  async function poll() {
    let delay = 1200;
    try {
      const { job, mapping } = await request("/api/state");
      renderMappingPrompt(job?.mappingInput);
      let showResult = false;
      if (job) {
        const wasRunning = running;
        running = job.status === "RUNNING";
        activityPhase = job.phase;
        const badge = byId("activity-status");
        badge.dataset.status = job.status;
        badge.textContent = { AWAITING_REVIEW: "Ready for review", RUNNING: "Running", READY: "Setup ready",
          BLOCKED: "Setup blocked", ERROR: "Error" }[job.status] || job.status;
        if (job.mappingInput) badge.textContent = "Waiting for device input";
        const phase = { readiness: "Readiness", mapping: "Screen mapping", comparison: "Comparison" }[job.phase];
        byId("activity-meta").textContent = phase + " · " + (job.platform === "ios" ? "iOS" : "Android");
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
        showResult = wasRunning && !running && !!job.report && stage === 4;
      }
      await renderMap(mapping);
      if (!restoredJob && stage === 1 && job && (running || job.status === "AWAITING_REVIEW")) {
        const selected = [...workflow.querySelectorAll("input")].find(input => input.value === job.mode);
        if (selected) selected.checked = true;
        platformField.value = job.platform;
        render();
        setStage(job.phase === "mapping" ? 3 : 4, false);
        if (job.phase === "mapping" && mapDocument) {
          const app = byId("field-" + (mode() === "compare-installed" ? "baselineAppId" : "appId"));
          if (app && !app.value) app.value = mapDocument.screenMap.appId;
        }
      }
      restoredJob = true;
      if (showResult) setStage(5);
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
    const origin = mapDocument.screenMap.replayVerified === false ? "Current screen" : "Launch";
    byId("map-path").textContent = [origin, ...screen.path.map(action => action.label)].join(" → ");
    const list = byId("map-control-list");
    list.replaceChildren();
    if (!screen.controls.length) {
      const cell = list.insertRow().insertCell();
      cell.colSpan = 3;
      cell.textContent = "No native controls were exposed on this screen.";
    }
    const statuses = { mapped: "Reached", unchanged: "No change", blocked: "Blocked", failed: "Failed", unexplored: "Unexplored" };
    const labels = { tap: "Tap", radio: "Radio button", scroll_down: "Scroll", swipe_left: "Swipe", swipe_right: "Swipe",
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
      showMapError();
    }
    if (!mapping) return;
    const root = "/maps/" + encodeURIComponent(mapping.id);
    byId("map-approved").hidden = !mapping.approved;
    byId("map-approved").href = root + "/approved-scenario.json";
    byId("map-excel").href = root + "/scenario.xlsx";
    byId("map-excel").download = `${mapping.id}-${mapping.approved ? "approved" : "draft"}.xlsx`;
    if (mapDocument) {
      setText("map-export-status", mapDocument.screenMap.replayVerified === false ?
        "Use regular mapping to verify routes from launch before comparison." : mapping.approved ?
          "The Excel export is approved for replay." : "Approve the map to make the Excel export runnable.");
      return;
    }
    mapDocument = await request(root + "/scenario.json");
    if (pendingMapBinding) {
      mapBinding = { id: mapping.id, key: pendingMapBinding };
      pendingMapBinding = null;
    }
    const map = mapDocument.screenMap;
    const controls = map.screens.flatMap(screen => screen.controls);
    const gaps = controls.filter(control => ["blocked", "failed", "unexplored"].includes(control.status));
    panel.hidden = false;
    byId("map-draft").href = root + "/scenario.json";
    byId("map-summary").textContent = [map.appId, map.screens.length + " screen states", controls.length + " controls",
      gaps.length + " blocked, failed, or unexplored", "Partial coverage", map.stopReason].filter(Boolean).join(" · ");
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

  async function launch(path, approveOnly = false) {
    showError();
    if (approveOnly && !inventory?.mappedWorkbook) return;
    const mappingOnly = path === "/api/map-screens";
    const approving = path === "/api/approve-map";
    const readinessOnly = path === "/api/readiness";
    const problem = targetError(mappingOnly || approveOnly, readinessOnly) ||
      (!mappingOnly && !readinessOnly ? scenarioError() : "");
    if (problem) {
      showError(problem);
      return;
    }
    if (running || submitting || !token) return;
    submitting = true;
    updateButtons();
    const spec = { ...formValues(), mode: mode(), platform: platformField.value,
      scenarios: scenarioSource() === "file" ? scenarioFiles() : [] };
    if (mode() === "compare-design") Object.assign(spec, designSelection());
    if (mappingOnly && inventory?.keepOpenMapping && mode() !== "run") spec.keepOpen = byId("keep-app-open").checked;
    if (spec.variant) [spec.imageTag, spec.abi] = spec.variant.split("/");
    if (approving && review) [spec.mapId, spec.mapDigest] = [review.id, review.digest];
    try {
      resolveAppNames(spec, mappingOnly || approveOnly);
      if (approveOnly) spec.approveOnly = true;
      await request(path, spec);
      if (approveOnly) {
        await renderMap({ ...review, approved: true });
        return;
      }
      running = true;
      if (mappingOnly) pendingMapBinding = baselineKey(spec);
      activityPhase = mappingOnly ? "mapping" : spec.designNavigation === "current" ? "comparison" : "readiness";
      renderChecks([]);
      const badge = byId("activity-status");
      badge.textContent = "Running";
      badge.dataset.status = "RUNNING";
      const message = mappingOnly ? "Mapping screens on the baseline" :
        activityPhase === "comparison" ? "Checking the open app" : "Checking readiness";
      byId("activity-meta").textContent = message;
      byId("log").textContent = message + "…";
      byId("activity").querySelector("details").open = true;
    } catch (error) {
      showError(error.message);
    } finally {
      submitting = false;
      updateButtons();
    }
  }

  document.querySelectorAll("[data-go-step]").forEach(button => button.addEventListener("click", () => {
    setStage(Number(button.dataset.goStep));
  }));
  byId("saved-results").addEventListener("click", () => setStage(5));
  byId("choose-scenario").addEventListener("click", () => {
    const problem = targetError(true);
    if (problem) showError(problem);
    else {
      setStage(3);
      if (mode() === "compare-design" && byId("design-navigation").value === "screen") loadDesignScreens();
    }
  });
  byId("review-run").addEventListener("click", () => {
    const problem = scenarioError();
    if (problem) showError(problem);
    else setStage(4);
  });
  byId("check-setup").addEventListener("click", () => {
    setStage(4);
    launch("/api/readiness");
  });
  start.addEventListener("click", () => launch(scenarioSource() === "map" ? "/api/approve-map" : "/api/start"));
  readinessButton.addEventListener("click", () => launch("/api/readiness"));
  mapButton.addEventListener("click", () => launch("/api/map-screens"));
  byId("keep-app-open").addEventListener("change", updateButtons);
  byId("mapping-prompt").addEventListener("cancel", event => event.preventDefault());
  byId("mapping-continue").addEventListener("click", () => respondToMapping("continue"));
  byId("mapping-skip").addEventListener("click", () => respondToMapping("skip"));
  byId("approve-map-only").addEventListener("click", () => launch("/api/approve-map", true));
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

  workflow.addEventListener("change", render);
  platformField.addEventListener("change", render);
  fields.addEventListener("input", () => { showError(); updateButtons(); });
  fields.addEventListener("change", updateButtons);
  byId("scenario-source").addEventListener("change", () => { showError(); updateButtons(); });
  byId("scenarios").addEventListener("input", () => { showError(); updateButtons(); });
  byId("design-field").addEventListener("input", () => { showError(); updateButtons(); });
  byId("design-navigation").addEventListener("change", () => {
    showError();
    updateButtons();
    if (byId("design-navigation").value === "screen") loadDesignScreens();
  });
  byId("load-design-screens").addEventListener("click", loadDesignScreens);
  byId("refresh").addEventListener("click", refreshDevices);
  const scenarioPicker = byId("scenario-picker");
  const addScenarios = byId("add-scenario");
  scenarioPicker.addEventListener("change", () => { addScenarios.disabled = !scenarioPicker.selectedOptions.length; });
  addScenarios.addEventListener("click", () => {
    const selected = [...scenarioPicker.selectedOptions].map(option => option.value);
    const box = byId("scenarios");
    box.value = [...new Set([...scenarioFiles(), ...selected])].join("\n");
    updateButtons();
  });
  byId("run-select").addEventListener("change", event => selectRun(event.target.value));
  refreshDevices();
  refreshHistory().catch(error => showError(error.message));
  poll();
}
