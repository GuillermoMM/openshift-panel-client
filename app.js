"use strict";

function showStatus(element, type, message) {
  element.className = type;
  element.textContent = message;
}

async function request(url, options) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Request failed (${response.status}).`);
  return result;
}

async function createResource(url, values, button, status) {
  button.disabled = true;
  showStatus(status, "pending", "Creating resource…");
  try {
    const result = await request(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(values),
    });
    showStatus(status, "success", result.message);
  } catch (error) {
    showStatus(status, "error", `Unable to create: ${error.message}`);
  } finally {
    button.disabled = false;
  }
}

function renderAttachmentOptions(select, references) {
  select.replaceChildren();
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = references.length ? "Select an attachment to add" : "No suggestions available";
  select.append(placeholder);
  for (const reference of references) {
    const option = document.createElement("option");
    option.value = reference;
    option.textContent = reference;
    select.append(option);
  }
  select.disabled = references.length === 0;
}

function setupAttachmentPicker(select, textarea, separator, namespaceInput, allowUnqualified) {
  select.addEventListener("change", () => {
    if (!select.value) return;
    const existing = textarea.value.split(separator).map((value) => value.trim());
    const namespace = namespaceInput.value.trim();
    const unqualified = select.value.startsWith(`${namespace}/`) ? select.value.slice(namespace.length + 1) : "";
    if (!existing.includes(select.value) && !(allowUnqualified && existing.includes(unqualified))) {
      const current = textarea.value.trimEnd();
      textarea.value = `${current ? `${current}\n` : ""}${select.value}`;
    }
    select.value = "";
  });
}

function setupAttachmentDiscovery(namespaceInput, status, refreshButton, render) {
  let generation = 0;
  let controller;
  let timer;

  function clear() {
    clearTimeout(timer);
    if (controller) controller.abort();
    generation += 1;
    render([]);
  }

  async function discover() {
    clear();
    const namespace = namespaceInput.value.trim();
    if (!namespace) {
      showStatus(status, "error", "Enter a namespace to discover attachments.");
      return;
    }
    const requestGeneration = generation;
    controller = new AbortController();
    showStatus(status, "pending", `Discovering attachments in "${namespace}"…`);
    try {
      const result = await request(
        `/api/network-attachment-definitions?namespace=${encodeURIComponent(namespace)}`,
        { signal: controller.signal },
      );
      if (requestGeneration !== generation) return;
      const references = result.items.map((name) => `${namespace}/${name}`);
      render(references);
      const message = references.length
        ? `Found ${references.length} attachment(s) in "${namespace}". Select a suggestion or enter references manually.`
        : `No attachments found in "${namespace}". You can enter references manually.`;
      showStatus(status, "success", message);
    } catch (error) {
      if (requestGeneration !== generation || error.name === "AbortError") return;
      showStatus(status, "error", `Unable to discover attachments: ${error.message}. You can enter references manually.`);
    }
  }

  namespaceInput.addEventListener("input", () => {
    clear();
    showStatus(status, "pending", "Waiting to discover attachments…");
    timer = setTimeout(discover, 400);
  });
  refreshButton.addEventListener("click", discover);
  return discover;
}

const nadForm = document.getElementById("nad-form");
if (nadForm) {
  nadForm.addEventListener("submit", (event) => {
    event.preventDefault();
    createResource(
      "/api/network-attachment-definitions",
      Object.fromEntries(new FormData(nadForm)),
      document.getElementById("create-button"),
      document.getElementById("status"),
    );
  });
}

const deploymentDialog = document.getElementById("deployment-dialog");
if (deploymentDialog) {
  const deploymentForm = document.getElementById("deployment-form");
  const deploymentStatus = document.getElementById("deployment-create-status");
  const suggestions = document.getElementById("deployment-attachment-suggestions");
  const namespaceInput = deploymentForm.elements.namespace;
  setupAttachmentPicker(suggestions, deploymentForm.elements.networks, /[,\r\n]+/, namespaceInput, true);
  const discover = setupAttachmentDiscovery(
    namespaceInput,
    document.getElementById("deployment-suggestion-status"),
    document.getElementById("deployment-refresh-suggestions"),
    (references) => renderAttachmentOptions(suggestions, references),
  );
  document.getElementById("open-deployment").addEventListener("click", () => {
    deploymentDialog.showModal();
    discover();
  });
  document.getElementById("cancel-deployment").addEventListener("click", () => deploymentDialog.close());
  deploymentForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(deploymentForm));
    try {
      values.command = JSON.parse(values.command);
      values.args = JSON.parse(values.args);
    } catch (error) {
      showStatus(deploymentStatus, "error", `Command and arguments must be JSON arrays: ${error.message}`);
      return;
    }
    values.replicas = Number(values.replicas);
    values.containerPort = values.containerPort === "" ? null : Number(values.containerPort);
    values.networks = values.networks.split(/[,\r\n]+/).map((value) => value.trim()).filter(Boolean);
    createResource(
      "/api/deployments", values, document.getElementById("deployment-create-button"), deploymentStatus,
    );
  });
}

const subnetContainer = document.getElementById("cnd-subnets");
const subnetTemplate = document.getElementById("subnet-template");
const cndForm = document.getElementById("cnd-form");
if (cndForm) {
  const suggestionStatus = document.getElementById("suggestion-status");
  let discoveredAttachments = [];

  function renderSuggestions() {
    for (const select of subnetContainer.querySelectorAll(".attachment-suggestions")) {
      renderAttachmentOptions(select, discoveredAttachments);
    }
  }

  function addSubnet(initial = false) {
    const subnet = subnetTemplate.content.firstElementChild.cloneNode(true);
    if (initial) {
      subnet.querySelector('[name="subnet-name"]').value = "subnet1-macvlan";
      subnet.querySelector('[name="linked-bridge-domain"]').value = "bd1-oc";
    }
    const suggestions = subnet.querySelector(".attachment-suggestions");
    setupAttachmentPicker(
      suggestions, subnet.querySelector('[name="network-attachments"]'),
      /\r?\n/, cndForm.elements.namespace, false,
    );
    subnet.querySelector(".remove-subnet").addEventListener("click", () => {
      subnet.remove();
      updateRemoveButtons();
    });
    subnetContainer.append(subnet);
    updateRemoveButtons();
    renderSuggestions();
  }

  function updateRemoveButtons() {
    const buttons = subnetContainer.querySelectorAll(".remove-subnet");
    for (const button of buttons) button.disabled = buttons.length === 1;
  }

  addSubnet(true);
  document.getElementById("add-subnet").addEventListener("click", () => addSubnet());
  const discoverAttachments = setupAttachmentDiscovery(
    cndForm.elements.namespace, suggestionStatus, document.getElementById("refresh-suggestions"),
    (references) => {
      discoveredAttachments = references;
      renderSuggestions();
    },
  );
  discoverAttachments();
  cndForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const subnets = Array.from(subnetContainer.querySelectorAll(".subnet"), (subnet) => ({
      name: subnet.querySelector('[name="subnet-name"]').value,
      linkedBridgeDomain: subnet.querySelector('[name="linked-bridge-domain"]').value,
      networkAttachmentDefinitions: subnet.querySelector('[name="network-attachments"]').value
        .split(/\r?\n/).map((value) => value.trim()).filter(Boolean),
    }));
    createResource(
      "/api/connect-network-definitions",
      { namespace: cndForm.elements.namespace.value, name: cndForm.elements.name.value, subnets },
      document.getElementById("cnd-create-button"),
      document.getElementById("cnd-create-status"),
    );
  });
}

const dialog = document.getElementById("delete-dialog");
let confirmDeletion;
if (dialog) {
  document.getElementById("cancel-delete").addEventListener("click", () => dialog.close());
  document.getElementById("confirm-delete").addEventListener("click", () => {
    dialog.close();
    confirmDeletion();
  });
}

function setupManager({ url, kind, namespaceId, refreshId, deleteId, listId, statusId }) {
  const namespaceInput = document.getElementById(namespaceId);
  const refreshButton = document.getElementById(refreshId);
  const deleteButton = document.getElementById(deleteId);
  const list = document.getElementById(listId);
  const status = document.getElementById(statusId);

  function setBusy(busy) {
    namespaceInput.disabled = busy;
    refreshButton.disabled = busy;
    list.disabled = busy;
    deleteButton.disabled = busy || list.selectedIndex < 0;
  }

  async function refresh(successMessage = "") {
    if (!namespaceInput.reportValidity()) return;
    const namespace = namespaceInput.value.trim();
    if (!namespace) {
      showStatus(status, "error", "Enter a namespace to refresh.");
      return;
    }
    setBusy(true);
    list.replaceChildren();
    showStatus(status, "pending", `Loading ${kind} resources…`);
    try {
      const result = await request(`${url}?namespace=${encodeURIComponent(namespace)}`);
      for (const name of result.items) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        list.append(option);
      }
      list.selectedIndex = -1;
      const summary = result.items.length
        ? `Loaded ${result.items.length} ${kind} resource(s) in "${namespace}".`
        : `No ${kind} resources found in "${namespace}".`;
      showStatus(status, "success", successMessage ? `${successMessage} ${summary}` : summary);
    } catch (error) {
      const message = `Unable to refresh: ${error.message}`;
      showStatus(status, "error", successMessage ? `${successMessage} ${message}` : message);
    } finally {
      setBusy(false);
    }
  }

  namespaceInput.addEventListener("input", () => {
    list.replaceChildren();
    deleteButton.disabled = true;
    showStatus(status, "", "Refresh to load resources.");
  });
  refreshButton.addEventListener("click", () => refresh());
  list.addEventListener("change", () => {
    deleteButton.disabled = list.selectedIndex < 0;
  });
  deleteButton.addEventListener("click", () => {
    if (list.selectedIndex < 0) return;
    const target = { namespace: namespaceInput.value.trim(), name: list.value };
    document.getElementById("delete-target").textContent =
      `Delete ${kind} "${target.name}" from namespace "${target.namespace}"?`;
    confirmDeletion = async () => {
      setBusy(true);
      showStatus(status, "pending", "Deleting resource…");
      try {
        const result = await request(url, {
          method: "DELETE",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(target),
        });
        await refresh(result.message);
      } catch (error) {
        showStatus(status, "error", `Unable to delete: ${error.message}`);
      } finally {
        setBusy(false);
      }
    };
    dialog.showModal();
  });
}

if (nadForm) {
  setupManager({
    url: "/api/network-attachment-definitions", kind: "NetworkAttachmentDefinition",
    namespaceId: "list-namespace", refreshId: "refresh-button", deleteId: "delete-button",
    listId: "attachment-list", statusId: "list-status",
  });
}
if (cndForm) {
  setupManager({
    url: "/api/connect-network-definitions", kind: "ConnectNetworkDefinition",
    namespaceId: "cnd-list-namespace", refreshId: "cnd-refresh-button", deleteId: "cnd-delete-button",
    listId: "cnd-attachment-list", statusId: "cnd-list-status",
  });
}
if (deploymentDialog) {
  setupManager({
    url: "/api/deployments", kind: "Deployment",
    namespaceId: "deployment-list-namespace", refreshId: "deployment-refresh-button",
    deleteId: "deployment-delete-button", listId: "deployment-list", statusId: "deployment-list-status",
  });
}

const trafficForm = document.getElementById("traffic-form");
if (trafficForm) {
  const namespace = trafficForm.elements.namespace;
  const deployments = document.getElementById("traffic-deployments");
  const refresh = document.getElementById("traffic-refresh");
  const start = document.getElementById("traffic-start");
  const stop = document.getElementById("traffic-stop");
  const status = document.getElementById("traffic-status");
  let generation = 0;
  let controller;
  let timer;
  let busy = false;

  function updateButtons() {
    deployments.disabled = busy || deployments.options.length <= 1;
    refresh.disabled = busy;
    namespace.disabled = busy;
    start.disabled = busy || !deployments.value;
    stop.disabled = busy || !(trafficForm.elements.stopName.value.trim() || deployments.value);
  }

  function clearDeployments() {
    clearTimeout(timer);
    if (controller) controller.abort();
    generation += 1;
    deployments.replaceChildren();
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "Select a Deployment";
    deployments.append(option);
    updateButtons();
  }

  async function discover() {
    const previous = deployments.value;
    clearDeployments();
    if (!namespace.reportValidity()) return;
    const selectedNamespace = namespace.value.trim();
    if (!selectedNamespace) {
      showStatus(status, "error", "Enter a namespace to discover Deployments.");
      return;
    }
    const requestGeneration = generation;
    controller = new AbortController();
    showStatus(status, "pending", `Discovering Deployments in "${selectedNamespace}"…`);
    try {
      const result = await request(`/api/deployments?namespace=${encodeURIComponent(selectedNamespace)}`, {
        signal: controller.signal,
      });
      if (requestGeneration !== generation) return;
      for (const name of result.items) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        deployments.append(option);
      }
      if (result.items.includes(previous)) deployments.value = previous;
      updateButtons();
      showStatus(status, "success", `Found ${result.items.length} Deployment(s) in "${selectedNamespace}".`);
    } catch (error) {
      if (requestGeneration !== generation || error.name === "AbortError") return;
      showStatus(status, "error", `Unable to discover Deployments: ${error.message}`);
    }
  }

  async function manageTraffic(action) {
    if (!namespace.reportValidity()) return;
    const name = action === "stop" ? trafficForm.elements.stopName.value.trim() || deployments.value : deployments.value;
    if (!name) {
      showStatus(status, "error", "Select a Deployment or enter a name to stop.");
      return;
    }
    const values = { namespace: namespace.value.trim(), name };
    if (action === "start") {
      if (!trafficForm.elements.address.reportValidity() || !trafficForm.elements.interval.reportValidity()) return;
      values.address = trafficForm.elements.address.value.trim();
      values.interval = trafficForm.elements.interval.value.trim();
    }
    clearTimeout(timer);
    if (controller) controller.abort();
    generation += 1;
    busy = true;
    updateButtons();
    showStatus(status, "pending", `${action === "start" ? "Starting" : "Stopping"} traffic…`);
    try {
      const result = await request("/api/traffic", {
        method: action === "start" ? "POST" : "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(values),
      });
      showStatus(status, "success", result.message);
    } catch (error) {
      showStatus(status, "error", `Unable to ${action} traffic: ${error.message}`);
    } finally {
      busy = false;
      updateButtons();
    }
  }

  namespace.addEventListener("input", () => {
    clearDeployments();
    showStatus(status, "pending", "Waiting to discover Deployments…");
    timer = setTimeout(discover, 400);
  });
  deployments.addEventListener("change", updateButtons);
  trafficForm.elements.stopName.addEventListener("input", updateButtons);
  refresh.addEventListener("click", discover);
  trafficForm.addEventListener("submit", (event) => {
    event.preventDefault();
    manageTraffic("start");
  });
  stop.addEventListener("click", () => manageTraffic("stop"));
  discover();
}
