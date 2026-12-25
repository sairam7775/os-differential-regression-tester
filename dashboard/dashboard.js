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
  let handledPromptId = null;
  let pollUnavailable = false;
  let alertAudio;
  let designScreenRequest = 0;
  let choosingInput = false;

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
    if (response.ok && response.headers.get("Content-Type") === "image/png") return response.blob();
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(result.error || "The local service returned an error.");
      error.code = result.code;
      throw error;
    }
    return result;
  }

  const errorDialog = byId("error-dialog");
  let errorFocus = "";
  let attemptedTarget = false;
  let attemptedInputs = false;
  let lastFailedJob;
  try {
    lastFailedJob = sessionStorage.getItem("uiReview.lastFailedJob");
  } catch { /* Keep duplicate suppression in memory when storage is disabled. */ }

  function rememberFailure(id) {
    lastFailedJob = id;
    try {
      sessionStorage.setItem("uiReview.lastFailedJob", id);
    } catch { /* Storage may be disabled. */ }
  }

  function showError(message = "", { field = "", popup = true } = {}) {
    const error = byId("form-error");
    error.textContent = message;
    error.hidden = !message;
    if (!message || !popup || document.querySelector("dialog[open]:not(#error-dialog)")) return;
    errorFocus = field;
    setText("error-message", message);
    if (!errorDialog.open) errorDialog.showModal();
  }

  errorDialog.addEventListener("close", () => {
    const field = byId(errorFocus);
    if (field?.getClientRects().length && !field.disabled) field.focus();
  });

  function showValidation(issue, step) {
    if (step === 2) attemptedTarget = true;
    else attemptedInputs = true;
    if (stage !== step) setStage(step);
    updateButtons();
    showError(issue.message, { field: issue.field });
    if (issue.field && byId(issue.field)?.getClientRects().length) {
      byId("form-error").hidden = true;
    }
  }

  function renderFieldError(id, issue, fallback) {
    const error = byId(id);
    const previous = byId(error.dataset.field);
    const field = issue?.field ? byId(issue.field) : null;
    if (previous && previous !== field) {
      previous.removeAttribute("aria-invalid");
      const descriptions = (previous.getAttribute("aria-describedby") || "").split(" ").filter(value => value && value !== id);
      if (descriptions.length) previous.setAttribute("aria-describedby", descriptions.join(" "));
      else previous.removeAttribute("aria-describedby");
    }
    if (field) {
      field.setAttribute("aria-invalid", "true");
      const descriptions = new Set((field.getAttribute("aria-describedby") || "").split(" ").filter(Boolean));
      descriptions.add(id);
      field.setAttribute("aria-describedby", [...descriptions].join(" "));
    }
    const container = field?.closest(".field") || field?.closest("label.checkbox")?.parentElement;
    const anchor = byId(fallback);
    if (container && error.parentElement !== container) container.append(error);
    if (!container && error.previousElementSibling !== anchor) anchor.after(error);
    error.dataset.field = field?.id || "";
    error.hidden = !issue;
    setText(id, issue?.message || "");
  }

  function mode() {
    return workflow.querySelector("input:checked").value;
  }

  function scenarioSource() {
    if (mode() === "compare-design") return "file";
    return byId("scenario-source").querySelector("input:checked").value;
  }

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const use = document.createElementNS(svg.namespaceURI, "use");
    use.setAttribute("href", "dashboard/icons.svg#" + name);
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("icon");
    svg.append(use);
    return svg;
  }

  function caption(button, image, text) {
    if (button.textContent !== text || !button.querySelector("svg")) {
      button.replaceChildren(icon(image), document.createTextNode(text));
    }
  }

  for (const card of document.querySelectorAll(".mode")) card.prepend(icon(card.dataset.icon));
  for (const [name, selector] of Object.entries({
    history: "#saved-results, #manual-restore", folder: "#browse-folder", file: "#browse-scenarios",
    download: ".input-heading a[download], .result-links a[download]", open: "#result-html, #result-pdf",
    check: "#check-readiness, #check-setup, #approve-map-only", sound: "#mapping-sound-test",
    map: "#load-design-screens", design: "#manual-load", refresh: "#recheck, #manual-prepare",
    back: ".wizard-panel .secondary[data-go-step]",
  })) {
    for (const target of document.querySelectorAll(selector)) target.prepend(icon(name));
  }
  for (const next of document.querySelectorAll(".primary[data-go-step], #choose-scenario, #review-run")) {
    next.append(icon("next"));
  }

  const launchFile = "scenarios/examples/launch_screen.json";
  function selectedProcedures() {
    if (scenarioSource() === "launch") return [launchFile];
    if (scenarioSource() !== "file" || (mode() === "compare-design" && byId("design-navigation").value !== "procedure")) return [];
    return scenarioFiles();
  }

  function chooseFolderFiles({ folder, paths, pngs }) {
    const panel = byId("folder-dialog");
    const list = byId("folder-files");
    const all = byId("folder-all");
    const include = byId("folder-png");
    const apply = byId("folder-apply");
    setText("folder-name", folder);
    list.replaceChildren();
    const selected = new Set(scenarioFiles());
    const boxes = paths.map(path => {
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = path;
      box.checked = selected.has(path) || paths.length === 1;
      box.disabled = selected.has(path);
      label.append(box, document.createTextNode(path.split(/[\\/]/).pop() + (box.disabled ? " · Already added" : "")));
      list.append(label);
      return box;
    });
    const canInclude = mode() === "compare-design" && pngs > 0;
    byId("folder-png-option").hidden = !canInclude;
    include.checked = false;
    setText("folder-png-label", pngs === 1 ? "Use the Figma PNG in this folder" :
      "Use all " + pngs + " Figma PNGs in this folder");
    function refresh() {
      const count = boxes.filter(box => box.checked).length;
      all.indeterminate = count > 0 && count < boxes.length;
      all.checked = count === boxes.length;
      all.disabled = boxes.every(box => box.disabled);
      const added = boxes.filter(box => box.checked && !box.disabled).length;
      apply.textContent = added ? "Add " + added + (added === 1 ? " file" : " files") : "Apply selection";
      apply.disabled = !count || (!added && !include.checked);
    }
    list.onchange = include.onchange = refresh;
    all.onchange = () => {
      for (const box of boxes) if (!box.disabled) box.checked = all.checked;
      refresh();
    };
    apply.onclick = () => {
      if (canInclude && include.checked) byId("design-folder").value = folder;
      selectFiles([...selected, ...boxes.filter(box => box.checked).map(box => box.value)]);
      panel.close();
    };
    byId("folder-cancel").onclick = () => panel.close();
    refresh();
    panel.showModal();
  }

  let previewKey = "";
  let previewTimer;
  let previewSequence = 0;
  let previewProblem = "";

  function schedulePreview() {
    const paths = selectedProcedures();
    const active = (stage === 3 || stage === 4) && token && scenarioSource() === "file" && paths.length;
    const design = mode() === "compare-design";
    const spec = { mode: mode(), platform: platformField.value, scenarios: paths };
    if (active) {
      if (design) Object.assign(spec, designSelection());
      try { resolveAppNames(spec, true); } catch { /* Target errors are shown separately. */ }
    }
    const key = active ? JSON.stringify(spec) : "";
    if (key === previewKey) return;
    previewKey = key;
    clearTimeout(previewTimer);
    const sequence = ++previewSequence;
    const status = byId("input-preview");
    const issues = byId("preview-issues");
    issues.hidden = true;
    issues.replaceChildren();
    for (const info of document.querySelectorAll(".file-checks")) info.replaceChildren();
    previewProblem = "";
    if (!key) {
      status.dataset.state = "";
      return;
    }
    status.dataset.state = "pending";
    status.textContent = previewProblem = "Checking your files…";
    previewTimer = setTimeout(async () => {
      try {
        const result = await request("/api/input-preview", spec);
        if (sequence !== previewSequence) return;
        let total = 0, matched = 0;
        result.files.forEach(({ steps, checks }, index) => {
          total += checks.length;
          matched += checks.filter(item => item.png).length;
          const container = byId("selected-files").children[index].querySelector(".file-checks");
          const description = document.createElement("summary");
          description.textContent = steps + (steps === 1 ? " step" : " steps") + " · " +
            checks.length + (checks.length === 1 ? " checkpoint" : " checkpoints");
          const list = document.createElement("ol");
          for (const item of checks) {
            const line = document.createElement("li");
            line.textContent = item.id + (design ? " → " + (item.png || "No PNG assigned") : "");
            list.append(line);
          }
          container.replaceChildren(description, list);
          container.open = design && checks.length <= 5 && result.files.length <= 3;
        });
        for (const [name, reason] of result.issues) {
          const item = document.createElement("li");
          item.textContent = name + " — " + reason;
          issues.append(item);
        }
        issues.hidden = !result.issues.length;
        const warning = result.issues.length || (design && matched < total);
        status.dataset.state = warning ? "warning" : "ok";
        status.textContent = total + (total === 1 ? " checkpoint" : " checkpoints") +
          (design ? " · " + matched + (matched === 1 ? " PNG match" : " PNG matches") : " found") +
          (result.issues.length ? " · " + result.issues.length +
            (result.issues.length === 1 ? " PNG needs review" : " PNGs need review") : "");
        previewProblem = "";
      } catch (error) {
        if (sequence !== previewSequence) return;
        status.dataset.state = "error";
        status.textContent = previewProblem = error.message;
      }
      updateButtons();
    }, 250);
  }

  function scenarioFiles() {
    const lines = byId("scenarios").value.split(/\r?\n/).map(line =>
      line.trim().replace(/^"(.*)"$/, "$1").replace(/^'(.*)'$/, "$1").replace(/^\.\//, "")
    );
    return [...new Set(lines.filter(Boolean))];
  }

  function renderFiles() {
    previewKey = null;
    const paths = scenarioFiles();
    const selected = byId("selected-files");
    selected.replaceChildren();
    byId("file-selection").hidden = !paths.length;
    setText("file-count", paths.length + (paths.length === 1 ? " file selected" : " files selected"));
    for (const [index, path] of paths.entries()) {
      const row = document.createElement("li");
      const info = document.createElement("div");
      const actions = document.createElement("div");
      actions.className = "file-actions";
      const name = document.createElement("strong");
      const location = document.createElement("small");
      const remove = document.createElement("button");
      name.textContent = path.split(/[\\/]/).pop();
      location.textContent = path.slice(0, path.length - name.textContent.length);
      if (!/\.(xlsx|json)$/i.test(path)) {
        location.textContent = "Unsupported file type. Choose .xlsx or .json.";
        location.className = "invalid-file";
      }
      const checks = document.createElement("details");
      checks.className = "file-checks";
      info.append(name, location, checks);
      if (paths.length > 1) {
        for (const direction of [-1, 1]) {
          const move = document.createElement("button");
          const target = index + direction;
          move.type = "button";
          move.disabled = target < 0 || target >= paths.length;
          move.textContent = direction < 0 ? "↑" : "↓";
          move.title = "Move " + name.textContent + (direction < 0 ? " earlier" : " later");
          move.setAttribute("aria-label", move.title);
          move.addEventListener("click", () => {
            const ordered = [...paths];
            ordered.splice(index, 1);
            ordered.splice(target, 0, path);
            selectFiles(ordered);
            const buttons = selected.children[target].querySelectorAll("button");
            const next = buttons[direction < 0 ? 0 : 1];
            (next.disabled ? buttons[direction < 0 ? 1 : 0] : next).focus();
          });
          actions.append(move);
        }
      }
      remove.type = "button";
      remove.className = "text-button";
      remove.textContent = "Remove";
      remove.setAttribute("aria-label", "Remove " + name.textContent);
      remove.addEventListener("click", () => {
        selectFiles(paths.filter(item => item !== path));
        (selected.children[index]?.querySelector(".text-button") || selected.lastChild?.querySelector(".text-button") ||
          byId("browse-scenarios")).focus();
      });
      actions.append(remove);
      row.append(info, actions);
      selected.append(row);
    }
    for (const box of byId("scenario-picker").querySelectorAll("input")) box.checked = paths.includes(box.value);
    showError();
    updateButtons();
  }

  function selectFiles(paths) {
    byId("scenarios").value = [...new Set(paths)].join("\n");
    renderFiles();
  }

  function renderLibrary() {
    const list = byId("scenario-picker");
    const query = byId("file-search").value.toLowerCase().trim();
    const selected = scenarioFiles();
    list.replaceChildren();
    for (const path of inventory?.scenarios || []) {
      if (!path.toLowerCase().includes(query)) continue;
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = path;
      box.checked = selected.includes(path);
      box.addEventListener("change", () => selectFiles(box.checked ?
        [...scenarioFiles(), path] : scenarioFiles().filter(value => value !== path)));
      label.append(box, document.createTextNode(path.replace(/^scenarios\//, "")));
      list.append(label);
    }
    if (!list.children.length) list.textContent = query ? "No matching scenarios." : "No project scenarios found.";
  }

  async function chooseInput(button, kind, input) {
    if (choosingInput || !token) return;
    choosingInput = true;
    const original = [...button.childNodes];
    updateButtons();
    button.textContent = "Choosing…";
    showError();
    try {
      const result = await request("/api/choose-input", { kind });
      const { paths } = result;
      if (!paths.length) return;
      if (kind === "scenario-folder") {
        chooseFolderFiles(result);
      } else if (kind === "scenarios") {
        selectFiles([...scenarioFiles(), ...paths]);
      } else if (input.isConnected) {
        input.value = paths[0];
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
    } catch (error) {
      showError(error.message);
    } finally {
      choosingInput = false;
      button.replaceChildren(...original);
      updateButtons();
    }
  }

  function addBrowseButton(input, kind) {
    const group = document.createElement("div");
    group.className = "path-picker";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary";
    caption(button, kind === "folder" ? "folder" : "file", kind === "folder" ? "Browse folder…" : "Browse…");
    button.setAttribute("aria-label", "Browse for " + input.labels[0].textContent);
    button.addEventListener("click", () => chooseInput(button, kind, input));
    input.replaceWith(group);
    group.append(input, button);
  }

  const manualScreens = [];
  let prepared = null;
  let preparationTimeout;
  let retaking = null;

  const designPicker = byId("manual-reference");
  let loadedDesigns = [];
  let activeReference = null;
  let previouslyPrepared = false;
  let manualRead = 0;
  let scanTimer;
  let previewUrl = "";

  function isCaptured(design) {
    return manualScreens.some(row => row.png === design.png && row.referenceDigest === design.referenceDigest &&
      row.size[0] === design.size[0] && row.size[1] === design.size[1]);
  }

  function refreshProgress() {
    const total = loadedDesigns.length;
    byId("design-progress").hidden = !total;
    const index = loadedDesigns.indexOf(activeReference);
    const done = loadedDesigns.map(isCaptured);
    const count = done.filter(Boolean).length;
    const remaining = total - count;
    const next = byId("manual-next");
    const pending = done.findIndex((saved, i) => !saved && i > index);
    const nextIndex = pending >= 0 ? pending : done.indexOf(false);
    next.hidden = nextIndex < 0 || nextIndex === index;
    next.dataset.index = nextIndex;
    loadedDesigns.forEach((design, i) => {
      const label = (i + 1) + ". " + design.name + " · " + design.size.join(" × ") + (done[i] ? " · Captured" : "");
      if (designPicker.options[i].text !== label) designPicker.options[i].text = label;
    });
    if (total) {
      setText("design-progress-count", count + " of " + total + " Figma " + (total === 1 ? "design" : "designs") + " captured");
      setText("design-progress-left", remaining ? remaining + " remaining" : "All designs captured");
      byId("design-progress").dataset.complete = remaining === 0;
      byId("design-progress-bar").max = total;
      byId("design-progress-bar").value = count;
    }
    if (activeReference) {
      const captured = isCaptured(activeReference);
      setText("figma-position", index < 0 ? "Figma reference" : "Figma design " + (index + 1) + " of " + total);
      setText("figma-state", retaking ? "Retaking" : captured ? "Captured" : "To capture");
      byId("figma-state").dataset.done = captured;
      setText("figma-filename", activeReference.png.split(/[\\/]/).pop());
    }
  }

  function clearPreview() {
    const image = byId("figma-preview");
    image.hidden = true;
    image.removeAttribute("src");
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = "";
    byId("figma-panel").hidden = true;
    activeReference = null;
  }

  async function previewDesign(design, sequence) {
    clearPreview();
    activeReference = design;
    byId("figma-panel").hidden = false;
    setText("figma-preview-status", "Loading preview…");
    refreshProgress();
    try {
      const blob = await request("/api/manual-preview", { png: design.png, referenceDigest: design.referenceDigest });
      if (sequence !== manualRead) return;
      const image = byId("figma-preview");
      image.alt = "Figma reference for " + design.name;
      previewUrl = URL.createObjectURL(blob);
      image.src = previewUrl;
      await image.decode();
      if (sequence !== manualRead) return;
      setText("figma-preview-status", "");
      image.hidden = false;
    } catch (error) {
      if (sequence !== manualRead) return;
      setText("figma-preview-status", "Preview unavailable. Reload the designs.");
      throw error;
    }
  }

  async function loadDesigns(source, sequence) {
    byId("manual-preparation").classList.remove("error-text");
    setText("manual-preparation", "Reading Figma PNGs…");
    const { images } = await request("/api/manual-images", { source });
    if (sequence !== manualRead) return;
    loadedDesigns = images;
    designPicker.replaceChildren(...images.map(image => new Option(image.name, image.png)));
    const first = images.findIndex(image => !isCaptured(image));
    designPicker.selectedIndex = Math.max(0, first);
    await previewDesign(images[designPicker.selectedIndex], sequence);
  }

  async function restoreDevice() {
    if (!prepared) return;
    const id = prepared.id;
    try {
      await request("/api/restore-screen", { preparation: id });
    } catch (error) {
      if (error.code !== "PREPARATION_EXPIRED") throw error;
    }
    if (prepared?.id === id) {
      clearTimeout(preparationTimeout);
      prepared = null;
      setText("manual-preparation", "Preparation ended. Select a design or use Prepare again.");
      updateButtons();
    }
  }

  async function prepareDevice(previous = null, scan = false) {
    if (submitting || running || choosingInput) return;
    submitting = true;
    updateButtons();
    showError();
    clearTimeout(scanTimer);
    const sequence = ++manualRead;
    setText("manual-status", "");
    byId("manual-preparation").classList.remove("error-text");
    try {
      await restoreDevice();
      const target = manualTarget();
      checkManualTarget(target);
      const priorReference = activeReference;
      retaking = null;
      if (previous && !previous.png) throw new Error("Choose a reference PNG before retaking.");
      if (scan) {
        await loadDesigns(byId("manual-folder").value.trim(), sequence);
      } else if (previous) {
        // A retake replaces one capture, not the operator's loaded folder.
        const { images: [reference] } = await request("/api/manual-images", { source: previous.png });
        const index = loadedDesigns.findIndex(image => image.png === reference.png);
        if (index >= 0) loadedDesigns[index] = reference;
        designPicker.selectedIndex = index;
        await previewDesign(reference, sequence);
      } else {
        const design = loadedDesigns[designPicker.selectedIndex];
        if (!design) throw new Error("Load a Figma PNG or folder first.");
        await previewDesign(design, sequence);
      }
      if (sequence !== manualRead || stage !== 3 || byId("design-navigation").value !== "manual") return;
      if (previous || !byId("manual-name").value.trim() || activeReference !== priorReference) {
        byId("manual-name").value = previous?.name || activeReference.name;
      }
      const manualDensity = target.platform === "android" ? byId("manual-density").value || null : null;
      setText("manual-preparation", "Preparing the device…");
      const references = loadedDesigns.includes(activeReference) ? loadedDesigns : [activeReference];
      prepared = await request("/api/prepare-screen", { ...target, manualPng: activeReference.png, manualDensity,
        reviewLayout: byId("design-layout-review").checked,
        referenceDigest: activeReference.referenceDigest,
        referenceScope: references.map(image => image.referenceDigest),
        referenceIds: references.map(image => image.referenceId) });
      retaking = previous;
      refreshProgress();
      previouslyPrepared = true;
      const display = prepared.display;
      const settings = byId("design-layout-review").checked ? "Device size unchanged. Unequal sizes receive layout review." : display.applied ? display.applied.density + " dpi (" + display.source + ")" :
        "iOS retains its native size. Capture must match the export.";
      setText("manual-preparation", "Ready · " + prepared.size.join(" × ") + " px · " + settings +
        " · Open the target page now. Preparation expires in 5 minutes.");
      preparationTimeout = setTimeout(() => restoreDevice().catch(e => showError(e.message)), 300000);
      if (stage !== 3 || byId("design-navigation").value !== "manual") await restoreDevice();
    } catch (error) {
      if (!prepared) {
        refreshProgress();
        setText("manual-preparation", "Preparation incomplete.");
      }
      showError(error.message);
    } finally {
      submitting = false;
      updateButtons();
    }
  }

  byId("manual-load").onclick = () => prepareDevice(null, !activeReference);
  byId("manual-reload").onclick = () => byId("manual-folder").dispatchEvent(new Event("input", { bubbles: true }));
  designPicker.onchange = () => prepareDevice();
  byId("manual-next").onclick = event => {
    designPicker.selectedIndex = Number(event.currentTarget.dataset.index);
    prepareDevice();
  };
  byId("manual-prepare").onclick = () => prepareDevice(retaking);
  byId("manual-restore").onclick = () => restoreDevice().catch(e => showError(e.message));
  byId("manual-folder").oninput = () => {
    const sequence = ++manualRead;
    clearTimeout(scanTimer);
    clearPreview();
    loadedDesigns = [];
    previouslyPrepared = false;
    designPicker.replaceChildren();
    retaking = null;
    refreshProgress();
    setText("manual-status", "");
    byId("manual-preparation").classList.remove("error-text");
    byId("manual-name").value = "";
    restoreDevice().catch(e => showError(e.message));
    const source = byId("manual-folder").value.trim();
    if (!source) return setText("manual-preparation", "Choose a folder or a PNG.");
    // Inspect local files only. Device settings change on explicit preparation.
    scanTimer = setTimeout(async () => {
      try {
        await loadDesigns(source, sequence);
        if (sequence === manualRead) setText("manual-preparation", "Check the preview, then prepare the device.");
      } catch (error) {
        if (sequence === manualRead) {
          byId("manual-preparation").classList.add("error-text");
          setText("manual-preparation", error.message);
        }
      } finally {
        if (sequence === manualRead) updateButtons();
      }
    }, 300);
  };
  byId("manual-density").oninput = () => restoreDevice().catch(e => showError(e.message));
  window.addEventListener("pagehide", () => {
    if (prepared) fetch("/api/restore-screen", {method: "POST", keepalive: true,
      headers: {"Content-Type": "application/json", "X-OSDiff-Token": token},
      body: JSON.stringify({preparation: prepared.id})}).catch(() => {});
  });



  function manualTarget() {
    const target = { ...formValues(), platform: platformField.value, mode: mode() };
    resolveAppNames(target, true);
    return target;
  }

  function checkManualTarget(target) {
    if (manualScreens.some(row => row.device !== target.device || row.platform !== target.platform ||
        row.baselineAppId !== target.baselineAppId)) {
      throw new Error("Return to the device and app used for these captures or remove them to start a new batch.");
    }
  }

  function manualRow(target, saved) {
    return { ...target, ...saved, originalPng: saved.png, originalDigest: saved.referenceDigest };
  }

  function renderManual() {
    refreshProgress();
    byId("manual-saved").open = false;
    const list = byId("manual-list");
    list.replaceChildren();
    const count = manualScreens.length;
    setText("manual-count", count ? count + (count === 1 ? " captured screen" : " captured screens") : "No screens captured yet");
    for (const row of manualScreens) {
      const card = document.createElement("div");
      card.className = "manual-row";
      const preview = document.createElement("a");
      preview.href = "/manual/" + row.id;
      preview.target = "_blank";
      preview.rel = "noopener";
      const image = document.createElement("img");
      image.src = preview.href;
      image.alt = "View " + row.name;
      preview.append(image);
      const field = document.createElement("div");
      field.className = "field";
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.id = "png-" + row.id;
      label.htmlFor = input.id;
      label.textContent = row.name + " · " + row.size.join(" × ") + " px";
      input.value = row.png;
      input.placeholder = row.name + ".png from folder, or choose a PNG";
      input.addEventListener("input", async () => {
        const source = input.value.trim();
        row.png = source;
        row.referenceDigest = null;
        refreshProgress();
        updateButtons();
        if (!source.toLowerCase().endsWith(".png")) return;
        try {
          const { images } = await request("/api/manual-images", { source });
          if (row.png === source && images.length === 1) {
            if (images[0].png === row.originalPng && images[0].referenceDigest !== row.originalDigest) {
              showError("The reference changed. Use Retake to capture this design again.");
              return;
            }
            row.png = images[0].png;
            row.referenceDigest = images[0].referenceDigest;
            refreshProgress();
            updateButtons();
          }
        } catch (error) { if (row.png === source) showError(error.message); }
      });
      field.append(label, input);
      const actions = document.createElement("div");
      actions.className = "manual-actions";
      const download = document.createElement("a");
      download.href = preview.href;
      download.download = row.name + ".png";
      download.textContent = "Save PNG";
      actions.append(download);
      for (const [title, callback] of [
        ["Retake", () => prepareDevice(row)],
        ["Remove", () => {
          if (retaking === row) retaking = null;
          manualScreens.splice(manualScreens.indexOf(row), 1);
          renderManual();
          setText("manual-status", "Removed " + row.name + " from this batch.");
          showError();
          updateButtons();
        }],
      ]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = title;
        button.addEventListener("click", callback);
        actions.append(button);
      }
      card.append(preview, field, actions);
      list.append(card);
      addBrowseButton(input, "png");
    }
  }

  byId("manual-saved").addEventListener("toggle", async event => {
    if (!event.currentTarget.open) return;
    const previous = byId("manual-previous");
    previous.textContent = "Loading…";
    try {
      const target = manualTarget();
      checkManualTarget(target);
      const { screens } = await request("/api/saved-captures", target);
      previous.replaceChildren();
      for (const screen of screens) {
        if (manualScreens.some(row => row.name.normalize().toLowerCase() === screen.name.normalize().toLowerCase())) continue;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = screen.name + " · " + new Date(screen.capturedAt).toLocaleString();
        button.addEventListener("click", () => {
          if (submitting || running || manualScreens.length >= 50) return;
          manualScreens.push(manualRow(target, screen));
          renderManual();
          showError();
          updateButtons();
        });
        previous.append(button);
      }
      if (!previous.childElementCount) previous.textContent = "No other saved screens for this app and device.";
    } catch (error) {
      previous.textContent = error.message;
    }
  });

  async function captureManual() {
    if (!prepared) return showError("Prepare a design before capturing.");
    const previous = retaking;
    if (submitting || running || choosingInput || !token) return;
    const name = previous ? previous.name : byId("manual-name").value.trim();
    if (!name) return showError("Enter the open screen’s name.");
    if (!previous && manualScreens.some(row => row.name.normalize().toLowerCase() === name.normalize().toLowerCase())) {
      return showError("That name is already in the batch. Use Retake or enter a unique name.");
    }
    if (!previous && manualScreens.length >= 50) return showError("This batch already has 50 screens.");
    submitting = true;
    updateButtons();
    showError();
    try {
      const target = manualTarget();
      checkManualTarget(target);
      setText("figma-state", "Capturing…");
      setText("manual-status", "Capturing " + name + "… Keep the screen still.");
      const saved = await request("/api/capture-screen", { ...target, name, preparation: prepared.id });
      const row = manualRow(target, saved);
      if (previous) manualScreens[manualScreens.indexOf(previous)] = row;
      else manualScreens.push(row);
      retaking = null;
      byId("manual-name").value = "";
      renderManual();
      setText("manual-status", "Saved " + name + (byId("manual-next").hidden ?
        ". Review the captured screens below." : ". Choose Next uncaptured design when ready."));
    } catch (error) {
      refreshProgress();
      setText("manual-status", "Capture was not added. Resolve the issue, then choose Prepare again to retry this design.");
      showError(error.message);
    } finally {
      try { await restoreDevice(); } catch (error) { showError(error.message); }
      submitting = false;
      updateButtons();
    }
  }

  function designSelection() {
    const navigation = byId("design-navigation").value;
    const spec = {
      designNavigation: navigation,
      reviewLayout: byId("design-layout-review").checked,
      systemBars: byId("design-bars").value,
      knownDifferences: Array.from(document.querySelectorAll('input[name="setup-difference"]:checked'), el => el.value),
      dynamicRegions: Array.from(byId("design-areas").children, row => ({
        file: row.querySelector('input[type="text"]').value.trim(),
        box: Array.from(row.querySelectorAll('input[type="number"]'), field => field.valueAsNumber)
      }))
    };
    if (!spec.reviewLayout && platformField.value === "android" && !["current", "manual"].includes(navigation) && byId("design-match-viewport").checked) {
      spec.designViewport = "match";
      const density = byId("design-density").value;
      if (density) spec.designDensity = density;
    }
    if (navigation === "procedure") {
      spec.designFolder = byId("design-folder").value.trim();
      spec.designManifest = byId("design-manifest").value.trim();
      if (!spec.designManifest) spec.designRevision = byId("design-workbook-revision").value.trim();
    } else {
      spec.designPng = byId("design-png").value.trim();
      spec.designRevision = byId("design-revision").value.trim();
      spec.designBudget = Number(byId("design-budget").value) / 100;
      spec.designIgnoreTop = Number(byId("design-ignore-top").value);
      spec.designIgnoreBottom = Number(byId("design-ignore-bottom").value);
      if (navigation === "manual") {
        delete spec.designPng;
        spec.manualFolder = "";
        spec.manualScreens = manualScreens.map(({ id, png, referenceDigest }) => ({ id, png, referenceDigest }));
      } else if (navigation === "screen") {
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
    status.classList.remove("error-text");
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
      status.classList.add("error-text");
      status.textContent = error.message;
      showError(error.message, { field: "design-screen" });
    } finally {
      updateButtons();
    }
  }

  function setText(id, message) {
    const element = byId(id);
    if (element.textContent !== message) element.textContent = message;
  }

  function setStage(step, focus = true) {
    if (step !== 3 && prepared) restoreDevice().catch(e => showError(e.message));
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
      } else if (named.length <= 1 && idPattern.test(value)) {
        spec[input.name] = value;
      } else {
        const error = new Error(named.length > 1 ?
          "More than one installed app has that name. Choose the entry with the intended app ID." :
          "Choose an installed app from the list or enter its package or bundle ID.");
        error.field = input.id;
        throw error;
      }
    }
  }

  function checkbox(name, label, checked) {
    const wrapper = document.createElement("label");
    wrapper.className = "checkbox wide";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = name;
    input.id = "field-" + name;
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
    byId("form-hint").after(byId("target-error"));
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
      const appPath = control("appPath", android ? "Local APK" : "Local Simulator .app", values,
        { wide: true, placeholder: android ? "apps/my-app.apk" : "apps/MyApp.app" });
      addBrowseButton(appPath, android ? "apk" : "app");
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
    for (const diagnostic of available?.diagnostics || []) hint += " " + diagnostic;
    start.dataset.ready = ready ? "yes" : "no";
    mapButton.dataset.ready = canMap ? "yes" : "no";
    byId("form-hint").textContent = hint;
    byId("store-tools").hidden = testType === "run";
    renderStore();
    updateButtons();
  }

  function issue(message, field = "") { return { message, field }; }

  function duplicatePhone() {
    if (mode() !== "market-run") return false;
    const { baselineDevice, candidateDevice } = formValues();
    return !!baselineDevice && baselineDevice === candidateDevice;
  }

  function targetError(baselineOnly, diagnose = false) {
    return targetIssue(baselineOnly, diagnose)?.message || "";
  }

  function targetIssue(baselineOnly, diagnose = false) {
    if (!inventory) return issue("Wait for the local device list to load.");
    if (!inventory[platformField.value]?.supported) return issue(byId("form-hint").textContent);
    const testType = mode();
    const values = formValues();
    if (testType === "compare-design") {
      if (!values.device) return issue("Select the device that has the app installed.", "field-device");
      if (!values.baselineAppId?.trim()) return issue("Choose the app under test.", "field-baselineAppId");
    } else if (testType === "compare-installed") {
      if (!values.device) return issue("Select the device that has the apps installed.", "field-device");
      if (!values.baselineAppId?.trim()) return issue("Choose the baseline app.", "field-baselineAppId");
      if (!baselineOnly && !diagnose && !values.candidateAppId?.trim()) return issue("Choose the candidate app.", "field-candidateAppId");
    } else if (testType === "market-run") {
      if (!values.baselineDevice) return issue("Choose the baseline phone.", "field-baselineDevice");
      if (!baselineOnly && values.baselineDevice === values.candidateDevice) return issue("Baseline and candidate are set to the same phone. Select a different connected phone under Candidate phone and OS. If only one phone is listed, connect a second phone and select Refresh devices.", "field-candidateDevice");
      if (!values.appId?.trim()) return issue("Choose the store app on the baseline phone.", "field-appId");
      if (!baselineOnly && !values.candidateDevice) return issue("Choose the candidate phone.", "field-candidateDevice");
      if (!baselineOnly && platformField.value === "ios" && !values.appStoreConfirmed) {
        return issue("Confirm the app came from the App Store on both phones.", "field-appStoreConfirmed");
      }
    } else {
      if (mapButton.dataset.ready !== "yes") return issue(byId("form-hint").textContent);
      if (!values.appPath?.trim()) return issue("Enter the path to the local app.", "field-appPath");
      if (!values.baselineOS) return issue("Choose the baseline OS version.", "field-baselineOS");
      if (!baselineOnly && !values.candidateOS) return issue("Choose the candidate OS version.", "field-candidateOS");
      const osLevel = version => platformField.value === "android" ? version?.split(".")[0] : version;
      if (!baselineOnly && (osLevel(values.baselineOS) === osLevel(values.candidateOS) || start.dataset.ready !== "yes")) {
        return issue("Choose two different OS versions supported by the selected image or simulator model.", "field-candidateOS");
      }
    }
    try {
      resolveAppNames(values, baselineOnly);
    } catch (error) {
      return issue(error.message, error.field);
    }
    if (!baselineOnly && testType === "compare-installed" && values.baselineAppId === values.candidateAppId) {
      return issue("Choose two different installed apps.", "field-candidateAppId");
    }
    return null;
  }

  function baselineKey(spec) {
    const keys = { "compare-installed": ["device", "baselineAppId"], "market-run": ["baselineDevice", "appId"],
      run: ["appPath", "appId", "variant", "simulatorModel", "baselineOS"] }[spec.mode];
    return JSON.stringify([spec.mode, spec.platform, ...keys.map(key => String(spec[key] || "").trim())]);
  }

  function scenarioIssue() {
    const usesFiles = scenarioSource() === "file" &&
      (mode() !== "compare-design" || byId("design-navigation").value === "procedure");
    if (usesFiles && scenarioFiles().some(path => !/\.(xlsx|json)$/i.test(path))) {
      return issue("Choose Excel (.xlsx) or JSON (.json) files. Remove any other file types.");
    }
    if (mode() === "compare-design") {
      const spec = designSelection();
      for (const field of byId("design-areas").querySelectorAll('input[type="number"]')) {
        if (!field.value || !field.validity.valid) return issue("Enter whole pixel values for the ignored area. Width and height must be positive.", field.id);
      }
      if (spec.designDensity && !byId("design-density").validity.valid) return issue("Enter a density from 72 to 1000 dpi.", "design-density");
      if (spec.designNavigation === "procedure") {
        if (!scenarioFiles().length) return issue("Add at least one JSON or Excel procedure.");
        if (!spec.designFolder && !spec.designManifest && !scenarioFiles().some(path => /\.xlsx$/i.test(path))) {
          return issue("Enter a Figma PNG folder or manifest, or add an Excel procedure with PNG references.", "design-folder");
        }
      } else {
        if (spec.designNavigation === "manual") {
          if (!manualScreens.length) return issue("Capture at least one screen.", "manual-folder");
          try { checkManualTarget(manualTarget()); } catch (error) { return issue(error.message, error.field); }
          if (!spec.manualFolder && manualScreens.some(row => !row.png || !row.referenceDigest)) return issue("Choose a folder or a PNG for every captured screen.");
        } else {
          if (!spec.designScreenName) return issue("Choose or name the target screen.", spec.designNavigation === "screen" ? "design-screen" : "design-current-name");
          if (!spec.designPng) return issue("Enter the reference PNG path.", "design-png");
        }
        if (!spec.designRevision) return issue("Enter the design revision.", "design-revision");
        if (!byId("design-budget").value || !byId("design-budget").validity.valid) {
          return issue("Enter a changed-pixel limit from 0 to 10%.", "design-budget");
        }
        if (!byId("design-ignore-top").validity.valid || !byId("design-ignore-bottom").validity.valid) {
          return issue("Enter a valid whole-pixel value for the ignored edge.", !byId("design-ignore-top").validity.valid ? "design-ignore-top" : "design-ignore-bottom");
        }
        return null;
      }
    }
    if (scenarioSource() === "launch") return null;
    if (scenarioSource() === "file") return scenarioFiles().length ? (previewProblem ? issue(previewProblem) : null) : issue("Add at least one scenario file.");
    if (!review?.canApprove || !mapDocument) return issue("Map the baseline app and review its draft first.");
    if (mapBinding?.id === review.id) {
      const values = { ...formValues(), mode: mode(), platform: platformField.value };
      try {
        resolveAppNames(values, true);
      } catch (error) {
        return issue(error.message, error.field);
      }
      if (baselineKey(values) !== mapBinding.key) return issue("The baseline changed. Map it again or restore the original selection.");
    }
    return null;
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
    const manual = design?.designNavigation === "manual";
    const pairs = design ? [["Device", chosen("device")], ["App under test", values.baselineAppId],
      ...(design.designFolder ? [["Figma PNG folder", design.designFolder]] : []),
      ...(manual ? [["Design revision", design.designRevision], ["PNG folder", design.manualFolder || "Individual files"],
        ...manualScreens.map(row => [row.name, row.png || row.name + ".png"])] : design.designManifest ? [["Design manifest", design.designManifest]] : design.designPng ?
        [["Reference PNG", design.designPng]] : design.designFolder ? [] : [["Design references", "Excel checkpoint rows"]]),
      ["System bars", design.systemBars === "auto" ? "Exclude measured bars" : "Include in comparison"],
      ...design.dynamicRegions.map(area => ["Ignore · " + (area.file || "All designs"), area.box.join(", ") + " px"]),
      ...(design.knownDifferences.length ? [["Review setup", design.knownDifferences.join(", ")]] : []),
      ["Viewport", design.reviewLayout ? "Native size · layout review for unequal sizes" : manual ? "Saved capture sizes" : design.designViewport === "match" ?
        (design.designDensity ? "Match Figma at " + design.designDensity + " dpi" : "Match Figma, keeping device density") : "Current device viewport"]]
      : mode() === "compare-installed" ? [["Device", chosen("device")],
      ["Baseline app", values.baselineAppId], ["Candidate app", values.candidateAppId]] :
      mode() === "market-run" ? [["Baseline phone", chosen("baselineDevice")],
        ["Candidate phone", chosen("candidateDevice")], ["Store app", values.appId]] :
        [["App", values.appPath], ["Virtual target", chosen("simulatorModel") || chosen("variant")],
          ["Baseline OS", chosen("baselineOS")], ["Candidate OS", chosen("candidateOS")]];
    const scenario = scenarioSource() === "launch" ? "Launch screen only · 1 checkpoint" : scenarioSource() === "file" ? scenarioFiles().join(", ") :
      mapDocument && "Screen map · " + mapDocument.screenMap.screens.length + " states · Partial coverage";
    const platformName = platformField.value === "ios" ? "iOS" : "Android";
    for (const [name, value] of [["Platform", platformName], ...pairs, ...(manual ? [] : [designScreen ? ["Screen", designScreen] : ["Scenario", scenario]])]) {
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = name;
      detail.textContent = value || "Not selected";
      summary.append(term, detail);
    }
  }

  function updateButtons() {
    schedulePreview();
    const busy = running || submitting || choosingInput || !token;
    for (const button of document.querySelectorAll("#browse-scenarios, #browse-folder, #recheck, .path-picker button")) {
      button.disabled = busy;
    }
    const mapping = scenarioSource() === "map";
    const design = mode() === "compare-design";
    const navigation = design ? byId("design-navigation").value : "";
    const manual = navigation === "manual";
    const currentDesign = navigation === "current" || manual;
    byId("manual-design").hidden = !manual;
    byId("single-png").hidden = manual;
    byId("manual-capture").disabled = busy || !prepared || !!targetError(true);
    byId("manual-name").disabled = busy || !prepared || !!retaking;
    byId("manual-saved").hidden = busy || !!prepared;
    caption(byId("manual-capture"), "camera", retaking ? "Replace capture" : "Capture current screen");
    byId("design-layout-review").disabled = busy || !!prepared;
    byId("manual-density-field").hidden = platformField.value !== "android" || byId("design-layout-review").checked;
    byId("manual-load").hidden = !!prepared || previouslyPrepared;
    caption(byId("manual-load"), "design", activeReference ? "Prepare device" : "Load designs and prepare device");
    byId("manual-load").disabled = busy || !byId("manual-folder").value.trim() || !!targetError(true);
    byId("manual-prepare").hidden = !!prepared || !previouslyPrepared;
    byId("manual-restore").hidden = !prepared;
    byId("manual-reload").hidden = !!prepared || !loadedDesigns.length;
    byId("manual-reload").disabled = busy;
    byId("manual-restore").disabled = busy || !prepared;
    byId("manual-prepare").disabled = busy || (!designPicker.value && !retaking);
    byId("manual-next").disabled = busy || !!targetError(true);
    designPicker.disabled = busy || !loadedDesigns.length;
    for (const id of ["manual-folder", "manual-density"]) byId(id).disabled = busy;

    for (const field of byId("manual-list").querySelectorAll("input, button")) field.disabled = busy || !!prepared;
    const inputIssue = scenarioIssue();
    const scenarioProblem = inputIssue?.message || "";
    const target = targetIssue(false);
    renderFieldError("target-error", attemptedTarget || duplicatePhone() ? target : null, "form-hint");
    renderFieldError("input-error", attemptedInputs && inputIssue?.field ? inputIssue : null, "scenario-hint");
    const runProblem = target?.message || scenarioProblem;
    const hasDraft = !!review?.canApprove && !!mapDocument;
    const baselineProblem = targetError(true);
    const keepOpenAvailable = !!inventory?.keepOpenMapping && mode() !== "run";
    byId("keep-open-field").hidden = !keepOpenAvailable;
    byId("keep-app-open").disabled = busy || !keepOpenAvailable;
    const keepOpen = keepOpenAvailable && byId("keep-app-open").checked;
    byId("keep-open-note").hidden = !keepOpen;
    byId("assist-field").hidden = !keepOpen;
    byId("assist-mapping").disabled = busy || !keepOpen;
    byId("assist-note").hidden = !keepOpen || !byId("assist-mapping").checked;
    byId("scenario-map").hidden = !mapping;
    byId("launch-note").hidden = scenarioSource() !== "launch";
    byId("scenario-files").hidden = scenarioSource() !== "file" || (design && navigation !== "procedure");
    byId("scenario-source").hidden = design;
    byId("baseline-note").hidden = design;
    byId("design-method").hidden = !design;
    byId("design-field").hidden = !design;
    byId("design-procedure").hidden = navigation !== "procedure";
    byId("design-workbook-revision").disabled = !!byId("design-manifest").value.trim();
    byId("design-map-field").hidden = navigation !== "screen";
    byId("design-reference").hidden = !design || navigation === "procedure";
    byId("design-current-field").hidden = navigation !== "current";
    byId("design-open-note").hidden = navigation !== "current";
    byId("design-viewport-field").hidden = !design || byId("design-layout-review").checked || platformField.value !== "android" || currentDesign;
    byId("design-density-field").hidden = !byId("design-match-viewport").checked;
    byId("load-design-screens").disabled = busy || !!baselineProblem;
    const hint = mapping ? baselineProblem || (hasDraft ? scenarioProblem : "") : scenarioProblem;
    setText("scenario-hint", hint === previewProblem || (attemptedInputs && inputIssue?.field) ? "" : hint);
    byId("scenario-hint").classList.toggle("error-text", !!hint);
    mapButton.disabled = busy || !!baselineProblem;
    mapButton.className = hasDraft ? "secondary" : "primary";
    caption(mapButton, "map", hasDraft ? "Map baseline again" : "Map baseline screens");
    byId("review-run").hidden = mapping && !hasDraft;
    byId("review-run").disabled = busy || (manual && !!prepared) || byId("input-preview").dataset.state === "pending";
    const canExportMap = !!inventory?.mappedWorkbook;
    byId("map-excel").hidden = !canExportMap;
    byId("map-export-status").hidden = !canExportMap;
    byId("approve-map-only").hidden = !canExportMap || !hasDraft || !!review?.approved;
    byId("approve-map-only").disabled = busy || !!baselineProblem || !!scenarioProblem;
    byId("check-setup").disabled = busy || !token || currentDesign;
    readinessButton.disabled = busy || !token || currentDesign;
    caption(start, "play", design ? "Compare with Figma" : mapping && !review?.approved ? "Approve scenario and run" : "Start comparison");
    start.disabled = busy || !token || (stage !== 4 && !!runProblem);
    if (stage === 4) {
      setText("run-description", manual ? "Review the saved screens and reference files. Comparison uses the stored screenshots." :
        currentDesign ? "Keep the selected screen open until capture finishes." : "The tool checks readiness before it runs the scenario.");
      renderSelection();
      byId("run-hint").classList.toggle("error-text", !!runProblem);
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
      renderLibrary();
      render();
    } catch (error) {
      showError(error.message);
    } finally {
      caption(button, "refresh", "Refresh devices");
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

  const soundSetting = byId("mapping-sound");
  const promptSound = byId("mapping-prompt-sound");
  try {
    soundSetting.checked = localStorage.getItem("uiReview.mappingSound") !== "off";
  } catch { /* Browser storage is optional. */ }
  promptSound.checked = soundSetting.checked;

  async function mappingSound(play, preview = false) {
    if (!preview && !soundSetting.checked) return;
    const status = byId("mapping-sound-status");
    const feedback = byId("mapping-audio-error");
    try {
      alertAudio ??= new (window.AudioContext || window.webkitAudioContext)();
      if (alertAudio.state !== "running") {
        if (navigator.userActivation && !navigator.userActivation.isActive && play) throw new Error("Audio suspended");
        await alertAudio.resume();
      }
      feedback.hidden = true;
      status.hidden = true;
      if (!play || (!preview && !soundSetting.checked)) return;
      const now = alertAudio.currentTime;
      for (const [offset, frequency] of [[0, 660], [0.19, 880]]) {
        const tone = alertAudio.createOscillator();
        const gain = alertAudio.createGain();
        tone.frequency.value = frequency;
        const startTime = now + offset;
        gain.gain.setValueAtTime(0, startTime);
        gain.gain.linearRampToValueAtTime(0.12, startTime + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, startTime + 0.32);
        tone.connect(gain).connect(alertAudio.destination);
        tone.start(startTime);
        tone.stop(startTime + 0.33);
      }
    } catch {
      status.textContent = "Sound unavailable. Check browser audio permissions and try Test sound.";
      feedback.textContent = "Sound unavailable. Toggle Sound alerts to try again.";
      status.hidden = feedback.hidden = false;
    }
  }

  for (const input of [soundSetting, promptSound]) {
    input.addEventListener("change", () => {
      soundSetting.checked = promptSound.checked = input.checked;
      try {
        localStorage.setItem("uiReview.mappingSound", input.checked ? "on" : "off");
      } catch { /* Keep the setting for this page. */ }
      if (input.checked) mappingSound(true);
      else byId("mapping-sound-status").hidden = byId("mapping-audio-error").hidden = true;
    });
  }
  byId("mapping-sound-test").addEventListener("click", () => mappingSound(true, true));

  function renderMappingPrompt(prompt) {
    const dialog = byId("mapping-prompt");
    if (prompt && prompt.id === handledPromptId) return;
    if (!prompt) {
      mappingPrompt = null;
      if (dialog.open) dialog.close();
      return;
    }
    if (prompt.id !== mappingPrompt?.id) {
      mappingPrompt = prompt;
      byId("mapping-prompt-error").hidden = true;
      setText("mapping-prompt-title", prompt.terminal ? "Mapping stopped" : "User operation required");
      setText("mapping-prompt-message", prompt.message);
      byId("mapping-prompt-message").classList.toggle("error", !!prompt.terminal);
      setText("mapping-prompt-route", prompt.route);
      byId("mapping-skip").hidden = !prompt.canSkip;
      byId("mapping-stop").hidden = byId("mapping-continue").hidden =
        byId("mapping-instructions").hidden = !!prompt.terminal;
      byId("mapping-dismiss").hidden = !prompt.terminal;
      mappingSound(true);
    }
    for (const button of ["mapping-continue", "mapping-skip", "mapping-stop"]) {
      byId(button).disabled = sendingMappingResponse || !token || pollUnavailable;
    }
    if (!dialog.open) {
      if (errorDialog.open) errorDialog.close();
      dialog.showModal();
    }
  }

  async function respondToMapping(decision) {
    if (!mappingPrompt || mappingPrompt.terminal || sendingMappingResponse) return;
    const promptId = mappingPrompt.id;
    sendingMappingResponse = true;
    renderMappingPrompt(mappingPrompt);
    const error = byId("mapping-prompt-error");
    error.hidden = true;
    try {
      await request("/api/mapping-input", { promptId, decision });
      handledPromptId = promptId;
      if (mappingPrompt?.id === promptId) renderMappingPrompt(null);
    } catch (failure) {
      if (mappingPrompt?.id !== promptId) return;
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
      if (pollUnavailable) {
        pollUnavailable = false;
        byId("mapping-prompt-error").hidden = true;
        showError();
      }
      const stopped = job?.mappingError && job.id !== lastFailedJob && {
        id: job.id, terminal: true, message: job.mappingError,
        route: mapping ? "Review the saved draft below. Resolve the issue before starting another map." :
          "Check the activity log before starting another map."
      };
      renderMappingPrompt(job?.mappingInput || stopped);
      let showResult = false;
      if (job) {
        const wasRunning = running;
        running = job.status === "RUNNING";
        activityPhase = job.phase;
        const badge = byId("activity-status");
        badge.dataset.status = job.status;
        badge.textContent = { AWAITING_REVIEW: "Ready for review", RUNNING: "Running", READY: "Setup ready",
          CANCELLED: "Stopped", BLOCKED: "Setup blocked", ERROR: "Error" }[job.status] || job.status;
        if (job.mappingInput) badge.textContent = "Waiting for device input";
        if (job.mappingError) badge.textContent = "Mapping stopped";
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
      if (job && !job.mappingError && ["ERROR", "BLOCKED"].includes(job.status) && lastFailedJob !== job.id) {
        rememberFailure(job.id);
        const blocked = (job.checks || []).filter(check => check.status === "BLOCKED");
        showError(blocked.length ? blocked.map(check => check.message).join(" ") :
          "The " + (job.phase === "readiness" ? "setup check" : "run") +
          " stopped. Open the activity log to see what failed.");
      }
      updateButtons();
    } catch (error) {
      showError("The local dashboard service is unavailable. " + error.message, { popup: !pollUnavailable });
      pollUnavailable = true;
      if (mappingPrompt && !mappingPrompt.terminal) {
        renderMappingPrompt(mappingPrompt);
        setText("mapping-prompt-error", "Connection lost. Waiting for the local dashboard to reconnect.");
        byId("mapping-prompt-error").hidden = false;
      }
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
    const labels = { manual: "Manual navigation", tap: "Tap", radio: "Radio button", scroll_down: "Scroll", swipe_left: "Swipe", swipe_right: "Swipe",
      surface: "Surface", input: "Input" };
    for (const control of screen.controls) {
      const row = list.insertRow();
      const label = row.insertCell();
      label.textContent = control.label;
      const detail = document.createElement("small");
      detail.textContent = labels[control.kind] || "Control";
      if (control.locators?.length) detail.textContent += " · " + control.locators[0].value;
      label.append(detail);
      row.insertCell().textContent = control.assisted && control.destination ? "Opened manually" : statuses[control.status] || control.status;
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
    const history = byId("map-transitions");
    history.replaceChildren();
    byId("map-journey").hidden = !map.transitions?.length;
    for (const transition of map.transitions || []) {
      const entry = document.createElement("li");
      const link = document.createElement("button");
      link.type = "button";
      link.className = "map-destination";
      const target = map.screens.find(screen => screen.id === transition.to);
      link.textContent = transition.from + " → " + transition.label + " → " + transition.to +
        (target ? " · " + target.title : "");
      link.addEventListener("click", () => {
        byId("map-screen-select").value = transition.to;
        renderMapScreen(transition.to);
      });
      entry.append(link);
      history.append(entry);
    }
    const controls = map.screens.flatMap(screen => screen.controls);
    const counts = { mapped: 0, unchanged: 0, blocked: 0, failed: 0, unexplored: 0 };
    for (const control of controls) counts[control.status] += 1;
    panel.hidden = false;
    byId("map-draft").href = root + "/scenario.json";
    byId("map-summary").textContent = [map.appId, map.screens.length + " screen states", controls.length + " controls",
      map.assistedScreens ? map.assistedScreens + " manually observed" : "",
      counts.mapped + " reached another state", counts.unchanged + " no change", counts.blocked + " blocked",
      counts.failed + " failed", counts.unexplored + " unexplored", "Partial coverage", map.stopReason].filter(Boolean).join(" · ");
    byId("map-details").hidden = map.screens.length === 0;
    showMapError(map.error || "");
    if (map.screens.length) {
      const picker = byId("map-screen-select");
      options(picker, map.screens.map(screen => [screen.id, screen.title + " · " + screen.id + (screen.assisted ? " · Manual" : "") + " · " + screen.controls.length + " controls"]),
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
    const targetProblem = targetIssue(mappingOnly || approveOnly, readinessOnly);
    const inputProblem = !mappingOnly && !readinessOnly ? scenarioIssue() : null;
    if (targetProblem) return showValidation(targetProblem, 2);
    if (inputProblem) return showValidation(inputProblem, 3);
    if (running || submitting || !token) return;
    submitting = true;
    updateButtons();
    const spec = { ...formValues(), mode: mode(), platform: platformField.value,
      attachOriginalInputs: byId("attach-original-inputs").checked,
      scenarios: selectedProcedures() };
    if (mode() === "compare-design") Object.assign(spec, designSelection());
    if (mappingOnly && inventory?.keepOpenMapping && mode() !== "run") {
      spec.keepOpen = byId("keep-app-open").checked;
      spec.assistMapping = spec.keepOpen && byId("assist-mapping").checked;
    }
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
      activityPhase = mappingOnly ? "mapping" : ["current", "manual"].includes(spec.designNavigation) ? "comparison" : "readiness";
      renderChecks([]);
      const badge = byId("activity-status");
      badge.textContent = "Running";
      badge.dataset.status = "RUNNING";
      const message = mappingOnly ? "Mapping screens on the baseline" :
        spec.designNavigation === "manual" ? "Comparing saved screens" : activityPhase === "comparison" ? "Checking the open app" : "Checking readiness";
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
    const problem = targetIssue(!duplicatePhone());
    if (problem) showValidation(problem, 2);
    else {
      setStage(3);
      if (mode() === "compare-design" && byId("design-navigation").value === "screen") loadDesignScreens();
    }
  });
  byId("review-run").addEventListener("click", () => {
    const problem = scenarioIssue();
    if (problem) showValidation(problem, 3);
    else setStage(4);
  });
  byId("check-setup").addEventListener("click", () => {
    if (!targetIssue(false, true)) setStage(4);
    launch("/api/readiness");
  });
  start.addEventListener("click", () => launch(scenarioSource() === "map" ? "/api/approve-map" : "/api/start"));
  readinessButton.addEventListener("click", () => launch("/api/readiness"));
  mapButton.addEventListener("click", () => {
    mappingSound(false);
    launch("/api/map-screens");
  });
  byId("assist-mapping").addEventListener("change", updateButtons);
  byId("keep-app-open").addEventListener("change", updateButtons);
  byId("mapping-prompt").addEventListener("cancel", event => event.preventDefault());
  byId("mapping-continue").addEventListener("click", () => respondToMapping("continue"));
  byId("mapping-skip").addEventListener("click", () => respondToMapping("skip"));
  byId("mapping-stop").addEventListener("click", () => respondToMapping("stop"));
  byId("mapping-dismiss").addEventListener("click", () => {
    rememberFailure(mappingPrompt.id);
    handledPromptId = mappingPrompt.id;
    renderMappingPrompt(null);
  });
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
    message.classList.remove("error-text");
    showError();
    try {
      const id = storeIdentity();
      const url = platformField.value === "android" ?
        "https://play.google.com/store/apps/details?id=" + encodeURIComponent(id) :
        "https://apps.apple.com/app/id" + id;
      window.open(url, "_blank", "noopener,noreferrer");
      message.textContent = platformField.value === "android" ?
        "Complete installation in Google Play." : "Open the listing on the target iPhone to complete installation.";
    } catch (error) {
      message.classList.add("error-text");
      message.textContent = error.message;
      showError(error.message, { field: "store-id" });
    }
  });

  byId("open-on-device").addEventListener("click", async () => {
    const message = byId("store-message");
    message.classList.remove("error-text");
    showError();
    try {
      const device = byId("store-device").value;
      if (!device) {
        message.classList.add("error-text");
        message.textContent = "Choose an Android device.";
        showError(message.textContent, { field: "store-device" });
        return;
      }
      await request("/api/store", { device, appId: storeIdentity() });
      message.textContent = "Google Play opened on the selected device. Complete installation there.";
    } catch (error) {
      message.classList.add("error-text");
      message.textContent = error.message;
      showError(error.message, { field: "store-id" });
    }
  });

  for (const selector of [workflow, platformField]) {
    selector.addEventListener("change", () => {
      attemptedTarget = attemptedInputs = false;
      showError();
      render();
    });
  }
  fields.addEventListener("input", () => { showError(); updateButtons(); });
  fields.addEventListener("change", event => {
    if (["baselineDevice", "candidateDevice"].includes(event.target.name) && duplicatePhone()) {
      showValidation(targetIssue(false), 2);
    } else {
      updateButtons();
    }
  });
  byId("scenario-source").addEventListener("change", () => { showError(); updateButtons(); });
  byId("scenarios").addEventListener("input", renderFiles);
  byId("browse-folder").onclick = event => chooseInput(event.currentTarget, "scenario-folder");
  byId("recheck").onclick = () => { previewKey = ""; updateButtons(); };
  byId("remove-all").addEventListener("click", () => selectFiles([]));
  byId("file-search").addEventListener("input", renderLibrary);
  byId("browse-scenarios").addEventListener("click", event => chooseInput(event.currentTarget, "scenarios"));
  byId("manual-capture").addEventListener("click", () => captureManual());
  byId("manual-name").addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) captureManual();
  });
  addBrowseButton(byId("manual-folder"), "folder");
  const single = document.createElement("button");
  single.type = "button";
  single.className = "secondary";
  caption(single, "design", "Browse PNG…");
  single.onclick = () => chooseInput(single, "png", byId("manual-folder"));
  byId("manual-folder").parentElement.append(single);
  addBrowseButton(byId("design-folder"), "folder");
  addBrowseButton(byId("design-png"), "png");
  addBrowseButton(byId("design-manifest"), "manifest");
  let areaId = 0;
  byId("design-add-area").addEventListener("click", () => {
    const container = byId("design-areas");
    if (container.children.length >= 20) return;
    const row = document.createElement("div");
    row.className = "fields";
    const prefix = "ignored-" + (++areaId) + "-";
    for (const [index, name] of ["PNG filename", "X", "Y", "Width", "Height"].entries()) {
      const label = document.createElement("label");
      label.className = index ? "field" : "field wide";
      label.textContent = name;
      const input = document.createElement("input");
      input.id = prefix + index;
      input.type = index ? "number" : "text";
      if (!index) input.placeholder = "Leave blank for all selected screens";
      else {
        input.min = index < 3 ? "0" : "1";
        input.step = "1";
        if (index < 3) input.value = "0";
      }
      label.append(input);
      row.append(label);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "secondary";
    remove.textContent = "Remove area";
    remove.addEventListener("click", () => {
      row.remove();
      byId("design-add-area").hidden = false;
      showError();
      updateButtons();
    });
    row.append(remove);
    container.append(row);
    byId("design-add-area").hidden = container.children.length >= 20;
    row.querySelector("input").focus();
    updateButtons();
  });
  byId("design-field").addEventListener("input", () => { showError(); updateButtons(); });
  byId("design-navigation").addEventListener("change", () => {
    if (prepared) restoreDevice().catch(e => showError(e.message));
    showError();
    updateButtons();
    if (byId("design-navigation").value === "screen") loadDesignScreens();
  });
  byId("load-design-screens").addEventListener("click", loadDesignScreens);
  byId("refresh").addEventListener("click", refreshDevices);
  byId("run-select").addEventListener("change", event => selectRun(event.target.value));
  refreshDevices();
  refreshHistory().catch(error => showError(error.message));
  poll();
}
