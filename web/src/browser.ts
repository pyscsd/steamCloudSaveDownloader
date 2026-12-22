import { setupLogViewer } from "./logs.js";
import { requestSettings, setupSettings } from "./settings.js";
import type { SettingsSaved, SettingsSnapshot } from "./settings.js";
import { apiFetch, errorMessage, getJson } from "./api.js";
import type { DownloaderStatus, DownloadProgress, SaveFile, SaveFileInfo, Settings, SteamApp, SteamSessionStatus } from "./api.js";
import { element } from "./dom.js";

interface SaveFolder {
  folders: Map<string, SaveFolder>;
  files: SaveFile[];
}

interface GameSearchIndex {
  search(query: string): { item: SteamApp }[];
}

type GameEntry = ReturnType<typeof renderGame>;

const api = new URL("./api/v1/apps", location.href).href;
const settingsUrl = new URL("./settings", api);
const gamesTable = element<HTMLTableElement>("#games");
const gameEntry = element<HTMLTemplateElement>("#game-entry");
const folderEntry = element<HTMLTemplateElement>("#folder-entry");
const fileEntry = element<HTMLTemplateElement>("#file-entry");
const versionList = element<HTMLTemplateElement>("#version-list");
const status = element("#games-status");
const dateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

async function loadAbout() {
  const versions = element("#about-versions");
  const status = element("#about-status");
  versions.hidden = true;
  status.textContent = "Loading versions…";
  try {
    const info = await getJson<{ core_version: string; web_version: string; docker_image_tag: string | null }>(
      new URL("./about", api),
    );
    element("#about-core-version", versions).textContent = info.core_version;
    element("#about-web-version", versions).textContent = info.web_version;
    element("#about-image-tag", versions).textContent = info.docker_image_tag ?? "Unavailable";
    versions.hidden = false;
    status.textContent = "";
  } catch (error) {
    status.textContent = `Could not load version information. ${errorMessage(error)}`;
  }
}

function setupSidebar() {
  const sidebar = element("#sidebar");
  const toggle = element<HTMLButtonElement>("#sidebar-toggle");
  const tabs = Array.from(sidebar.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
  const panels = tabs.map((tab) => element(`#${tab.getAttribute("aria-controls")}`));
  const tabHashes = tabs.map((tab) => `#${tab.id.replace(/-tab$/, "")}`);
  const watchLogs = setupLogViewer(new URL("./logs", api));
  const showSettings = setupSettings(settingsUrl);

  function setExpanded(expanded: boolean) {
    if (!expanded && sidebar.contains(document.activeElement)) toggle.focus();
    sidebar.hidden = !expanded;
    toggle.setAttribute("aria-expanded", String(expanded));
    const label = expanded ? "Collapse sidebar" : "Expand sidebar";
    toggle.setAttribute("aria-label", label);
    toggle.title = label;
  }

  function selectTab(index: number) {
    tabs.forEach((tab, tabIndex) => {
      const selected = index === tabIndex;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panels[tabIndex].hidden = !selected;
    });
    watchLogs(tabs[index].id === "logs-tab");
    if (tabs[index].id === "settings-tab") showSettings();
    if (tabs[index].id === "about-tab") void loadAbout();
  }

  function selectTabFromHash() {
    const index = tabHashes.indexOf(location.hash);
    selectTab(index === -1 ? 0 : index);
  }

  toggle.addEventListener("click", () => setExpanded(Boolean(sidebar.hidden)));
  tabs.forEach((tab, index) => tab.addEventListener("click", () => {
    location.hash = tabHashes[index];
  }));
  sidebar.addEventListener("keydown", (event) => {
    if (!(event.target instanceof HTMLButtonElement)) return;
    const index = tabs.indexOf(event.target);
    if (index === -1) return;

    let next;
    switch (event.key) {
      case "ArrowUp": next = (index + tabs.length - 1) % tabs.length; break;
      case "ArrowDown": next = (index + 1) % tabs.length; break;
      case "Home": next = 0; break;
      case "End": next = tabs.length - 1; break;
      default: return;
    }
    event.preventDefault();
    location.hash = tabHashes[next];
    tabs[next].focus();
  });

  toggle.hidden = false;
  setExpanded(!matchMedia("(max-width: 38rem)").matches);
  window.addEventListener("hashchange", selectTabFromHash);
  selectTabFromHash();
}

function setupStatusUpdates(onRunFinished: () => void) {
  const output = element("#downloader-status");
  const outputText = element("#downloader-status-text", output);
  const enabledToggle = element<HTMLButtonElement>("#downloader-toggle");
  const toggleError = element("#downloader-toggle-error");
  const nextRun = element("#next-run");
  const nextRunTime = element<HTMLTimeElement>("#next-run-time");
  const lastErrorAlert = element("#last-error");
  const lastErrorMessage = element("#last-error-message");
  const lastErrorTime = element<HTMLTimeElement>("#last-error-time");
  const runProgress = element("#run-progress");
  const progressBar = element<HTMLProgressElement>("#overall-progress");
  const progressCount = element("#progress-count");
  const game = element("#current-game").appendChild(document.createTextNode(""));
  const file = element("#current-file").appendChild(document.createTextNode(""));
  const url = new URL("./status", api);
  const enabledUrl = new URL("./status/enabled", api);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  let socket: WebSocket | null = null;
  let wasRunning = false;
  let enabled: boolean | undefined;
  let changingEnabled = false;

  function updateText(node: Node, text: string) {
    if (node.textContent !== text) node.textContent = text;
  }

  function showStatus(state: "running" | "idle" | "checking" | "disconnected", text: string) {
    if (output.dataset.state !== state) output.dataset.state = state;
    updateText(outputText, text);
  }

  function updateEnabledToggle(value: boolean) {
    enabled = value;
    updateText(enabledToggle, value ? "Disable" : "Enable");
    enabledToggle.disabled = changingEnabled || socket?.readyState !== WebSocket.OPEN;
  }

  enabledToggle.addEventListener("click", async () => {
    if (enabled === undefined || enabledToggle.disabled) return;
    changingEnabled = enabledToggle.disabled = true;
    updateText(toggleError, "");
    try {
      const response = await apiFetch(enabledUrl, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !enabled }),
        cache: "no-store",
      });
      if (!response.ok) throw new Error();
    } catch {
      updateText(toggleError, "Could not update whether scsd is enabled. Try again.");
    } finally {
      changingEnabled = false;
      enabledToggle.disabled = enabled === undefined || socket?.readyState !== WebSocket.OPEN;
    }
  });

  function showProgress(progress?: DownloadProgress) {
    runProgress.hidden = !progress;
    if (!progress) {
      updateText(game, "");
      updateText(file, "");
      return;
    }

    const { completed_games, total_games, current_game, current_file } = progress;
    const maximum = total_games || 1;
    const value = total_games ? completed_games : 1;
    if (progressBar.max !== maximum) progressBar.max = maximum;
    if (progressBar.value !== value) progressBar.value = value;
    updateText(progressCount, total_games ? `${completed_games} of ${total_games} games processed` : "No games to process.");

    // Keep the current game visible during the gap between progress reports for two games.
    if (current_game || completed_games >= total_games) {
      updateText(game, current_game ?? "");
    }

    if (current_file) updateText(file, current_file);
  }

  function connect() {
    const connection = new WebSocket(url);
    socket = connection;
    connection.addEventListener("message", (event) => {
      if (socket !== connection) return;
      const update: DownloaderStatus = JSON.parse(event.data);
      const runFinished = wasRunning && !update.running;
      wasRunning = update.running;
      if (runFinished) onRunFinished();
      updateEnabledToggle(!update.disabled);
      const enabledLabel = update.disabled ? "scsd is disabled" : "scsd is enabled";

      const lastError = update.running ? undefined : update.last_error;
      if (lastError) {
        updateText(lastErrorMessage, lastError.message);
        if (lastErrorTime.dateTime !== lastError.occurred_at) {
          lastErrorTime.dateTime = lastError.occurred_at;
          updateText(lastErrorTime, `(${dateFormat.format(new Date(lastError.occurred_at))})`);
        }
      }
      lastErrorAlert.hidden = !lastError;

      if (update.running) {
        const pidLabel = update.pid == null ? "" : ` (PID ${update.pid})`;
        showStatus("running", `${enabledLabel} and is running${pidLabel}.`);
        nextRun.hidden = true;
        showProgress(update.progress);
      } else {
        showStatus("idle", `${enabledLabel} and is not running.`);
        nextRun.hidden = Boolean(update.disabled) || !update.next_run_at;
        if (update.next_run_at) {
          nextRunTime.dateTime = update.next_run_at;
          nextRunTime.textContent = dateFormat.format(new Date(update.next_run_at));
        }
        showProgress();
      }
    });
    connection.addEventListener("close", (event) => {
      if (socket !== connection) return;
      socket = null;
      if (event.reason === "Web login required.") {
        location.replace(`./login${location.hash}`);
        return;
      }
      showStatus("disconnected", "Status connection lost. Reconnecting…");
      enabled = undefined;
      enabledToggle.disabled = true;
      nextRun.hidden = true;
      showProgress();
      setTimeout(connect, 2000);
    });
  }

  showStatus("checking", "Checking scsd status…");
  nextRun.hidden = true;
  showProgress();
  connect();
}

function setupSteamRelogin() {
  const button = element<HTMLButtonElement>("#steam-relogin");
  const warning = element<HTMLDialogElement>("#relogin-dialog");
  const dialog = element<HTMLDialogElement>("#steam-login-dialog");
  const form = element<HTMLFormElement>("form", dialog);
  const fields = element<HTMLFieldSetElement>("fieldset", form);
  const username = element<HTMLInputElement>("#steam-login-username", form);
  const password = element<HTMLInputElement>("#steam-login-password", form);
  const code = element<HTMLInputElement>("#steam-login-code", form);
  const submit = element<HTMLButtonElement>("#steam-login-submit", form);
  const cancel = element<HTMLButtonElement>("#steam-login-cancel", form);
  const feedback = element("#steam-login-status", form);
  const initialStatus = checkSteamSession();
  let allowInsecure = false;

  button.addEventListener("click", () => {
    if (location.protocol === "https:") {
      dialog.showModal();
    } else {
      warning.returnValue = "";
      warning.showModal();
    }
  });
  warning.addEventListener("close", () => {
    if (warning.returnValue === "proceed") {
      allowInsecure = true;
      dialog.showModal();
    }
  });

  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => {
    if (submit.disabled) event.preventDefault();
  });
  dialog.addEventListener("close", () => {
    allowInsecure = false;
    form.reset();
    feedback.textContent = "";
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;

    fields.disabled = submit.disabled = cancel.disabled = true;
    feedback.textContent = "Signing in to Steam…";
    try {
      const payload = {
        username: username.value,
        password: password.value,
        code: code.value,
        allow_insecure: allowInsecure,
      };
      password.value = "";
      code.value = "";
      await initialStatus;
      const response = await apiFetch(new URL("./steam-login", api), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        cache: "no-store",
      });
      const result: Partial<SteamSessionStatus> & { detail?: string } = await response.json();
      if (!response.ok || result.status !== "signed_in") {
        feedback.textContent = result.detail || "Unable to sign in to Steam.";
        return;
      }

      showSteamSessionStatus(result.status);
      dialog.close();
    } catch {
      feedback.textContent = "Unable to sign in to Steam.";
    } finally {
      fields.disabled = submit.disabled = cancel.disabled = false;
      if (dialog.open) password.focus();
    }
  });
}

const steamSessionMessages: Record<SteamSessionStatus["status"], string> = {
  not_logged_in: "Not logged in to Steam.",
  expired: "Steam session expired.",
  refreshed: "Steam session refreshed successfully.",
  signed_in: "Signed in to Steam.",
  unavailable: "Unable to check the Steam session.",
  skipped: "Steam session check skipped while scsd is running.",
};

function showSteamSessionStatus(state: SteamSessionStatus["status"]) {
  const indicator = element("#steam-session-status");
  const indicatorText = element("#steam-session-status-text", indicator);
  indicator.dataset.state = state;
  indicatorText.textContent = steamSessionMessages[state];
}

async function checkSteamSession() {
  let state: SteamSessionStatus["status"] = "unavailable";
  try {
    const response = await apiFetch(new URL("./session-status", api), { method: "POST" });
    if (response.ok) {
      const result: SteamSessionStatus = await response.json();
      if (Object.hasOwn(steamSessionMessages, result.status)) state = result.status;
    }
  } catch {
    // Keep the unavailable state if the web server could not be reached.
  }

  showSteamSessionStatus(state);
}

function message(text: string) {
  const element = document.createElement("p");
  element.className = "message";
  element.setAttribute("role", "status");
  element.textContent = text;
  return element;
}

function loadPanel(panel: HTMLElement, content: (signal: AbortSignal) => Promise<Node>, label: string) {
  let request: AbortController | undefined;
  return async (open: boolean) => {
    request?.abort();
    if (!open) return;

    request = new AbortController();
    const { signal } = request;
    panel.replaceChildren(message(`Loading ${label}…`));
    try {
      const result = await content(signal);
      if (!signal.aborted) panel.replaceChildren(result);
    } catch (error) {
      if (!signal.aborted) {
        panel.replaceChildren(message(`Could not load ${label}. ${errorMessage(error)}`));
      }
    }
  };
}

function renderVersions(file: SaveFileInfo, fileUrl: string) {
  if (!file.versions.length) return message("No backup versions for this file.");

  const table = element<HTMLTableElement>("table", versionList.content).cloneNode(true) as HTMLTableElement;
  table.setAttribute("aria-label", `Backup versions for ${file.filename}`);
  for (const version of file.versions) {
    const name = version.version_num === 0 ? "Latest" : `Version ${version.version_num}`;
    const row = table.tBodies[0].insertRow();
    row.insertCell().textContent = name;

    const date = document.createElement("time");
    date.dateTime = version.saved_at;
    date.textContent = dateFormat.format(new Date(version.saved_at));
    row.insertCell().append(date);

    const download = document.createElement("a");
    download.href = `${fileUrl}/download?version=${version.version_num}`;
    download.textContent = "Download";
    download.setAttribute("aria-label", `Download ${name.toLowerCase()} backup of ${file.filename}`);
    row.insertCell().append(download);
  }
  return table;
}

function renderFile(save: SaveFile, filesUrl: string) {
  const item = element<HTMLLIElement>("li", fileEntry.content).cloneNode(true) as HTMLLIElement;
  const details = element<HTMLDetailsElement>("details", item);
  element(".save-name", details).textContent = save.filename;

  const fileUrl = `${filesUrl}/${save.file_id}`;
  const loadVersions = loadPanel(element(".file-versions", details), async (signal) => {
    const file = await getJson<SaveFileInfo>(fileUrl, signal);
    return renderVersions(file, fileUrl);
  }, "backup versions");
  details.addEventListener("toggle", () => loadVersions(details.open));
  return item;
}

function renderFolder(folder: SaveFolder, filesUrl: string) {
  const list = document.createElement("ul");
  list.className = "save-tree";
  list.setAttribute("role", "list");

  for (const [name, child] of folder.folders) {
    const item = element<HTMLLIElement>("li", folderEntry.content).cloneNode(true) as HTMLLIElement;
    element(".save-name", item).textContent = name;
    element("details", item).append(renderFolder(child, filesUrl));
    list.append(item);
  }
  for (const save of folder.files) list.append(renderFile(save, filesUrl));
  return list;
}

function renderSaveTree(saves: SaveFile[], filesUrl: string) {
  const rootFolder: SaveFolder = { folders: new Map(), files: [] };
  for (const save of saves) {
    let folder = rootFolder;
    for (const name of save.path.split(/[\\/]/)) {
      if (!name || name === ".") continue;
      let child = folder.folders.get(name);
      if (!child) {
        child = { folders: new Map(), files: [] };
        folder.folders.set(name, child);
      }
      folder = child;
    }
    folder.files.push(save);
  }
  return renderFolder(rootFolder, filesUrl);
}

function renderGame(game: SteamApp) {
  const entry = gameEntry.content.cloneNode(true) as DocumentFragment;
  const row = element<HTMLTableRowElement>(".game-row", entry);
  const toggle = element<HTMLButtonElement>(".game-toggle", entry);
  const detailRow = element<HTMLTableRowElement>(".game-details", entry);
  const panel = element(".game-panel", entry);
  row.querySelectorAll(".game-name, .game-choice-name").forEach((name) => { name.textContent = game.name; });
  element<HTMLInputElement>(".game-select", row).value = String(game.app_id);
  element(".app-id", entry).textContent = String(game.app_id);
  detailRow.id = `game-${game.app_id}-details`;
  toggle.setAttribute("aria-controls", detailRow.id);

  const filesUrl = `${api}/${game.app_id}/files`;
  const loadFiles = loadPanel(panel, async (signal) => {
    const saves = await getJson<SaveFile[]>(filesUrl, signal);
    if (!saves.length) return message("No save files for this game.");

    const content = document.createDocumentFragment();
    const heading = document.createElement("h3");
    heading.textContent = "Save files";
    content.append(heading, renderSaveTree(saves, filesUrl));
    return content;
  }, "save files");

  toggle.addEventListener("click", () => {
    const expanded = Boolean(detailRow.hidden);
    toggle.setAttribute("aria-expanded", String(expanded));
    detailRow.hidden = !expanded;
    loadFiles(expanded);
  });
  return { game, row, detailRow, loadFiles };
}

function setupGameTargetHighlights(entries: ReadonlyMap<number, GameEntry>) {
  let pending: AbortController | undefined;

  async function refresh() {
    pending?.abort();
    if (location.hash !== "#files" || !entries.size) return;

    const request = new AbortController();
    pending = request;
    const target = await getJson<Pick<Settings, "mode" | "app_ids">>(settingsUrl, request.signal).catch(() => null);
    if (request.signal.aborted) return;

    const mode = target?.mode ?? "";
    const listed = new Set(target?.app_ids);
    const hasUnlistedGames = Array.from(entries.keys()).some((appId) => !listed.has(appId));
    const description = mode === "include" ? "Included in downloads" : "Excluded from downloads";
    for (const [appId, { row }] of entries) {
      const targetMode = listed.has(appId) ? mode : "";
      row.dataset.targetMode = hasUnlistedGames ? targetMode : "";
      row.title = targetMode ? description : "";
      for (const control of row.querySelectorAll(".game-toggle, .game-select")) {
        if (targetMode) control.setAttribute("aria-description", description);
        else control.removeAttribute("aria-description");
      }
    }
  }

  window.addEventListener("hashchange", refresh);
  element("#settings-form").addEventListener("settings-saved", refresh);
  return refresh;
}

function setupGameSearch(entries: ReadonlyMap<number, GameEntry>) {
  const search = element("#game-search");
  const input = element<HTMLInputElement>("#game-query");
  const clear = element<HTMLButtonElement>("#clear-game-search");
  const options = {
    keys: ["name"],
    threshold: 0.4,
    ignoreLocation: true,
    ignoreDiacritics: true,
    shouldSort: false,
  };
  type SearchIndex = new (games: SteamApp[], config: typeof options) => GameSearchIndex;
  let Fuse: SearchIndex | undefined;
  let fuse: GameSearchIndex | undefined;

  function filterGames() {
    const query = input.value.trim().toLowerCase();
    const matches = query && fuse ? new Set(fuse.search(query).map(({ item }) => item.app_id)) : null;
    let hasMatches = false;
    for (const { game: { name, app_id }, row } of entries.values()) {
      const matchesTitle = matches ? matches.has(app_id) : name.toLowerCase().includes(query);
      const matchesGame = matchesTitle || String(app_id).includes(query);
      row.hidden = !matchesGame;
      hasMatches ||= matchesGame;
    }

    gamesTable.hidden = !hasMatches;
    if (!entries.size) {
      status.textContent = "No backups found. Run scsd with this save directory to create backups.";
    } else {
      status.textContent = hasMatches ? "" : "No games match your search.";
    }
    clear.disabled = input.value === "";
  }

  function updateSearch() {
    fuse = Fuse && new Fuse(Array.from(entries.values(), ({ game }) => game), options);
    search.hidden = !entries.size;
    filterGames();
  }

  input.addEventListener("input", filterGames);
  clear.addEventListener("click", () => {
    input.value = "";
    input.focus();
    filterGames();
  });
  const fuseModule = element<HTMLLinkElement>("#fuse-module");
  const library: Promise<{ default: SearchIndex }> = import(fuseModule.href);
  library.then(({ default: FuseSearch }) => {
    Fuse = FuseSearch;
    if (entries.size) updateSearch();
  }).catch(() => {
    // Keep using substring matching if the CDN is unavailable.
  });
  return updateSearch;
}

function setupGameSelection(entries: ReadonlyMap<number, GameEntry>) {
  const toggle = element<HTMLButtonElement>("#game-selection-toggle");
  const include = element<HTMLButtonElement>("#game-include");
  const exclude = element<HTMLButtonElement>("#game-exclude");
  const compact = element<HTMLButtonElement>("#game-compact");
  const autoExclude = element("#game-auto-exclude");
  const downloaderStatus = element("#downloader-status");
  const count = element("#game-selection-count");
  const feedback = element("#game-selection-status");
  const dialog = element<HTMLDialogElement>("#game-target-confirm");
  const title = element("#game-target-title", dialog);
  const message = element("#game-target-message", dialog);
  const compactDialog = element<HTMLDialogElement>("#game-compact-confirm");
  const compactTitle = element("#game-compact-title", compactDialog);
  const compactSummary = element("#game-compact-summary", compactDialog);
  const preview = element("#game-compact-preview", compactDialog);
  const compactCancel = element("#game-compact-cancel", compactDialog);
  const compactApply = element<HTMLButtonElement>("#game-compact-apply", compactDialog);
  let busy = false;
  let pending: SettingsSnapshot | undefined;
  let confirmedPlan: { appIds: number[] | null; revision: string } | undefined;

  function updateSelection() {
    const selecting = gamesTable.hasAttribute("data-selecting");
    const selected = gamesTable.querySelectorAll(".game-select:checked").length;
    toggle.disabled = busy || (!selecting && !entries.size);
    include.disabled = exclude.disabled = busy || !selecting || !selected;
    const idle = downloaderStatus.dataset.state === "idle";
    compact.title = idle ? "" : "Compaction is available only while scsd is idle.";
    compact.disabled = !idle || busy || (selecting ? !selected : !entries.size);
    compactApply.disabled = !idle;
    if (selecting) count.textContent = `${selected} selected`;
  }

  function setSelecting(selecting: boolean) {
    gamesTable.toggleAttribute("data-selecting", selecting);
    toggle.textContent = selecting ? "Cancel" : "Select";
    compact.textContent = selecting ? "Compact selected" : "Compact all games";
    count.hidden = include.hidden = exclude.hidden = !selecting;
    autoExclude.hidden = selecting;
    if (!selecting) {
      for (const checkbox of gamesTable.querySelectorAll<HTMLInputElement>(".game-select:checked")) {
        checkbox.checked = false;
      }
    }
    updateSelection();
  }

  function selectedAppIds() {
    return Array.from(gamesTable.querySelectorAll<HTMLInputElement>(".game-select:checked"),
      (checkbox) => Number(checkbox.value));
  }

  async function prepare(action: "include" | "exclude") {
    const selected = selectedAppIds();
    if (busy || !selected.length) return;
    busy = true;
    updateSelection();
    feedback.textContent = "Loading download settings…";
    try {
      const { values, revision } = await requestSettings(settingsUrl);
      const mode = values.mode || action;
      const appIds = new Set(values.mode ? values.app_ids : []);
      const previousSize = appIds.size;
      for (const id of selected) {
        if (mode === action) appIds.add(id);
        else appIds.delete(id);
      }

      const verb = action === "include" ? "Include" : "Exclude";
      if (mode === values.mode && previousSize === appIds.size) {
        feedback.textContent = `The selected games are already ${action}d in the download settings.`;
        return;
      }

      pending = { values: { ...values, mode, app_ids: [...appIds] }, revision };
      const games = selected.length === 1 ? "1 selected game" : `${selected.length} selected games`;
      title.textContent = `${verb} ${games}?`;
      if (values.mode) {
        const list = mode === "include" ? "Include" : "Exclude";
        message.textContent = mode === action
          ? `The selected games will be added to the ${list} list.`
          : `The selected games will be removed from the ${list} list.`;
      } else {
        message.textContent = action === "include"
          ? "Download targets will be limited to the selected games."
          : "The selected games will be skipped during downloads.";
      }
      dialog.returnValue = "";
      feedback.textContent = "";
      dialog.showModal();
    } catch (error) {
      feedback.textContent = errorMessage(error);
    } finally {
      busy = false;
      updateSelection();
    }
  }

  toggle.addEventListener("click", () => {
    feedback.textContent = "";
    setSelecting(!gamesTable.hasAttribute("data-selecting"));
  });
  include.addEventListener("click", () => { void prepare("include"); });
  exclude.addEventListener("click", () => { void prepare("exclude"); });
  dialog.addEventListener("close", async () => {
    const update = pending;
    pending = undefined;
    if (dialog.returnValue !== "save" || !update) return;

    busy = true;
    updateSelection();
    feedback.textContent = "Saving download settings…";
    try {
      const snapshot = await requestSettings(settingsUrl, update);
      element("#settings-form").dispatchEvent(new CustomEvent<SettingsSaved>("settings-saved", {
        detail: { previousRevision: update.revision, snapshot },
      }));
      setSelecting(false);
      feedback.textContent = "Download settings saved. Changes will apply on the next downloader run.";
    } catch (error) {
      feedback.textContent = errorMessage(error);
    } finally {
      busy = false;
      updateSelection();
    }
  });

  async function requestCompaction<T>(appIds: number[] | null, revision?: string) {
    const headers = new Headers({ "Content-Type": "application/json" });
    if (revision) headers.set("If-Match", revision);
    const response = await apiFetch(`${api}/compact`, {
      method: "POST", headers, body: JSON.stringify({ app_ids: appIds }), cache: "no-store",
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(typeof data.detail === "string" ? data.detail : "Compaction request failed.");
    }
    return { data: data as T, revision: response.headers.get("ETag") };
  }

  compact.addEventListener("click", async () => {
    if (compact.disabled) return;
    const appIds = gamesTable.hasAttribute("data-selecting") ? selectedAppIds() : null;
    busy = true;
    updateSelection();
    feedback.textContent = "Preparing compaction preview…";
    try {
      const { data, revision } = await requestCompaction<{ text: string; count: number }>(appIds);
      if (!revision) throw new Error("Could not read the compaction preview revision.");
      confirmedPlan = data.count ? { appIds, revision } : undefined;
      compactTitle.textContent = appIds ? "Compact selected games?" : "Compact all games?";
      compactSummary.textContent = data.count
        ? `Remove ${data.count} older save version${data.count === 1 ? "" : "s"}.` : "";
      preview.textContent = data.text;
      compactApply.hidden = !data.count;
      compactCancel.textContent = data.count ? "Cancel" : "Close";
      compactDialog.returnValue = "";
      feedback.textContent = "";
      compactDialog.showModal();
      preview.scrollTop = 0;
    } catch (error) {
      feedback.textContent = errorMessage(error);
    } finally {
      busy = false;
      updateSelection();
    }
  });

  compactDialog.addEventListener("close", async () => {
    const plan = confirmedPlan;
    confirmedPlan = undefined;
    if (compactDialog.returnValue !== "compact" || !plan) return;

    busy = true;
    updateSelection();
    feedback.textContent = "Compacting backups…";
    try {
      const { data } = await requestCompaction<{ removed: number }>(plan.appIds, plan.revision);
      setSelecting(false);
      feedback.textContent = `Removed ${data.removed} older save version${data.removed === 1 ? "" : "s"}.`;
    } catch (error) {
      feedback.textContent = errorMessage(error);
    } finally {
      const affected = plan.appIds && new Set(plan.appIds);
      for (const [appId, { detailRow, loadFiles }] of entries) {
        if (!detailRow.hidden && (!affected || affected.has(appId))) void loadFiles(true);
      }
      busy = false;
      updateSelection();
    }
  });
  gamesTable.addEventListener("change", updateSelection);
  new MutationObserver(updateSelection).observe(downloaderStatus, { attributeFilter: ["data-state"] });
  return updateSelection;
}

function setupAutoExclude() {
  const button = element<HTMLButtonElement>("#game-auto-exclude");
  const dialog = element<HTMLDialogElement>("#game-auto-exclude-dialog");
  const form = element<HTMLFormElement>("form", dialog);
  const input = element<HTMLInputElement>("#game-inactivity-period", dialog);
  const status = element("#game-auto-exclude-status", dialog);
  const preview = element("#game-auto-exclude-preview", dialog);
  const cancel = element<HTMLButtonElement>("#game-auto-exclude-cancel", dialog);
  const review = element<HTMLButtonElement>("#game-auto-exclude-review", dialog);
  const apply = element<HTMLButtonElement>("#game-auto-exclude-apply", dialog);
  const feedback = element("#game-selection-status");
  let revision: string | null = null;
  let busy = false;

  function resetPreview() {
    revision = null;
    status.textContent = "";
    preview.hidden = apply.hidden = true;
  }

  async function submit(confirm: boolean) {
    if (busy || (confirm && !revision)) return;
    busy = input.readOnly = cancel.disabled = review.disabled = apply.disabled = true;
    status.textContent = confirm ? "Saving exclusions…" : "Finding inactive games…";
    try {
      const headers = new Headers({ "Content-Type": "application/json" });
      if (confirm && revision) headers.set("If-Match", revision);
      const response = await apiFetch(`${api}/auto-exclude`, {
        method: "POST", headers, body: JSON.stringify({ period: input.value }), cache: "no-store",
      });
      const data = await response.json();
      if (!response.ok) {
        throw new Error(typeof data.detail === "string" ? data.detail : "Auto-exclude request failed.");
      }
      const etag = response.headers.get("ETag");
      if (!etag) throw new Error("Could not read the settings revision.");

      if (confirm) {
        const saved: { count: number; previousRevision: string; values: Settings } = data;
        element("#settings-form").dispatchEvent(new CustomEvent<SettingsSaved>("settings-saved", {
          detail: { previousRevision: saved.previousRevision, snapshot: { revision: etag, values: saved.values } },
        }));
        dialog.close();
        feedback.textContent = `Excluded ${saved.count} game${saved.count === 1 ? "" : "s"}. Changes apply on the next downloader run.`;
      } else {
        const result: { games: (SteamApp & { last_save: string })[]; cutoff: string } = data;
        revision = etag;
        preview.hidden = apply.hidden = !result.games.length;
        status.textContent = result.games.length
          ? `Exclude ${result.games.length} game${result.games.length === 1 ? "" : "s"} with saves older than ${dateFormat.format(new Date(result.cutoff))}?`
          : "No inactive games to exclude.";
        preview.textContent = result.games.map((game) =>
          `${game.name} (${game.app_id}) · last save ${game.last_save} Pacific time`).join("\n");
        preview.scrollTop = 0;
      }
    } catch (error) {
      resetPreview();
      status.textContent = errorMessage(error);
    } finally {
      busy = input.readOnly = cancel.disabled = review.disabled = apply.disabled = false;
    }
  }

  button.addEventListener("click", () => {
    resetPreview();
    feedback.textContent = "";
    dialog.showModal();
  });
  input.addEventListener("input", resetPreview);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void submit(false);
  });
  apply.addEventListener("click", () => { void submit(true); });
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => {
    if (busy) event.preventDefault();
  });
}

function setupGames() {
  new ResizeObserver(([{ borderBoxSize }]) => {
    gamesTable.style.setProperty("--files-toolbar-height", `${borderBoxSize[0].blockSize}px`);
  }).observe(element(".files-toolbar"), { box: "border-box" });

  const entries = new Map<number, GameEntry>();
  const body = gamesTable.tBodies[0];
  const updateSearch = setupGameSearch(entries);
  const updateHighlights = setupGameTargetHighlights(entries);
  const updateSelection = setupGameSelection(entries);
  let pending: AbortController | undefined;

  return async () => {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    try {
      const games = await getJson<SteamApp[]>(api, request.signal);
      if (request.signal.aborted) return;

      const appIds = new Set(games.map(({ app_id }) => app_id));
      for (const [appId, { row, detailRow }] of entries) {
        if (!appIds.has(appId)) {
          row.remove();
          detailRow.remove();
          entries.delete(appId);
        }
      }

      let next = body.firstElementChild;
      for (const game of games) {
        let entry = entries.get(game.app_id);
        if (!entry) {
          entry = renderGame(game);
          entries.set(game.app_id, entry);
        } else if (entry.game.name !== game.name) {
          entry.row.querySelectorAll(".game-name, .game-choice-name").forEach((name) => { name.textContent = game.name; });
          entry.game = game;
        }
        const { row, detailRow } = entry;
        if (row !== next) {
          body.insertBefore(row, next);
          body.insertBefore(detailRow, next);
        }
        next = detailRow.nextElementSibling;
      }

      updateSearch();
      updateSelection();
      void updateHighlights();
    } catch (error) {
      if (!request.signal.aborted) status.textContent = `Could not load games. ${errorMessage(error)}`;
    }
  };
}

const loadGames = setupGames();
setupAutoExclude();
setupSidebar();
setupStatusUpdates(loadGames);
setupSteamRelogin();
void loadGames();
