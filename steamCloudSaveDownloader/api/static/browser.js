import { setupLogViewer } from "./logs.js";
import { setupSettings } from "./settings.js?v=2";

const api = new URL("./api/v1/apps", location.href).href;
const gamesTable = document.querySelector("#games");
const gameEntry = document.querySelector("#game-entry");
const folderEntry = document.querySelector("#folder-entry");
const fileEntry = document.querySelector("#file-entry");
const versionList = document.querySelector("#version-list");
const status = document.querySelector("#games-status");
const dateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

function setupSidebar() {
  const sidebar = document.querySelector("#sidebar");
  const toggle = document.querySelector("#sidebar-toggle");
  const tabs = Array.from(sidebar.querySelectorAll('[role="tab"]'));
  const panels = tabs.map((tab) => document.getElementById(tab.getAttribute("aria-controls")));
  const tabHashes = tabs.map((tab) => `#${tab.id.replace(/-tab$/, "")}`);
  const watchStatus = setupStatusUpdates();
  const watchLogs = setupLogViewer(new URL("./logs", api), getJson);
  const showSettings = setupSettings(new URL("./settings", api));

  function setExpanded(expanded) {
    if (!expanded && sidebar.contains(document.activeElement)) toggle.focus();
    sidebar.hidden = !expanded;
    toggle.setAttribute("aria-expanded", String(expanded));
    const label = expanded ? "Collapse sidebar" : "Expand sidebar";
    toggle.setAttribute("aria-label", label);
    toggle.title = label;
  }

  function selectTab(index) {
    tabs.forEach((tab, tabIndex) => {
      const selected = index === tabIndex;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panels[tabIndex].hidden = !selected;
    });
    watchStatus(tabs[index].id === "status-tab");
    watchLogs(tabs[index].id === "logs-tab");
    if (tabs[index].id === "settings-tab") showSettings();
  }

  function selectTabFromHash() {
    const index = tabHashes.indexOf(location.hash);
    selectTab(index === -1 ? 0 : index);
  }

  toggle.addEventListener("click", () => setExpanded(sidebar.hidden));
  tabs.forEach((tab, index) => tab.addEventListener("click", () => {
    location.hash = tabHashes[index];
  }));
  sidebar.addEventListener("keydown", (event) => {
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

function setupStatusUpdates() {
  const output = document.querySelector("#downloader-status");
  const outputText = output.querySelector("#downloader-status-text");
  const nextRun = document.querySelector("#next-run");
  const nextRunTime = document.querySelector("#next-run-time");
  const runProgress = document.querySelector("#run-progress");
  const progressBar = document.querySelector("#overall-progress");
  const progressCount = document.querySelector("#progress-count");
  const activity = document.querySelector("#run-activity");
  const game = document.querySelector("#current-game");
  const file = document.querySelector("#current-file");
  const fileActivity = document.querySelector("#file-activity");
  const url = new URL("./status", api);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  let active = false;
  let socket;
  let retry;

  function updateText(element, text) {
    if (element.textContent !== text) element.textContent = text;
  }

  function showStatus(state, text) {
    if (output.dataset.state !== state) output.dataset.state = state;
    updateText(outputText, text);
  }

  function showProgress(progress) {
    runProgress.hidden = !progress;
    if (!progress) {
      activity.hidden = true;
      return;
    }

    const { completed_games, total_games, current_game, current_file } = progress;
    const maximum = total_games || 1;
    const value = total_games ? completed_games : 1;
    if (progressBar.max !== maximum) progressBar.max = maximum;
    if (progressBar.value !== value) progressBar.value = value;
    updateText(progressCount, total_games ? `${completed_games} of ${total_games} games processed` : "No games to process.");

    // Keep the current game visible during the gap between progress reports for two games.
    if (current_game) {
      updateText(game, current_game);
      activity.hidden = false;
    } else if (completed_games >= total_games) {
      activity.hidden = true;
    }

    fileActivity.hidden = !current_file;
    updateText(file, current_file ?? "");
  }

  function connect() {
    const connection = new WebSocket(url);
    socket = connection;
    connection.addEventListener("message", (event) => {
      if (socket !== connection) return;
      const { running, pid, progress, next_run_at } = JSON.parse(event.data);
      const processLabel = pid == null ? "scsd" : `scsd (PID ${pid})`;
      showStatus(running ? "running" : "idle", running ? `${processLabel} is running.` : "scsd is not running.");
      nextRun.hidden = running || !next_run_at;
      if (!nextRun.hidden) {
        nextRunTime.dateTime = next_run_at;
        nextRunTime.textContent = dateFormat.format(new Date(next_run_at));
      }
      showProgress(running ? progress : null);
    });
    connection.addEventListener("close", () => {
      if (socket !== connection) return;
      socket = null;
      showStatus("disconnected", "Status connection lost. Reconnecting…");
      nextRun.hidden = true;
      showProgress(null);
      retry = setTimeout(connect, 2000);
    });
  }

  return (visible) => {
    if (active === visible) return;
    active = visible;
    if (active) {
      showStatus("checking", "Checking scsd status…");
      nextRun.hidden = true;
      showProgress(null);
      connect();
    } else {
      clearTimeout(retry);
      const connection = socket;
      socket = null;
      connection?.close();
    }
  };
}

async function getJson(url, signal) {
  const response = await fetch(url, { signal, cache: "no-store" });
  if (!response.ok) {
    throw new Error(`Request failed (${response.status})`);
  }
  return response.json();
}

function message(text) {
  const element = document.createElement("p");
  element.className = "message";
  element.setAttribute("role", "status");
  element.textContent = text;
  return element;
}

function loadPanel(panel, content, label) {
  let request;
  return async (open) => {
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
        panel.replaceChildren(message(`Could not load ${label}. ${error.message}`));
      }
    }
  };
}

function renderVersions(file, fileUrl) {
  if (!file.versions.length) return message("No backup versions for this file.");

  const table = versionList.content.firstElementChild.cloneNode(true);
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

function renderFile(save, filesUrl) {
  const item = fileEntry.content.firstElementChild.cloneNode(true);
  const details = item.firstElementChild;
  details.querySelector(".save-name").textContent = save.filename;

  const fileUrl = `${filesUrl}/${save.file_id}`;
  const loadVersions = loadPanel(details.querySelector(".file-versions"), async (signal) => {
    const file = await getJson(fileUrl, signal);
    return renderVersions(file, fileUrl);
  }, "backup versions");
  details.addEventListener("toggle", () => loadVersions(details.open));
  return item;
}

function renderFolder(folder, filesUrl) {
  const list = document.createElement("ul");
  list.className = "save-tree";
  list.setAttribute("role", "list");

  for (const [name, child] of folder.folders) {
    const item = folderEntry.content.firstElementChild.cloneNode(true);
    item.querySelector(".save-name").textContent = name;
    item.firstElementChild.append(renderFolder(child, filesUrl));
    list.append(item);
  }
  for (const save of folder.files) list.append(renderFile(save, filesUrl));
  return list;
}

function renderSaveTree(saves, filesUrl) {
  const rootFolder = { folders: new Map(), files: [] };
  for (const save of saves) {
    let folder = rootFolder;
    for (const name of save.path.split(/[\\/]/)) {
      if (!name || name === ".") continue;
      if (!folder.folders.has(name)) {
        folder.folders.set(name, { folders: new Map(), files: [] });
      }
      folder = folder.folders.get(name);
    }
    folder.files.push(save);
  }
  return renderFolder(rootFolder, filesUrl);
}

function renderGame(game) {
  const entry = gameEntry.content.cloneNode(true);
  const toggle = entry.querySelector(".game-toggle");
  const detailRow = entry.querySelector(".game-details");
  const panel = entry.querySelector(".game-panel");
  toggle.querySelector(".game-name").textContent = game.name;
  entry.querySelector(".app-id").textContent = game.app_id;
  detailRow.id = `game-${game.app_id}-details`;
  toggle.setAttribute("aria-controls", detailRow.id);

  const filesUrl = `${api}/${game.app_id}/files`;
  const loadFiles = loadPanel(panel, async (signal) => {
    const saves = await getJson(filesUrl, signal);
    if (!saves.length) return message("No save files for this game.");

    const content = document.createDocumentFragment();
    const heading = document.createElement("h3");
    heading.textContent = "Save files";
    content.append(heading, renderSaveTree(saves, filesUrl));
    return content;
  }, "save files");

  toggle.addEventListener("click", () => {
    const expanded = detailRow.hidden;
    toggle.setAttribute("aria-expanded", String(expanded));
    detailRow.hidden = !expanded;
    loadFiles(expanded);
  });
  return entry;
}

function setupGameSearch(games, rows) {
  const search = document.querySelector("#game-search");
  const input = document.querySelector("#game-query");
  const clear = document.querySelector("#clear-game-search");
  let fuse;

  function filterGames() {
    const query = input.value.trim().toLowerCase();
    const matches = query && fuse ? new Set(fuse.search(query).map(({ refIndex }) => refIndex)) : null;
    let hasMatches = false;
    rows.forEach((row, index) => {
      const { name, app_id } = games[index];
      const matchesTitle = matches ? matches.has(index) : name.toLowerCase().includes(query);
      const matchesGame = matchesTitle || String(app_id).includes(query);
      row.hidden = !matchesGame;
      hasMatches ||= matchesGame;
    });

    gamesTable.hidden = !hasMatches;
    status.textContent = hasMatches ? "" : "No games match your search.";
    clear.disabled = input.value === "";
  }

  input.addEventListener("input", filterGames);
  clear.addEventListener("click", () => {
    input.value = "";
    input.focus();
    filterGames();
  });
  search.hidden = false;
  filterGames();

  const fuseModule = document.querySelector("#fuse-module");
  import(fuseModule.href).then(({ default: Fuse }) => {
    fuse = new Fuse(games, {
      keys: ["name"],
      threshold: 0.4,
      ignoreLocation: true,
      ignoreDiacritics: true,
      shouldSort: false,
    });
    filterGames();
  }).catch(() => {
    // Keep using substring matching if the CDN is unavailable.
  });
}

async function loadGames() {
  try {
    const games = await getJson(api);
    if (!games.length) {
      status.textContent = "No backups found. Run scsd with this save directory to create backups.";
      return;
    }

    const rows = games.map((game) => {
      const entry = renderGame(game);
      const row = entry.querySelector(".game-row");
      gamesTable.tBodies[0].append(entry);
      return row;
    });
    setupGameSearch(games, rows);
  } catch (error) {
    status.textContent = `Could not load games. ${error.message}`;
  }
}

setupSidebar();
loadGames();
