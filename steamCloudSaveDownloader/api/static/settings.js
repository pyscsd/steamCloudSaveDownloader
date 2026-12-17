export function setupSettings(url) {
  const form = document.querySelector("#settings-form");
  const status = document.querySelector("#settings-status");
  const dialog = document.querySelector("#settings-confirm");
  const save = document.querySelector("#settings-save");
  const tabs = Array.from(form.querySelectorAll('[role="tab"]'));
  const panels = tabs.map((tab) => document.getElementById(tab.getAttribute("aria-controls")));
  const fields = form.elements;
  let revision;
  let savedAppIds;
  let loading = false;
  let pending;

  function selectTab(index) {
    tabs.forEach((tab, tabIndex) => {
      const selected = index === tabIndex;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panels[tabIndex].hidden = !selected;
    });
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(index));
    tab.addEventListener("keydown", (event) => {
      let next;
      switch (event.key) {
        case "ArrowLeft":
        case "ArrowUp": next = (index + tabs.length - 1) % tabs.length; break;
        case "ArrowRight":
        case "ArrowDown": next = (index + 1) % tabs.length; break;
        case "Home": next = 0; break;
        case "End": next = tabs.length - 1; break;
        default: return;
      }
      event.preventDefault();
      selectTab(next);
      tabs[next].focus();
    });
  });

  function setFieldVisible(field, visible) {
    field.disabled = !visible;
    field.parentElement.hidden = !visible;
  }

  function updateConditionalFields() {
    setFieldVisible(fields.app_ids, fields.mode.value !== "");
    setFieldVisible(fields.webhook, fields.notifier.value === "discord");
    setFieldVisible(fields.path, fields.notifier.value === "script");
    setFieldVisible(fields.level, fields.notifier.value !== "");
  }

  function loadFields(values) {
    if (![0, 1, 2, 3].includes(values.log_level)) {
      fields.log_level.add(new Option(`Debug (${values.log_level})`, values.log_level));
    }
    if (![0, 1, 2, 3].includes(values.level)) {
      fields.level.add(new Option(`Level ${values.level}`, values.level));
    }
    for (const [name, value] of Object.entries(values)) {
      const field = fields.namedItem(name);
      if (field.type === "checkbox") field.checked = value;
      else field.value = Array.isArray(value) ? value.join(", ") : value;
    }
    updateConditionalFields();
  }

  async function request(options = {}) {
    const response = await fetch(url, { ...options, cache: "no-store" });
    const values = await response.json();
    if (!response.ok) {
      let message = values.detail;
      if (Array.isArray(message)) message = message[0]?.msg?.replace(/^Value error, /, "");
      throw new Error(message || `Request failed (${response.status}).`);
    }
    revision = response.headers.get("ETag");
    savedAppIds = values.app_ids;
    return values;
  }

  async function load() {
    if (loading || !form.hidden) return;
    loading = true;
    status.textContent = "Loading settings…";
    try {
      loadFields(await request());
      form.hidden = false;
      status.textContent = "";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      loading = false;
    }
  }

  fields.mode.addEventListener("change", updateConditionalFields);
  fields.notifier.addEventListener("change", updateConditionalFields);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (save.disabled || dialog.open) return;
    const ids = fields.app_ids.value.trim().split(/[\s,]+/).filter(Boolean);
    const invalidIds = ids.some((id) => !/^\d+$/.test(id) || Number(id) < 1 || Number(id) > 4294967295);
    fields.app_ids.setCustomValidity(invalidIds ? "Enter positive Steam AppIDs separated by commas or spaces." : "");
    const invalid = form.querySelector(":is(input, select, textarea):invalid");
    if (invalid) {
      selectTab(panels.indexOf(invalid.closest('[role="tabpanel"]')));
      invalid.reportValidity();
      return;
    }
    pending = {
      save_dir: fields.save_dir.value.trim(),
      rotation: fields.rotation.valueAsNumber,
      log_level: Number(fields.log_level.value),
      mode: fields.mode.value,
      app_ids: fields.app_ids.disabled ? savedAppIds : ids.map(Number),
      notify_if_no_change: fields.notify_if_no_change.checked,
      notifier: fields.notifier.value,
      webhook: fields.webhook.value.trim(),
      path: fields.path.value.trim(),
      level: Number(fields.level.value),
    };
    dialog.returnValue = "";
    dialog.showModal();
  });

  dialog.addEventListener("close", async () => {
    const values = pending;
    pending = null;
    if (dialog.returnValue !== "save") return;
    save.disabled = true;
    status.textContent = "Saving settings…";
    try {
      await request({
        method: "PUT",
        headers: { "Content-Type": "application/json", "If-Match": revision },
        body: JSON.stringify(values),
      });
      status.textContent = "Settings saved. Changes will apply on the next downloader run.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      save.disabled = false;
    }
  });

  return load;
}
