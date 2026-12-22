import { apiFetch, errorMessage } from "./api.js";
import type { Settings } from "./api.js";
import { element } from "./dom.js";

export interface SettingsSnapshot {
  values: Settings;
  revision: string;
}

export interface SettingsSaved {
  previousRevision: string;
  snapshot: SettingsSnapshot;
}

export async function requestSettings(url: URL, update?: SettingsSnapshot): Promise<SettingsSnapshot> {
  const response = await apiFetch(url, update ? {
    method: "PUT",
    headers: { "Content-Type": "application/json", "If-Match": update.revision },
    body: JSON.stringify(update.values),
    cache: "no-store",
  } : { cache: "no-store" });
  const values: unknown = await response.json();
  if (!response.ok) {
    const { detail } = values as { detail?: string | { msg: string }[] };
    const message = Array.isArray(detail) ? detail[0]?.msg.replace(/^Value error, /, "") : detail;
    throw new Error(message || `Request failed (${response.status}).`);
  }
  const revision = response.headers.get("ETag");
  if (!revision) throw new Error("Could not read the settings revision.");
  return { values: values as Settings, revision };
}

export function setupSettings(url: URL) {
  const form = element<HTMLFormElement>("#settings-form");
  const status = element("#settings-status");
  const dialog = element<HTMLDialogElement>("#settings-confirm");
  const save = element<HTMLButtonElement>("#settings-save");
  const tabs = Array.from(form.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
  const panels = tabs.map((tab) => element(`#${tab.getAttribute("aria-controls")}`, form));
  const fields = {
    save_dir: element<HTMLInputElement>("#settings-save-dir", form),
    rotation: element<HTMLInputElement>("#settings-rotation", form),
    log_level: element<HTMLSelectElement>("#settings-log-level", form),
    mode: element<HTMLSelectElement>("#settings-mode", form),
    app_ids: element<HTMLTextAreaElement>("#settings-app-ids", form),
    notify_if_no_change: element<HTMLInputElement>('[name="notify_if_no_change"]', form),
    notifier: element<HTMLSelectElement>("#settings-notifier", form),
    webhook: element<HTMLInputElement>("#settings-webhook", form),
    path: element<HTMLInputElement>("#settings-script-path", form),
    level: element<HTMLSelectElement>("#settings-level", form),
  };
  let saved: SettingsSnapshot | undefined;
  let loading = false;
  let pending: Settings | null = null;

  function selectTab(index: number) {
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

  function setFieldVisible(field: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement, visible: boolean) {
    field.disabled = !visible;
    if (field.parentElement) field.parentElement.hidden = !visible;
  }

  function updateConditionalFields() {
    setFieldVisible(fields.app_ids, fields.mode.value !== "");
    setFieldVisible(fields.webhook, fields.notifier.value === "discord");
    setFieldVisible(fields.path, fields.notifier.value === "script");
    setFieldVisible(fields.level, fields.notifier.value !== "");
  }

  function loadTargets(values: Settings) {
    fields.mode.value = values.mode;
    fields.app_ids.value = values.app_ids.join(", ");
  }

  function loadFields(values: Settings) {
    if (![0, 1, 2, 3].includes(values.log_level)) {
      fields.log_level.add(new Option(`Debug (${values.log_level})`, String(values.log_level)));
    }
    if (![0, 1, 2, 3].includes(values.level)) {
      fields.level.add(new Option(`Level ${values.level}`, String(values.level)));
    }
    fields.save_dir.value = values.save_dir;
    fields.rotation.value = String(values.rotation);
    fields.log_level.value = String(values.log_level);
    loadTargets(values);
    fields.notify_if_no_change.checked = values.notify_if_no_change;
    fields.notifier.value = values.notifier;
    fields.webhook.value = values.webhook;
    fields.path.value = values.path;
    fields.level.value = String(values.level);
    updateConditionalFields();
  }

  form.addEventListener("settings-saved", (event) => {
    if (!(event instanceof CustomEvent)) return;
    const { previousRevision, snapshot }: SettingsSaved = event.detail;
    if (!saved || saved.revision !== previousRevision ||
        fields.mode.value !== saved.values.mode || fields.app_ids.value !== saved.values.app_ids.join(", ")) return;
    saved = snapshot;
    loadTargets(snapshot.values);
    updateConditionalFields();
  });

  async function load() {
    if (loading || !form.hidden) return;
    loading = true;
    status.textContent = "Loading settings…";
    try {
      saved = await requestSettings(url);
      loadFields(saved.values);
      form.hidden = false;
      status.textContent = "";
    } catch (error) {
      status.textContent = errorMessage(error);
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
    const invalid = form.querySelector<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(":is(input, select, textarea):invalid");
    if (invalid) {
      const panel = invalid.closest<HTMLElement>('[role="tabpanel"]');
      if (panel) selectTab(panels.indexOf(panel));
      invalid.reportValidity();
      return;
    }
    pending = {
      save_dir: fields.save_dir.value.trim(),
      rotation: fields.rotation.valueAsNumber,
      log_level: Number(fields.log_level.value),
      mode: fields.mode.value as Settings["mode"],
      app_ids: fields.app_ids.disabled ? saved?.values.app_ids ?? [] : ids.map(Number),
      notify_if_no_change: fields.notify_if_no_change.checked,
      notifier: fields.notifier.value as Settings["notifier"],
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
    if (dialog.returnValue !== "save" || !values || !saved) return;
    save.disabled = true;
    status.textContent = "Saving settings…";
    try {
      saved = await requestSettings(url, { values, revision: saved.revision });
      status.textContent = "Settings saved. Changes will apply on the next downloader run.";
      form.dispatchEvent(new Event("settings-saved"));
    } catch (error) {
      status.textContent = errorMessage(error);
    } finally {
      save.disabled = false;
    }
  });

  return load;
}
