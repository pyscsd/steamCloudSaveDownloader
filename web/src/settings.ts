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
    notify_if_no_change: element<HTMLInputElement>('[name="notify_if_no_change"]', form),
    notifier: element<HTMLSelectElement>("#settings-notifier", form),
    webhook: element<HTMLInputElement>("#settings-webhook", form),
    path: element<HTMLInputElement>("#settings-script-path", form),
    level: element<HTMLSelectElement>("#settings-level", form),
  };
  let saved: SettingsSnapshot | undefined;
  let loading = false;
  let pending: SettingsSnapshot | undefined;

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

  function setFieldVisible(field: HTMLInputElement | HTMLSelectElement, visible: boolean) {
    field.disabled = !visible;
    if (field.parentElement) field.parentElement.hidden = !visible;
  }

  function updateConditionalFields() {
    setFieldVisible(fields.webhook, fields.notifier.value === "discord");
    setFieldVisible(fields.path, fields.notifier.value === "script");
    setFieldVisible(fields.level, fields.notifier.value !== "");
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
    fields.mode.value = values.mode;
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
    if (!saved || saved.revision !== previousRevision || fields.mode.value !== saved.values.mode) return;
    saved = snapshot;
    fields.mode.value = snapshot.values.mode;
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

  fields.notifier.addEventListener("change", updateConditionalFields);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (save.disabled || dialog.open || !saved) return;
    const invalid = form.querySelector<HTMLInputElement | HTMLSelectElement>(":is(input, select):invalid");
    if (invalid) {
      const panel = invalid.closest<HTMLElement>('[role="tabpanel"]');
      if (panel) selectTab(panels.indexOf(panel));
      invalid.reportValidity();
      return;
    }
    pending = {
      revision: saved.revision,
      values: {
        save_dir: fields.save_dir.value.trim(),
        rotation: fields.rotation.valueAsNumber,
        log_level: Number(fields.log_level.value),
        mode: fields.mode.value as Settings["mode"],
        app_ids: saved.values.app_ids,
        notify_if_no_change: fields.notify_if_no_change.checked,
        notifier: fields.notifier.value as Settings["notifier"],
        webhook: fields.webhook.value.trim(),
        path: fields.path.value.trim(),
        level: Number(fields.level.value),
      },
    };
    dialog.returnValue = "";
    dialog.showModal();
  });

  dialog.addEventListener("close", async () => {
    const update = pending;
    pending = undefined;
    if (dialog.returnValue !== "save" || !update) return;
    save.disabled = true;
    status.textContent = "Saving settings…";
    try {
      saved = await requestSettings(url, update);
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
