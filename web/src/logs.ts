import { errorMessage, getJson } from "./api.js";
import type { LogChunk } from "./api.js";
import { element } from "./dom.js";

export function setupLogViewer(logsUrl: URL) {
  const selector = element<HTMLSelectElement>("#log-file");
  const autoRefresh = element<HTMLInputElement>("#log-auto-refresh");
  const status = element("#logs-status");
  const contents = element("#log-contents");
  let active = false;
  let request: AbortController | null = null;
  let timer: number | undefined;
  let loadedFile = "";
  let cursor: { id: string; offset: number } | null = null;

  function cancelRefresh() {
    clearTimeout(timer);
    request?.abort();
    request = null;
  }

  function showFiles(files: string[]) {
    const existing = Array.from(selector.options, (option) => option.value);
    if (files.length !== existing.length || files.some((name, index) => name !== existing[index])) {
      const selected = selector.value;
      selector.replaceChildren(...files.map((name) => new Option(name, name)));
      selector.value = files.includes(selected) ? selected : (files[0] ?? "");
    }
    selector.disabled = files.length === 0;
  }

  function selectFile(name: string) {
    if (name === loadedFile) return;
    loadedFile = name;
    cursor = null;
    contents.replaceChildren();
    contents.hidden = true;
    status.textContent = name ? "Loading log…" : "No log files found.";
  }

  async function refresh(following = false) {
    cancelRefresh();
    request = new AbortController();
    const { signal } = request;
    const paused = () => signal.aborted || (following && !autoRefresh.checked);
    try {
      const files = await getJson<string[]>(logsUrl, signal);
      if (paused()) return;
      showFiles(files);
      selectFile(selector.value);
      if (!loadedFile) {
        status.textContent = "No log files found.";
        return;
      }

      const url = new URL(`./logs/${encodeURIComponent(loadedFile)}`, logsUrl);
      let chunk: LogChunk;
      do {
        if (cursor) {
          url.searchParams.set("file_id", cursor.id);
          url.searchParams.set("offset", String(cursor.offset));
        }
        chunk = await getJson<LogChunk>(url, signal);
        if (paused()) return;

        const atEnd = contents.scrollHeight - contents.scrollTop - contents.clientHeight < 16;
        if (chunk.reset) contents.replaceChildren();
        if (chunk.text) contents.append(chunk.text);
        contents.hidden = !contents.hasChildNodes();
        if (chunk.reset || atEnd) contents.scrollTop = contents.scrollHeight;
        cursor = { id: chunk.file_id, offset: chunk.offset };
      } while (chunk.more);

      status.textContent = contents.hidden ? "This log is empty." : "";
    } catch (error) {
      if (!paused()) status.textContent = `Could not load logs. ${errorMessage(error)}`;
    } finally {
      if (!signal.aborted) {
        request = null;
        if (autoRefresh.checked) timer = setTimeout(() => refresh(true), 1000);
      }
    }
  }

  selector.addEventListener("change", () => {
    selectFile(selector.value);
    if (active) refresh();
  });
  autoRefresh.addEventListener("change", () => {
    clearTimeout(timer);
    if (active && autoRefresh.checked) {
      contents.scrollTop = contents.scrollHeight;
      if (!request) refresh(true);
    }
  });

  return (visible: boolean) => {
    if (active === visible) return;
    active = visible;
    if (active) refresh();
    else cancelRefresh();
  };
}
