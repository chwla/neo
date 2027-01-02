export const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "/api";

export function csrfHeaders(method) {
  if (["GET", "HEAD", "OPTIONS"].includes(String(method || "GET").toUpperCase())) return { ...(whose && { "X-Neo-Profile": whose }) };
  if (typeof document === "undefined") return {};
  const entry = document.cookie.split("; ").find((item) => item.startsWith("neo_csrf="));
  const token = entry?.slice("neo_csrf=".length);
  return {
    ...(token && { "X-Neo-Csrf": decodeURIComponent(token) }),
    ...(whose && { "X-Neo-Profile": whose }),
  };
}

// The profile this page shows. All tabs share one session, so after a switch in another tab
// what is read or changed here would be the other profile's: the server refuses it, and the
// page is told (`whenAnotherProfile`).
let whose = "";
export const pageOf = (profile) => { whose = String(profile?.id ?? ""); };
let tellPage = null;
export const whenAnotherProfile = (tell) => { tellPage = tell; };
const checked = (response) => {
  if (response.headers?.get("x-neo-another-profile")) tellPage?.("another");
  // Logged out in another tab, or a session that ended with Neo.
  else if (whose && response.headers?.get("x-neo-signed-out")) tellPage?.("nobody");
  return response;
};

const NOT_RUNNING = "Neo is not running. Start it again, then try once more.";
const OWN_FAULT = "Something went wrong inside Neo. Try again. If it stays like this, quit Neo and start it again.";

// The server names some refusals by a code, which its other clients go by.
const IN_WORDS = {
  authenticated_profile_required: "You are logged out.",
  csrf_required: "This page is out of date. Reload it, then try again.",
  memory_not_found: "That memory is no longer there.",
  candidate_not_found: "That suggestion is no longer there.",
  candidate_revision_conflict: "It was changed in the meantime. Reload the page, then try again.",
};

function errorDetail(value, fallback) {
  if (typeof value === "string" && value.trim()) {
    return IN_WORDS[value] ?? (/^[a-z]+(_[a-z]+)+$/.test(value) ? `Neo could not do that (${value}).` : value);
  }
  if (Array.isArray(value)) {
    const messages = value
      .map((item) => {
        if (typeof item === "string") return item;
        if (!item || typeof item !== "object") return "";
        const location = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
        return `${location ? `${location}: ` : ""}${item.msg || item.message || ""}`.trim();
      })
      .filter(Boolean);
    if (messages.length) return messages.join(" · ");
  }
  if (value && typeof value === "object") {
    return value.message || value.error || JSON.stringify(value);
  }
  return fallback;
}

/** What the server said, out of its JSON if it is that. */
function inWords(text) {
  try {
    return errorDetail(JSON.parse(text).detail, text);
  } catch {
    return text;
  }
}

async function request(path, options = {}) {
  let response;
  try {
    const isForm = options.body instanceof FormData;
    response = checked(await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: {
        ...(isForm ? {} : { "Content-Type": "application/json" }),
        ...(options.headers ?? {}),
        ...csrfHeaders(options.method),
      },
    }));
  } catch (error) {
    // A request its caller cancelled is not an outage: it is passed through as
    // the AbortError it is, so the caller can tell "superseded" from "down".
    if (error?.name === "AbortError") throw error;
    throw new Error(NOT_RUNNING, { cause: error });
  }

  if (response.status === 204) {
    return null;
  }

  const contentType = response.headers.get("content-type") ?? "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const detail = typeof body === "object" && body !== null ? body.detail : body;
    const unexplained = response.status === 500 && (!detail || detail === "Internal Server Error");
    const error = new Error(unexplained ? OWN_FAULT : errorDetail(detail, `Request failed with ${response.status}`));
    // Callers that must tell a conflict from an outage read these; the message
    // above is unchanged for everyone else.
    error.status = response.status;
    error.detail = detail;
    throw error;
  }

  return body;
}

async function streamRequest(path, payload, onEvent, signal) {
  let response;
  try {
    response = checked(await fetch(`${API_BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...csrfHeaders("POST") },
      body: JSON.stringify(payload),
      signal,
    }));
  } catch (error) {
    if (error?.name === "AbortError") return;
    throw new Error(NOT_RUNNING, { cause: error });
  }

  if (!response.ok) {
    const detail = await response.text();
    throw new Error(inWords(detail) || `Request failed with ${response.status}`);
  }
  if (!response.body) {
    throw new Error("Streaming response is not available in this browser.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  while (true) {
    let chunk;
    try {
      chunk = await reader.read();
    } catch (error) {
      if (error?.name === "AbortError") return;
      throw error;
    }
    const { done, value } = chunk;
    buffered += decoder.decode(value ?? new Uint8Array(), { stream: !done });
    const lines = buffered.split("\n");
    buffered = lines.pop() ?? "";
    for (const line of lines) {
      const cleaned = line.trim();
      if (!cleaned) {
        continue;
      }
      const event = JSON.parse(cleaned);
      if (event.type === "error") {
        throw new Error(event.detail || event.message || "Streaming request failed.");
      }
      onEvent(event);
    }
    if (done) {
      break;
    }
  }
}

async function streamGet(path, onEvent, signal) {
  let response;
  try {
    response = checked(await fetch(`${API_BASE}${path}`, { signal, headers: csrfHeaders("GET") }));
  } catch (error) {
    if (error?.name === "AbortError") return;
    throw new Error(NOT_RUNNING, { cause: error });
  }
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(inWords(detail) || `Request failed with ${response.status}`);
  }
  if (!response.body) throw new Error("Streaming response is not available in this browser.");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  while (true) {
    let chunk;
    try {
      chunk = await reader.read();
    } catch (error) {
      if (error?.name === "AbortError") return;
      throw error;
    }
    const { done, value } = chunk;
    buffered += decoder.decode(value ?? new Uint8Array(), { stream: !done });
    const lines = buffered.split("\n");
    buffered = lines.pop() ?? "";
    for (const line of lines) {
      const cleaned = line.trim();
      if (cleaned) onEvent(JSON.parse(cleaned));
    }
    if (done) break;
  }
}


/**
 * The streaming counterpart to `streamRequest` for a body that is raw bytes.
 *
 * Separate rather than a branch inside `streamRequest` so that no existing caller's
 * behaviour changes. Audio travels as `application/octet-stream` because the
 * alternative -- multipart -- spools to a temporary file on the server past about a
 * megabyte, and the user's voice should not touch the disk.
 */
async function streamBinaryRequest(path, body, onEvent, signal) {
  let response;
  try {
    response = checked(await fetch(`${API_BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", ...csrfHeaders("POST") },
      body,
      signal,
    }));
  } catch (error) {
    if (error?.name === "AbortError") return;
    throw new Error(NOT_RUNNING, { cause: error });
  }

  if (!response.ok) {
    const detail = await response.text();
    throw new Error(inWords(detail) || `Request failed with ${response.status}`);
  }
  if (!response.body) {
    throw new Error("Streaming response is not available in this browser.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  while (true) {
    let chunk;
    try {
      chunk = await reader.read();
    } catch (error) {
      if (error?.name === "AbortError") return;
      throw error;
    }
    if (chunk.done) break;
    buffered += decoder.decode(chunk.value, { stream: true });
    const lines = buffered.split("\n");
    buffered = lines.pop() ?? "";
    for (const line of lines) {
      if (line.trim()) onEvent?.(JSON.parse(line));
    }
  }
  if (buffered.trim()) onEvent?.(JSON.parse(buffered));
}

/** `goal=a&goal=b` from one goal or several -- the shape the local-models routes read. */
export function goalQuery(goals) {
  const list = (Array.isArray(goals) ? goals : [goals]).filter(Boolean);
  return (list.length ? list : ["chat"])
    .map((goal) => `goal=${encodeURIComponent(goal)}`)
    .join("&");
}

/** What a message carries, whether it is sent now or written ahead. */
function messageBody(prompt, llmId, clientRequestId, context) {
  return {
    prompt,
    llm_id: llmId,
    client_request_id: clientRequestId,
    timezone: context.timezone || null,
    locale: context.locale || null,
    memory_enabled: context.memoryEnabled ?? true,
    memory_incognito: context.memoryIncognito ?? false,
    mode: context.mode || "chat",
    repo_id: context.repoId ?? null,
    folder_choice: context.folderChoice,
    chat_copy: context.chatCopy,
    agent_mode: context.agentMode ?? null,
    agent_definition_id: context.agentDefinitionId ?? null,
    executor: context.executor ?? null,
    handoff: context.handoff ?? null,
    effort: context.effort ?? null,
    image_ids: context.imageIds ?? [],
    file_ids: context.fileIds ?? [],
  };
}

/** Something began that no chat on the screen reports: the list of what is running looks again. */
export const STARTED = "neo:started";
function begun(answer) {
  globalThis.dispatchEvent?.(new Event(STARTED));
  return answer;
}

function discardQuery(discard) {
  return discard ? `?discard=${encodeURIComponent(discard)}` : "";
}

export const api = {
  running: () => request("/running"),
  accountProfiles: () => request("/account-profiles"),
  currentAccountProfile: () => request("/account-profiles/session/current"),
  createAccountProfile: (payload) => request("/account-profiles", { method: "POST", body: JSON.stringify(payload) }),
  unlockAccountProfile: (id, password) => request(`/account-profiles/${id}/unlock`, { method: "POST", body: JSON.stringify({ password }) }),
  deleteAccountProfile: (id, password, discard) =>
    request(`/account-profiles/${id}`, { method: "DELETE", body: JSON.stringify({ password, discard }) }),
  createGuestProfile: () => request("/account-profiles/guest", { method: "POST" }),
  endAccountProfileSession: () => request("/account-profiles/session/end", { method: "POST" }),
  updateAccountProfile: (payload) =>
    request("/account-profiles/me", { method: "PATCH", body: JSON.stringify(payload) }),
  webSearchPlan: (payload) => request("/web-search/plan", { method: "POST", body: JSON.stringify(payload) }),
  webSearchRun: (payload) => request("/web-search/run", { method: "POST", body: JSON.stringify(payload) }),
  webSearchRuns: () => request("/web-search/runs"),
  webSearchRunDetail: (id) => request(`/web-search/runs/${id}`),
  webSearchCache: () => request("/web-search/cache"),
  memoryItems: () => request("/workspace-memory/items"),
  memoryItem: (id) => request(`/workspace-memory/items/${id}`),
  memoryScope: (scopeType, scopeId) => request(`/workspace-memory/scopes/${encodeURIComponent(scopeType)}/${encodeURIComponent(scopeId)}`),
  indexMemory: (payload = {}) => request("/workspace-memory/index", { method: "POST", body: JSON.stringify(payload) }),
  retrieveMemory: (payload) => request("/workspace-memory/retrieve", { method: "POST", body: JSON.stringify(payload) }),
  memoryRetrievals: () => request("/workspace-memory/retrievals"),
  memoryPrunePreview: (payload = {}) => request("/workspace-memory/prune/preview", { method: "POST", body: JSON.stringify(payload) }),
  commandRuns: (workspaceId = "") => request(`/command-sandbox/runs${workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : ""}`),
  commandRun: (id) => request(`/command-sandbox/runs/${id}`),
  validateCommand: (payload) => request("/command-sandbox/validate", { method: "POST", body: JSON.stringify(payload) }),
  proposeCommand: (payload) => request("/command-sandbox/propose", { method: "POST", body: JSON.stringify(payload) }),
  commandIsolation: () => request("/command-sandbox/isolation"),
  approveCommand: (id, { acknowledgeUnsandboxed = false } = {}) => request(`/command-sandbox/runs/${id}/approve`, {
    method: "POST", body: JSON.stringify({ confirm: true, acknowledge_unsandboxed: acknowledgeUnsandboxed }),
  }),
  executeCommand: (id) => request(`/command-sandbox/runs/${id}/execute`, { method: "POST" }),
  cancelCommand: (id) => request(`/command-sandbox/runs/${id}/cancel`, { method: "POST" }),
  contextSummaries: (params = {}) => {
    const search = new URLSearchParams();
    if (params.scopeType) search.set("scope_type", params.scopeType);
    if (params.scopeId) search.set("scope_id", params.scopeId);
    return request(`/context-memory/summaries?${search.toString()}`);
  },
  contextSummary: (id) => request(`/context-memory/summaries/${id}`),
  contextPreview: (payload) => request("/context-memory/preview", { method: "POST", body: JSON.stringify(payload) }),
  compactContext: (payload) => request("/context-memory/compact", { method: "POST", body: JSON.stringify(payload) }),
  contextEvents: (scopeType, scopeId) => request(`/context-memory/scopes/${scopeType}/${scopeId}/events`),
  createContextEvent: (scopeType, scopeId, payload) => request(`/context-memory/scopes/${scopeType}/${scopeId}/events`, { method: "POST", body: JSON.stringify(payload) }),
  ruleProfiles: () => request("/rules/profiles"),
  externalAgents: (refresh = false) => request(`/external-agents?refresh=${refresh ? "true" : "false"}`),
  // The setup panel's view, which deliberately differs from the one above: it
  // probes even while the feature is off, so Settings can say "installed and
  // signed in, just not switched on" rather than a flat "unavailable".
  externalAgentSetup: (refresh = false) =>
    request(`/external-agents/setup?refresh=${refresh ? "true" : "false"}`),
  // How much of each engine's subscription window is spent. Every row carries an
  // observed_at and a source because none of these figures is live -- they come
  // from what the CLI last wrote down -- and a percentage shown without its "as
  // of" reads as current when it may be days old.
  externalAgentUsage: (refresh = false) =>
    request(`/external-agents/usage?refresh=${refresh ? "true" : "false"}`),
  // What this engine can be asked for. Short by design: neither CLI enumerates
  // an account's models, so this reports only what the machine actually said.
  externalAgentModels: (executor, refresh = false) =>
    request(`/external-agents/${executor}/models?refresh=${refresh ? "true" : "false"}`),
  setExternalAgentsEnabled: (enabled) =>
    request("/external-agents/enable", { method: "POST", body: JSON.stringify({ enabled }) }),
  // One call for "make this engine usable": opts the profile in, re-probes, and
  // starts the CLI's own sign-in if one is needed.
  connectExternalAgent: (executor) =>
    request(`/external-agents/${executor}/connect`, { method: "POST" }),
  // The one-off safety check: runs this engine on a throwaway repository with a
  // fixed, harmless instruction and records that it behaved. Runs are refused
  // until it passes, so this is what makes an installed engine usable.
  validateExternalAgent: (executor) =>
    request(`/external-agents/${executor}/validate`, { method: "POST" }),
  disclosureCsrf: () => request("/external-agents/disclosures/csrf"),
  listDisclosures: (chatId) => request(`/external-agents/disclosures?chat_id=${encodeURIComponent(chatId)}`),
  previewDisclosure: (payload, csrfToken) =>
    request("/external-agents/disclosures/preview", {
      method: "POST", body: JSON.stringify(payload),
      headers: { "X-Neo-Disclosure-Csrf": csrfToken },
    }),
  approveDisclosure: (id, csrfToken) =>
    request(`/external-agents/disclosures/${id}/approve`, {
      method: "POST", headers: { "X-Neo-Disclosure-Csrf": csrfToken },
    }),
  revokeDisclosure: (id, csrfToken) =>
    request(`/external-agents/disclosures/${id}`, {
      method: "DELETE", headers: { "X-Neo-Disclosure-Csrf": csrfToken },
    }),
  externalAgentLogin: (executor) => request(`/external-agents/${executor}/login`),
  cancelExternalAgentLogin: (executor) =>
    request(`/external-agents/${executor}/login`, { method: "DELETE" }),
  agentDefinitions: (includeDisabled = true) =>
    request(`/agents/definitions?include_disabled=${includeDisabled ? "true" : "false"}`),
  createAgentDefinition: (payload) => request("/agents/definitions", {
    method: "POST", body: JSON.stringify(payload),
  }),
  updateAgentDefinition: (id, payload) => request(`/agents/definitions/${id}`, {
    method: "PATCH", body: JSON.stringify(payload),
  }),
  disableAgentDefinition: (id) => request(`/agents/definitions/${id}`, { method: "DELETE" }),
  resetBuiltinAgents: () => request("/agents/definitions/reset-builtins", { method: "POST" }),
  chatTools: (chatId) => request(`/chats/${chatId}/tools`),
  /**
   * The skills library, each entry carrying whether it is on for this chat.
   * Without a chat id the answer is the library's own defaults, which is what
   * the panel wants before a conversation exists.
   */
  skills: (chatId = null) =>
    request(`/skills${chatId ? `?chat_id=${chatId}` : ""}`),
  createSkill: (payload) =>
    request("/skills", { method: "POST", body: JSON.stringify(payload) }),
  installSkillFromFolder: (path) =>
    request("/skills/folder", { method: "POST", body: JSON.stringify({ path }) }),
  installSkillFromGithub: (url) =>
    request("/skills/github", { method: "POST", body: JSON.stringify({ url }) }),
  updateSkill: (skillId, changes) =>
    request(`/skills/${skillId}`, { method: "PATCH", body: JSON.stringify(changes) }),
  removeSkill: (skillId) => request(`/skills/${skillId}`, { method: "DELETE" }),
  agentDelegations: (params = {}) => {
    const search = new URLSearchParams();
    if (params.parentRunId) search.set("parent_run_id", params.parentRunId);
    if (params.childRunId) search.set("child_run_id", params.childRunId);
    if (params.status) search.set("status", params.status);
    search.set("limit", String(params.limit ?? 100));
    return request(`/agents/delegations?${search.toString()}`);
  },
  createRuleProfile: (payload) => request("/rules/profiles", { method: "POST", body: JSON.stringify(payload) }),
  updateRuleProfile: (id, payload) => request(`/rules/profiles/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  disableRuleProfile: (id) => request(`/rules/profiles/${id}`, { method: "DELETE" }),
  resolveRules: (payload) => request("/rules/resolve", { method: "POST", body: JSON.stringify(payload) }),
  importRepoRules: (repoId) => request(`/rules/repos/${repoId}/import`, { method: "POST" }),
  ruleLogs: () => request("/rules/resolution-logs?limit=50"),
  lspStatus: () => request("/lsp/status"),
  lspServers: () => request("/lsp/servers"),
  lspStart: (workspaceId, language = "python") => request(`/lsp/workspaces/${workspaceId}/start`, {
    method: "POST", body: JSON.stringify({ language }),
  }),
  lspStop: (workspaceId) => request(`/lsp/workspaces/${workspaceId}/stop`, {
    method: "POST", body: JSON.stringify({}),
  }),
  lspDiagnostics: (workspaceId) => request(`/lsp/workspaces/${workspaceId}/diagnostics`),
  lspQuery: (workspaceId, action, payload = {}) => request(`/lsp/workspaces/${workspaceId}/${action}`, {
    method: "POST", body: JSON.stringify(payload),
  }),
  exportBundle: (payload) => request("/bundles/export", { method: "POST", body: JSON.stringify(payload) }),
  bundleExports: () => request("/bundles/exports"),
  bundleExport: (bundleId) => request(`/bundles/exports/${bundleId}`),
  bundleImports: () => request("/bundles/imports"),
  bundleImport: (bundleId) => request(`/bundles/imports/${bundleId}`),
  validateBundle: (file) => { const form = new FormData(); form.append("file", file); return request("/bundles/import/validate", { method: "POST", body: form }); },
  importBundle: (file) => { const form = new FormData(); form.append("file", file); form.append("confirm", "true"); form.append("mode", "archive_only"); return request("/bundles/import", { method: "POST", body: form }); },
  githubConnections: () => request("/github/connections"),
  updateGithubConnection: (id, payload) => request(`/github/connections/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(payload) }),
  createGithubConnection: (payload) => request("/github/connections", { method: "POST", body: JSON.stringify(payload) }),
  githubHealth: (id) => request(`/github/connections/${id}/health`, { method: "POST" }),
  importGithubIssue: (id, number) => request(`/github/connections/${id}/issues/${number}/import`, { method: "POST" }),
  importGithubPr: (id, number) => request(`/github/connections/${id}/pulls/${number}/import`, { method: "POST" }),
  githubItems: () => request("/github/items"),
  githubOperations: () => request("/github/operations"),
  githubCreateTask: (id) => request(`/github/items/${id}/create-task`, { method: "POST" }),
  codeIndex: (repoId) => request(`/code-index/repos/${repoId}`),
  buildCodeIndex: (repoId, force = false) => request(`/code-index/repos/${repoId}/build`, {
    method: "POST", body: JSON.stringify({ force, summarize: true }),
  }),
  codeSymbols: (repoId, params = {}) => {
    const search = new URLSearchParams();
    if (params.q) search.set("q", params.q);
    if (params.symbolType) search.set("symbol_type", params.symbolType);
    search.set("limit", String(params.limit ?? 100));
    return request(`/code-index/repos/${repoId}/symbols?${search.toString()}`);
  },
  codeRoutes: (repoId) => request(`/code-index/repos/${repoId}/routes`),
  codeDependencies: (repoId, relativePath = "") => {
    const search = new URLSearchParams();
    if (relativePath) search.set("relative_path", relativePath);
    return request(`/code-index/repos/${repoId}/dependencies?${search.toString()}`);
  },
  codeSearch: (repoId, q) => request(
    `/code-index/repos/${repoId}/search?${new URLSearchParams({ q, limit: "50" })}`,
  ),
  symbolAwareness: (repoId) => request(`/symbols/repos/${repoId}`),
  buildSymbolAwareness: (repoId, force = false) => request(
    `/symbols/repos/${repoId}/build`, {
      method: "POST", body: JSON.stringify({ force }),
    },
  ),
  symbolDefinitions: (repoId, name) => request(
    `/symbols/repos/${repoId}/definition?${new URLSearchParams({ name })}`,
  ),
  symbolReferencesByName: (repoId, name) => request(
    `/symbols/repos/${repoId}/references?${new URLSearchParams({ name, limit: "100" })}`,
  ),
  documentSymbols: (repoId, repoFileId) => request(
    `/symbols/repos/${repoId}/files/${repoFileId}/document-symbols`,
  ),
  relatedCodeFiles: (repoId, repoFileId) => request(
    `/symbols/repos/${repoId}/files/${repoFileId}/related-files`,
  ),
  reposList: (params = {}) => {
    const search = new URLSearchParams();
    if (params.projectId) search.set("project_id", params.projectId);
    search.set("limit", String(params.limit ?? 100));
    return request(`/repos?${search.toString()}`);
  },
  // Where a folder may be opened from, plus the ones opened recently. The
  // browser cannot produce an absolute path on its own, so this is what turns
  // attaching a folder back into a click for everything after the first time.
  repoRoots: () => request("/repos/roots"),
  // Omitting `path` asks for the top level: the configured root itself when there
  // is one, or the list of roots when there are several.
  browseFolders: (path = null) =>
    request(`/repos/browse${path ? `?${new URLSearchParams({ path })}` : ""}`),
  // The same folders, with the model files (GGUF) in each.
  browseModelFiles: (path = null) =>
    request(`/repos/browse?${new URLSearchParams({ models: "true", ...(path ? { path } : {}) })}`),
  attachFolder: ({ path, projectId = null, name = null }) =>
    request("/repos/register", {
      method: "POST",
      body: JSON.stringify({
        path,
        project_id: projectId,
        name,
        confirm: true,
        access: "live",
      }),
    }),
  registerRepo: (payload) => request("/repos/register", {
    method: "POST", body: JSON.stringify(payload),
  }),
  repo: (repoId) => request(`/repos/${repoId}`),
  repoFiles: (repoId, params = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries({
      q: params.q, extension: params.extension, language: params.language,
    })) if (value) search.set(key, value);
    search.set("limit", String(params.limit ?? 500));
    return request(`/repos/${repoId}/files?${search.toString()}`);
  },
  repoFile: (repoId, repoFileId) => request(`/repos/${repoId}/files/${repoFileId}`),
  deleteRepo: (repoId) => request(`/repos/${repoId}`, { method: "DELETE" }),
  testCommands: (repoId) => request(`/test-runner/repos/${repoId}/commands`),
  detectTestCommands: (repoId) => request(`/test-runner/repos/${repoId}/detect`, { method: "POST" }),
  createTestCommand: (repoId, payload) => request(`/test-runner/repos/${repoId}/commands`, {
    method: "POST", body: JSON.stringify(payload),
  }),
  updateTestCommand: (commandId, payload) => request(`/test-runner/commands/${commandId}`, {
    method: "PATCH", body: JSON.stringify(payload),
  }),
  disableTestCommand: (commandId) => request(`/test-runner/commands/${commandId}`, { method: "DELETE" }),
  runTestCommand: (commandId, payload) => request(`/test-runner/commands/${commandId}/run`, {
    method: "POST", body: JSON.stringify(payload),
  }),
  testRuns: (params = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries({
      repo_id: params.repoId, project_id: params.projectId, task_id: params.taskId,
      agent_run_id: params.agentRunId, patch_application_id: params.patchApplicationId,
      status: params.status,
    })) if (value) search.set(key, value);
    search.set("limit", String(params.limit ?? 50));
    return request(`/test-runner/runs?${search.toString()}`);
  },
  testRun: (runId) => request(`/test-runner/runs/${runId}`),
  gitStatus: (repoId) => request(`/git/repos/${repoId}/status`),
  initGit: (repoId) => request(`/git/repos/${repoId}/init`, {
    method: "POST", body: JSON.stringify({ confirm: true }),
  }),
  gitDiff: (repoId, path = "") => {
    const search = new URLSearchParams();
    if (path) search.set("path", path);
    return request(`/git/repos/${repoId}/diff?${search.toString()}`);
  },
  gitCheckpoints: (repoId, params = {}) => {
    const search = new URLSearchParams();
    if (params.taskId) search.set("task_id", params.taskId);
    if (params.patchApplicationId) search.set("patch_application_id", params.patchApplicationId);
    search.set("limit", String(params.limit ?? 50));
    return request(`/git/repos/${repoId}/checkpoints?${search.toString()}`);
  },
  createGitCheckpoint: (repoId, payload) => request(`/git/repos/${repoId}/checkpoints`, {
    method: "POST", body: JSON.stringify({ ...payload, confirm: true }),
  }),
  gitCheckpoint: (checkpointId) => request(`/git/checkpoints/${checkpointId}`),
  restoreGitCheckpoint: (checkpointId) => request(`/git/checkpoints/${checkpointId}/restore`, {
    method: "POST", body: JSON.stringify({ confirm: true }),
  }),
  gitOperations: (repoId) => request(`/git/repos/${repoId}/operations`),
  filesList: (params = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries({
      q: params.q, extension: params.extension, project_id: params.projectId,
      task_id: params.taskId, note_id: params.noteId, trashed: params.trashed ? "true" : "",
    })) if (value) search.set(key, value);
    search.set("limit", String(params.limit ?? 100));
    return request(`/files?${search.toString()}`);
  },
  file: (fileId) => request(`/files/${fileId}`),
  uploadFile: (file, links = {}) => {
    const form = new FormData();
    form.append("file", file);
    if (links.projectId) form.append("project_id", links.projectId);
    if (links.taskId) form.append("task_id", links.taskId);
    if (links.noteId) form.append("note_id", links.noteId);
    return request("/files/upload", { method: "POST", body: form });
  },
  // Delete moves a file to Trash; deleting it permanently is only offered from there.
  deleteFile: (fileId) => request(`/files/${fileId}`, { method: "DELETE" }),
  restoreFile: (fileId) => request(`/files/${fileId}/restore`, { method: "POST" }),
  deleteFilePermanently: (fileId) => request(`/files/${fileId}/permanent`, { method: "DELETE" }),
  emptyFilesTrash: () => request("/files/trash/empty", { method: "POST" }),
  summarizeFile: (fileId) => request(`/files/${fileId}/summarize`, { method: "POST" }),
  attachFile: (fileId, linkType, targetId) => request(`/files/${fileId}/links`, {
    method: "POST", body: JSON.stringify({ link_type: linkType, target_id: targetId }),
  }),
  detachFile: (fileId, linkId) => request(`/files/${fileId}/links/${linkId}`, { method: "DELETE" }),
  answerFileUrl: (chatId, messageId, kind) => `${API_BASE}/chats/${chatId}/messages/${messageId}/file?kind=${kind}`,
  fileDownloadUrl: (fileId) => `${API_BASE}/files/${fileId}/download`,

  galleryList: (params = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries({
      q: params.q, chat_id: params.chatId, project_id: params.projectId,
      status: params.status, origin: params.origin, since: params.since, until: params.until,
    })) if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
    for (const tag of params.tags ?? []) search.append("tag", tag);
    if (params.pinned !== undefined) search.set("pinned", String(params.pinned));
    search.set("limit", String(params.limit ?? 60));
    if (params.offset) search.set("offset", String(params.offset));
    return request(`/gallery/items?${search.toString()}`);
  },
  chatConfig: () => request("/chat-config"),
  newVersion: () => request("/new-version"),
  lookForNewVersions: (looks) =>
    request("/new-version", { method: "POST", body: JSON.stringify({ looks }) }),
  updateChatConfig: (payload) =>
    request("/chat-config", { method: "POST", body: JSON.stringify(payload) }),
  keyboardConfig: () => request("/keybindings/config"),
  appearanceConfig: () => request("/appearance/config"),
  performance: (route = "chat") => request(`/performance?route=${encodeURIComponent(route)}`),
  updatePerformance: (mode) =>
    request("/performance", { method: "PUT", body: JSON.stringify({ mode }) }),
  updateAppearanceConfig: (payload) =>
    request("/appearance/config", { method: "POST", body: JSON.stringify(payload) }),
  sidebarNavConfig: () => request("/sidebar-nav/config"),
  //: `hidden` is sent in full rather than as a patch -- one screen of toggles,
  //: no second writer to race. See the route module for why.
  updateSidebarNavConfig: (payload) =>
    request("/sidebar-nav/config", { method: "POST", body: JSON.stringify(payload) }),

  // -- Voice input ----------------------------------------------------------
  voiceStatus: () => request("/voice/status"),
  /**
   * Transcribe a recording. `pcm` is an Int16Array of 16 kHz mono samples.
   *
   * Results arrive as newline-delimited JSON rather than one response because a long
   * recording takes seconds to decode, and a composer that sits still that long reads
   * as a hung screen. The record with `type: "final"` is the authoritative one.
   */
  transcribeVoice: (pcm, { language, partial, spokenPunctuation, onEvent, signal } = {}) => {
    const query = new URLSearchParams();
    if (language) query.set("language", language);
    if (partial) query.set("partial", "true");
    if (spokenPunctuation) query.set("spoken_punctuation", "true");
    const suffix = query.toString() ? `?${query}` : "";
    return streamBinaryRequest(`/voice/transcribe${suffix}`, pcm, onEvent, signal);
  },
  warmVoice: () => request("/voice/warm", { method: "POST" }),
  installVoiceEngine: (onEvent) => streamRequest("/voice/engine/install", {}, onEvent),
  cancelVoiceEngineInstall: () => request("/voice/engine/install/cancel", { method: "POST" }),
  voiceModels: () => request("/voice/models"),
  installVoiceModel: (modelId, onEvent, signal) =>
    streamRequest("/voice/models/install", { model_id: modelId }, onEvent, signal),
  cancelVoiceModelInstall: (modelId) =>
    request("/voice/models/install/cancel", {
      method: "POST",
      body: JSON.stringify({ model_id: modelId }),
    }),
  updateKeyboardConfig: (payload) =>
    request("/keybindings/config", { method: "POST", body: JSON.stringify(payload) }),
  setKeybinding: (keymap, commandId, sequence) =>
    request(`/keybindings/overrides/${keymap}/${encodeURIComponent(commandId)}`,
      { method: "PUT", body: JSON.stringify({ sequence }) }),
  clearKeybinding: (keymap, commandId) =>
    request(`/keybindings/overrides/${keymap}/${encodeURIComponent(commandId)}`, { method: "DELETE" }),
  resetKeybindings: () => request("/keybindings/overrides", { method: "DELETE" }),
  galleryConfig: () => request("/gallery/config"),
  updateGalleryConfig: (payload) =>
    request("/gallery/config", { method: "POST", body: JSON.stringify(payload) }),
  galleryItem: (itemId) => request(`/gallery/items/${itemId}`),
  // Sending ids rather than bytes is the whole point: an image Neo has already
  // seen is referred to, never re-uploaded.
  uploadGalleryImage: (file, context = {}) => {
    const form = new FormData();
    form.append("file", file);
    form.append("origin", context.origin ?? "upload");
    if (context.chatId) form.append("chat_id", String(context.chatId));
    if (context.messageId) form.append("message_id", String(context.messageId));
    if (context.projectId) form.append("project_id", context.projectId);
    return request("/gallery/items", { method: "POST", body: form });
  },
  enrolGalleryImage: (payload) =>
    request("/gallery/items/enrol", { method: "POST", body: JSON.stringify(payload) }),
  updateGalleryItem: (itemId, payload) =>
    request(`/gallery/items/${itemId}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteGalleryItem: (itemId, { purge = false } = {}) =>
    request(`/gallery/items/${itemId}${purge ? "?purge=true" : ""}`, { method: "DELETE" }),
  describeGalleryItem: (itemId) =>
    request(`/gallery/items/${itemId}/describe`, { method: "POST" }),
  cancelGalleryDescription: (itemId) =>
    request(`/gallery/items/${itemId}/describe/cancel`, { method: "POST" }),
  galleryQueue: () => request("/gallery/queue"),
  describeGallery: () => request("/gallery/queue/start", { method: "POST" }),
  stopGallery: () => request("/gallery/queue/stop", { method: "POST" }),
  searchGallery: (payload) =>
    request("/gallery/search", { method: "POST", body: JSON.stringify(payload) }),
  galleryImageUrl: (itemId) => `${API_BASE}/gallery/items/${itemId}/image`,
  galleryThumbnailUrl: (itemId) => `${API_BASE}/gallery/items/${itemId}/thumbnail`,
  artifactsList: (params = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries({ project_id: params.projectId, task_id: params.taskId,
      agent_run_id: params.agentRunId, artifact_type: params.artifactType })) if (value) search.set(key, value);
    return request(`/artifacts?${search.toString()}`);
  },
  createArtifact: (payload) => request("/artifacts", { method: "POST", body: JSON.stringify(payload) }),
  artifact: (artifactId) => request(`/artifacts/${artifactId}`),
  artifactDownloadUrl: (artifactId) => `${API_BASE}/artifacts/${artifactId}/download`,
  proposePatch: (payload) => request("/patches/propose", {
    method: "POST", body: JSON.stringify(payload),
  }),
  validatePatchApply: (artifactId, fileId = null) => request(
    `/patches/${artifactId}/validate-apply`, {
      method: "POST", body: JSON.stringify({ file_id: fileId }),
    },
  ),
  applyPatch: (artifactId, fileId = null) => request(`/patches/${artifactId}/apply`, {
    method: "POST", body: JSON.stringify({ file_id: fileId, confirm: true }),
  }),
  patchApplications: (params = {}) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries({
      artifact_id: params.artifactId, file_id: params.fileId, task_id: params.taskId,
      project_id: params.projectId, agent_run_id: params.agentRunId,
    })) if (value) search.set(key, value);
    return request(`/patches/applications?${search.toString()}`);
  },
  patchApplication: (applicationId) => request(`/patches/applications/${applicationId}`),
  patchApplicationDownloadUrl: (applicationId, version = null) =>
    `${API_BASE}/patches/applications/${applicationId}/download${version ? `?version=${version}` : ""}`,
  sidebar: () => request("/sidebar"),
  createChat: (projectId = null) =>
    request("/chats", {
      method: "POST",
      body: JSON.stringify({ project_id: projectId }),
    }),
  forkChat: (chatId, messageId) =>
    request(`/chats/${chatId}/fork`, {
      method: "POST",
      body: JSON.stringify({ message_id: messageId }),
    }),
  compactChat: (chatId, llmId = null) =>
    request(`/chats/${chatId}/compact`, {
      method: "POST",
      body: JSON.stringify({ llm_id: llmId }),
    }),
  // `signal` lets a newer chat-open cancel this one; see `loadChat`.
  getChat: (chatId, { signal } = {}) => request(`/chats/${chatId}`, signal ? { signal } : {}),
  getMessageMemory: (chatId, messageId) => request(`/chats/${chatId}/messages/${messageId}/memory`),
  sendMessage: (chatId, prompt, llmId = null, context = {}) =>
    request(`/chats/${chatId}/messages`, {
      method: "POST",
      body: JSON.stringify({
        prompt,
        llm_id: llmId,
        memory_enabled: context.memoryEnabled ?? true,
        memory_incognito: context.memoryIncognito ?? false,
        effort: context.effort ?? null,
      }),
    }),
  /**
   * Start the next turn. `context.mode` picks which kind: "chat" for a reply,
   * "agent" for a run. One call either way, because from the thread's point of
   * view the user did the same thing -- they sent a message.
   */
  startChatGeneration: (
    chatId,
    prompt,
    llmId = null,
    clientRequestId = null,
    context = {},
  ) =>
    request(`/chats/${chatId}/generations`, {
      method: "POST",
      body: JSON.stringify(messageBody(prompt, llmId, clientRequestId, context)),
    }),
  updateChat: (chatId, changes) =>
    request(`/chats/${chatId}`, { method: "PATCH", body: JSON.stringify(changes) }),
  // Ask the local chat model to load while the user is still reading or typing,
  // so the first message does not pay for it. The server decides whether to.
  warmChatModel: (options = {}) => request("/chat-model/warm", { method: "POST", body: JSON.stringify(options) }),
  // One tail over every chat in the profile. Omitting `after` asks the server
  // where to start; it answers with a `cursor` record on the stream itself, so
  // there is no gap between deciding and subscribing.
  streamAllChatEvents: (after, onEvent, signal) =>
    streamGet(
      `/chat-events${after === null || after === undefined ? "" : `?after=${after}`}`,
      onEvent,
      signal,
    ),
  // Messages written ahead while a chat is still working (WaitingMessages.jsx). Every one of
  // these answers with the whole list as it is now.
  /** A question on the side: nothing of it is kept. */
  askAside: (chatId, question, onEvent, signal) =>
    streamRequest(`/chats/${chatId}/aside`, question, onEvent, signal),
  fasterLlm: () => request("/llms/faster"),
  prompts: () => request("/prompts"),
  keepPrompt: (prompt) => request("/prompts", { method: "POST", body: JSON.stringify(prompt) }),
  changePrompt: (id, prompt) => request(`/prompts/${id}`, { method: "PUT", body: JSON.stringify(prompt) }),
  forgetPrompt: (id) => request(`/prompts/${id}`, { method: "DELETE" }),
  promptUsed: (id) => request(`/prompts/${id}/used`, { method: "POST" }),
  waitingMessages: (chatId) => request(`/chats/${chatId}/waiting`),
  addWaiting: (chatId, prompt, llmId, key, context = {}) =>
    request(`/chats/${chatId}/waiting`, {
      method: "POST",
      body: JSON.stringify(messageBody(prompt, llmId, key, context)),
    }),
  changeWaiting: (chatId, id, prompt) =>
    request(`/chats/${chatId}/waiting/${id}`, { method: "PATCH", body: JSON.stringify({ prompt }) }),
  removeWaiting: (chatId, id) => request(`/chats/${chatId}/waiting/${id}`, { method: "DELETE" }),
  orderWaiting: (chatId, ids) =>
    request(`/chats/${chatId}/waiting/order`, { method: "POST", body: JSON.stringify({ ids }) }),
  waitingNow: (chatId, id) => request(`/chats/${chatId}/waiting/${id}/now`, { method: "POST" }),
  waitingGo: (chatId) => request(`/chats/${chatId}/waiting/go`, { method: "POST" }),
  carryOn: (chatId, now, folderChoice, chatCopy) =>
    request(`/chats/${chatId}/waiting/carry-on`, {
      method: "POST", body: JSON.stringify({ now, folder_choice: folderChoice, chat_copy: chatCopy }),
    }).then(begun),
  copyStatus: (id) => request(`/chats/${id}/copy/status`),
  copyUndoChoices: (id) => request(`/chats/${id}/copy/undo`),
  copyChanges: (id) => request(`/chats/${id}/copy/changes`),
  copyReview: (id) => request(`/chats/${id}/copy/review`),
  changeCopy: (id, action, body = {}) => request(`/chats/${id}/copy/${action}`, {
    method: "POST", body: JSON.stringify(body),
  }),
  activeChatGeneration: (chatId) => request(`/chats/${chatId}/generations/active`),
  cancelChatGeneration: (chatId, generationId) =>
    request(`/chats/${chatId}/generations/${generationId}/cancel`, { method: "POST" }),
  localModelGoals: () => request("/local-models/goals"),
  localModelScan: (fresh = false) =>
    request(`/local-models/scan${fresh ? "?fresh=true" : ""}`),
  // One `goal` parameter per goal: ?goal=chat&goal=coding.
  localModelRecommendations: ({
    goals,
    goal = "chat",
    limit = 40,
    includeUnfit = true,
    fresh = false,
  } = {}) =>
    request(
      `/local-models/recommendations?${goalQuery(goals ?? goal)}&limit=${limit}` +
        `&include_unfit=${includeUnfit}${fresh ? "&fresh=true" : ""}`,
    ),
  localModel: (id, goals = "chat") =>
    request(
      `/local-models/models/${id.split("/").map(encodeURIComponent).join("/")}` +
        `?${goalQuery(goals)}`,
    ),
  localModelsInstalled: () => request("/local-models/installed"),
  installLocalModel: (modelId, onEvent, signal) =>
    streamRequest("/local-models/install", { model_id: modelId }, onEvent, signal),
  /** What becomes of a download that is under way. It starts none. */
  followLocalModel: (attempt, onEvent, signal) =>
    streamRequest("/local-models/install/follow", { attempt }, onEvent, signal),
  localModelInstall: () => request("/local-models/install"),
  cancelLocalModelInstall: (modelId, attempt) =>
    request("/local-models/install/cancel", {
      method: "POST",
      body: JSON.stringify({ model_id: modelId, attempt }),
    }),
  // Neo's built-in AI. A model's download includes the engine and the memory search model.
  localAi: () => request("/native-runtime/setup"),
  localAiSetup: (modelId, { licence = null, use = true } = {}) =>
    request("/native-runtime/setup", {
      method: "POST",
      body: JSON.stringify({ model_id: modelId, accept_licence: licence, use }),
    }),
  localAiFinish: (change = false) =>
    request("/native-runtime/setup/finish", {
      method: "POST",
      body: JSON.stringify({ switch: change }),
    }),
  localAiLater: () => request("/native-runtime/setup/later", { method: "POST" }),
  localAiForget: () => request("/native-runtime/setup/forget", { method: "POST" }),
  localAiAutoResume: (on) =>
    request("/native-runtime/preferences", {
      method: "PUT",
      body: JSON.stringify({ auto_resume: on }),
    }),
  // With a path, from that file instead of the internet.
  localAiEngineInstall: (path = null) =>
    request("/native-runtime/install", { method: "POST", body: JSON.stringify({ path }) }),
  engineStatus: () => request("/native-runtime"),
  engineRollback: () => request("/native-runtime/rollback", { method: "POST" }),
  engineNotices: () => request("/native-runtime/notices"),
  saveEngineOption: (change) =>
    request("/native-runtime/preferences", { method: "PUT", body: JSON.stringify(change) }),
  setModelFolder: (path) =>
    request("/native-runtime/models/location", { method: "PUT", body: JSON.stringify({ path }) }),
  localAiCatalogue: ({ goals = ["chat"], fresh = false } = {}) =>
    request(`/native-runtime/catalogue?${goalQuery(goals)}${fresh ? "&fresh=true" : ""}`),
  localAiModels: () => request("/native-runtime/models"),
  localAiDownload: (id, action) =>
    request(`/native-runtime/downloads/${id}/${action}`, { method: "POST" }),
  localAiRemove: (id) =>
    request(`/native-runtime/models/${encodeURIComponent(id)}`, { method: "DELETE" }),
  localAiImport: (path, projectorPath = null) =>
    request("/native-runtime/models/import", {
      method: "POST",
      body: JSON.stringify({ path, projector_path: projectorPath }),
    }),
  localAiImportStatus: () => request("/native-runtime/models/import"),
  localAiImportCancel: () => request("/native-runtime/models/import/cancel", { method: "POST" }),
  localAiEvents: () => new EventSource(`${API_BASE}/native-runtime/downloads/events`),
  localAiSpeedCheck: () => request("/native-runtime/speed-check"),
  localAiMeasure: (model) =>
    request("/native-runtime/speed-check", { method: "POST", body: JSON.stringify({ model }) }),
  llmFeatures: () => request("/llm/features"),
  llmPrivacy: () => request("/llm/privacy"),
  /** Let a feature fall back on one exact cloud model, or stop it. */
  setCloudFallback: (routeName, allow, model = {}) =>
    request(`/llm/routes/${encodeURIComponent(routeName)}/hosted-fallback`, {
      method: "PUT",
      body: JSON.stringify({ allow, choose: allow, provider_id: model.provider_id, model_id: model.model_id }),
    }),
  allowHostedFallback: (route, allow) =>
    request(`/llm/routes/${encodeURIComponent(route.route_name)}/hosted-fallback`, {
      method: "PUT",
      body: JSON.stringify({
        allow,
        provider_id: route.fallback_provider_id,
        model_id: route.fallback_model_id,
      }),
    }),
  llmEffects: (id) => request(`/llms/${encodeURIComponent(id)}/effects`),
  compareUseCases: () => request("/model-compare/use-cases"),
  compareCandidates: () => request("/model-compare/candidates"),
  addComparisonModel: (model, baseUrl = "") =>
    request("/model-compare/models", {
      method: "POST",
      body: JSON.stringify({ model, base_url: baseUrl }),
    }),
  comparePlan: (payload) =>
    request("/model-compare/plan", { method: "POST", body: JSON.stringify(payload) }),
  runComparison: (payload, onEvent, signal) =>
    streamRequest("/model-compare/run", payload, onEvent, signal),
  cancelComparison: (runId) =>
    request("/model-compare/cancel", {
      method: "POST",
      body: JSON.stringify({ run_id: runId }),
    }),
  llms: () => request("/llms"),
  selectLlm: (id, told = false) =>
    request("/llms/active/select", { method: "PUT", body: JSON.stringify({ id, told }) }),
  saveLlm: (config) =>
    request(`/llms/${encodeURIComponent(config.id)}`, {
      method: "PUT",
      body: JSON.stringify(config),
    }),
  deleteLlm: (id) => request(`/llms/${encodeURIComponent(id)}`, { method: "DELETE" }),
  testLlm: (id) => request(`/llms/${encodeURIComponent(id)}/test`, { method: "POST" }),
  llmProviders: () => request("/llm/providers"),
  createLlmProvider: (payload) => request("/llm/providers", {
    method: "POST", body: JSON.stringify(payload),
  }),
  updateLlmProvider: (id, payload) => request(`/llm/providers/${encodeURIComponent(id)}`, {
    method: "PATCH", body: JSON.stringify(payload),
  }),
  deleteLlmProvider: (id) => request(`/llm/providers/${encodeURIComponent(id)}`, {
    method: "DELETE",
  }),
  discoverLlmModels: (providerId) =>
    request(`/llm/providers/${encodeURIComponent(providerId)}/discover`, { method: "POST" }),
  llmModels: (providerId = "") => request(
    `/llm/models${providerId ? `?provider_id=${encodeURIComponent(providerId)}` : ""}`,
  ),
  createLlmModel: (payload) => request("/llm/models", {
    method: "POST", body: JSON.stringify(payload),
  }),
  updateLlmModel: (id, payload) => request(`/llm/models/${encodeURIComponent(id)}`, {
    method: "PATCH", body: JSON.stringify(payload),
  }),
  deleteLlmModel: (id) => request(`/llm/models/${encodeURIComponent(id)}`, {
    method: "DELETE",
  }),
  llmRoutes: () => request("/llm/routes"),
  updateLlmRoute: (name, payload) => request(`/llm/routes/${encodeURIComponent(name)}`, {
    method: "PATCH", body: JSON.stringify(payload),
  }),
  testLlmRoute: (routeName) => request("/llm/health", {
    method: "POST", body: JSON.stringify({ route_name: routeName }),
  }),
  testLlmProvider: (providerId, modelId) => request("/llm/health", {
    method: "POST", body: JSON.stringify({ provider_id: providerId, model_id: modelId }),
  }),
  llmUsage: () => request("/llm/usage?limit=50"),
  updateChatMessage: (chatId, messageId, content, context = {}) =>
    request(`/chats/${chatId}/messages/${messageId}`, {
      method: "PATCH",
      body: JSON.stringify({
        content,
        memory_enabled: context.memoryEnabled ?? true,
        memory_incognito: context.memoryIncognito ?? false,
      }),
    }),
  rerunChatMessage: (
    chatId,
    messageId,
    prompt,
    llmId = null,
    clientRequestId = null,
    context = {},
  ) =>
    request(`/chats/${chatId}/messages/${messageId}/rerun${discardQuery(context.discard)}`, {
      method: "POST",
      body: JSON.stringify({
        prompt,
        only_last: context.onlyLast ?? false,
        llm_id: llmId,
        client_request_id: clientRequestId,
        timezone: context.timezone || null,
        locale: context.locale || null,
        memory_enabled: context.memoryEnabled ?? true,
        memory_incognito: context.memoryIncognito ?? false,
      }),
    }),
  /** The file ChatGPT or Claude gave the person, sent to this computer's own Neo as it is. */
  bringInChats: (file, onEvent) => streamBinaryRequest("/old-chats", file, onEvent),
  searchChats: (query, limit = 30) =>
    request(`/chats/search?${new URLSearchParams({ q: query, limit: String(limit) })}`),
  renameChat: (chatId, title) =>
    request(`/chats/${chatId}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    }),
  // Everything the sidebar is not showing. Fetched only when the Archived
  // section is opened -- the sidebar itself carries the count, so the list is
  // never loaded to render a heading.
  archivedChats: (limit = 200) => request(`/chats/archived?limit=${limit}`),
  archiveChat: (chatId, archived) =>
    request(`/chats/${chatId}`, {
      method: "PATCH",
      body: JSON.stringify({ archived }),
    }),
  pinChat: (chatId, pinned) =>
    request(`/chats/${chatId}`, {
      method: "PATCH",
      body: JSON.stringify({ pinned }),
    }),
  deleteChat: (chatId, context = {}) => {
    const params = new URLSearchParams({
      memory_enabled: String(context.memoryEnabled ?? true),
      memory_incognito: String(context.memoryIncognito ?? false),
    });
    if (context.discard) params.set("discard", context.discard);
    return request(`/chats/${chatId}?${params}`, { method: "DELETE" });
  },
  createProject: (name) =>
    request("/chat-projects", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  deleteProject: (projectId, discard) => request(`/chat-projects/${projectId}${discardQuery(discard)}`, { method: "DELETE" }),
  chatProjects: () => request("/chat-projects"),
  memory: () => request("/memory"),
  createMemory: (payload) =>
    request("/memory", { method: "POST", body: JSON.stringify(payload) }),
  updateMemory: (id, payload) =>
    request(`/memory/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteMemory: (id) => request(`/memory/${id}`, { method: "DELETE" }),
  memoryHistory: (id) => request(`/memory/${id}/history`),
  memoryChoices: () => request("/memory/choices"),
  chooseMemory: (payload) =>
    request("/memory/choices", { method: "PATCH", body: JSON.stringify(payload) }),
  memoryCategories: () => request("/memory/categories"),
  createMemoryCategory: (payload) =>
    request("/memory/categories", { method: "POST", body: JSON.stringify(payload) }),
  updateMemoryCategory: (key, payload) =>
    request(`/memory/categories/${key}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteMemoryCategory: (key) => request(`/memory/categories/${key}`, { method: "DELETE" }),
  exportMemory: () => request("/memory/export"),
  importMemory: (payload) =>
    request("/memory/import", { method: "POST", body: JSON.stringify(payload) }),
  forgetMemories: (payload) =>
    request("/memory/forget", { method: "POST", body: JSON.stringify(payload) }),
  memoryCandidates: () => request("/memory/candidates"),
  acceptMemoryCandidate: (id, payload = {}) =>
    request(`/memory/candidates/${id}/accept`, { method: "POST", body: JSON.stringify(payload) }),
  rejectMemoryCandidate: (id, payload = {}) =>
    request(`/memory/candidates/${id}/reject`, { method: "POST", body: JSON.stringify(payload) }),
  searchConfig: (timezone) => request(`/search/config${timezone ? `?timezone=${encodeURIComponent(timezone)}` : ""}`),
  //: Every provider the server knows, with whether it can be used right now.
  searchProviders: () => request("/search/providers"),
  updateSearchConfig: (payload) =>
    request("/search/config", { method: "POST", body: JSON.stringify(payload) }),
  testSearchProvider: (payload = {}) =>
    request("/search/test", { method: "POST", body: JSON.stringify(payload) }),

  researchClear: () => request("/research/clear", { method: "DELETE" }),
  researchDelete: (jobId) => request(`/research/${encodeURIComponent(jobId)}`, { method: "DELETE" }),
  researchStart: (payload) =>
    request("/research/start", { method: "POST", body: JSON.stringify(payload) }).then(begun),
  researchList: (limit = 20) => request(`/research/list?limit=${limit}`),
  researchJob: (jobId) => request(`/research/${jobId}`),
  researchStatus: (jobId) => request(`/research/${jobId}/status`),
  researchReport: (jobId) => request(`/research/${jobId}/report`),
  researchCancel: (jobId) =>
    request(`/research/${jobId}/cancel`, { method: "POST" }),
  researchSaveToNote: (jobId, payload = {}) =>
    request(`/research/${jobId}/save-to-note`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  researchEvents: (jobId) => `${API_BASE}/research/${jobId}/events`,
  researchPlan: (payload, signal) =>
    request("/research/plan", { method: "POST", body: JSON.stringify(payload), signal }),
  researchPlanCancel: () => request("/research/plan", { method: "DELETE" }),
  researchEstimates: () => request("/research/estimates"),
  providerRuntimeStatus: () => request("/providers/runtime/status"),
  providerRuntimeHealth: () => request("/providers/runtime/health"),
  providerRuntimeRequests: () => request("/providers/runtime/requests"),
  providerRuntimeUsage: () => request("/providers/runtime/usage"),
  providerRuntimeRateLimits: () => request("/providers/runtime/rate-limits"),
  evalSuites: () => request("/evals/suites"),
  evalRuns: () => request("/evals/runs"),
  runEval: (suiteId, payload = {}) => request(`/evals/suites/${encodeURIComponent(suiteId)}/run`, { method: "POST", body: JSON.stringify({ fixture_mode: true, ...payload }) }),
  evalReport: (runId) => request(`/evals/runs/${encodeURIComponent(runId)}/report`),
  setEvalBaseline: (runId, name = "stable") => request(`/evals/runs/${encodeURIComponent(runId)}/set-baseline`, { method: "POST", body: JSON.stringify({ name }) }),
  workspaces: () => request("/workspaces"),
  createWorkspace: (payload) => request("/workspaces", {method:"POST",body:JSON.stringify(payload)}),
  workspaceReport: (id) => request(`/workspaces/${encodeURIComponent(id)}/report`),
  continuityBundles: () => request("/continuity/bundles"),
  continuityExport: (payload) => request("/continuity/export", {method:"POST",body:JSON.stringify(payload)}),
  continuityReport: (id) => request(`/continuity/bundles/${encodeURIComponent(id)}/report`),

  notesList: (params = {}, { signal } = {}) => {
    const search = new URLSearchParams();
    if (params.q) search.set("q", params.q);
    if (params.tag) search.set("tag", params.tag);
    if (params.tags?.length) search.set("tags", params.tags.join(","));
    if (params.tagsMode) search.set("tags_mode", params.tagsMode);
    if (params.view) search.set("view", params.view);
    if (params.folderId) search.set("folder_id", params.folderId);
    if (params.smartId) search.set("smart_id", params.smartId);
    if (params.tzOffset !== undefined) search.set("tz_offset", String(params.tzOffset));
    if (params.sort) search.set("sort", params.sort);
    if (params.order) search.set("order", params.order);
    if (params.includeBody === false) search.set("include_body", "false");
    if (params.includeArchived) search.set("include_archived", "true");
    if (params.pinnedFirst === false) search.set("pinned_first", "false");
    search.set("limit", String(params.limit ?? 50));
    search.set("offset", String(params.offset ?? 0));
    return request(`/notes?${search.toString()}`, signal ? { signal } : {});
  },
  notesTags: () => request("/notes/tags"),
  notesSidebar: ({ signal, tzOffset } = {}) =>
    request(`/notes/sidebar${tzOffset !== undefined ? `?tz_offset=${tzOffset}` : ""}`, signal ? { signal } : {}),
  createSmartFolder: (payload) =>
    request("/notes/smart-folders", { method: "POST", body: JSON.stringify(payload) }),
  updateSmartFolder: (id, payload) =>
    request(`/notes/smart-folders/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteSmartFolder: (id) => request(`/notes/smart-folders/${id}`, { method: "DELETE" }),
  renameNoteTag: (tag, name) =>
    request(`/notes/tags/${encodeURIComponent(tag)}/rename`, { method: "POST", body: JSON.stringify({ name }) }),
  deleteNoteTag: (tag) => request(`/notes/tags/${encodeURIComponent(tag)}`, { method: "DELETE" }),
  note: (noteId, { signal, includeDeleted } = {}) =>
    request(
      `/notes/${noteId}${includeDeleted ? "?include_deleted=true" : ""}`,
      signal ? { signal } : {},
    ),
  createNote: (payload, { keepalive } = {}) =>
    request("/notes", { method: "POST", body: JSON.stringify(payload), keepalive }),
  updateNote: (noteId, payload) =>
    request(`/notes/${noteId}`, { method: "PATCH", body: JSON.stringify(payload) }),
  // Whole-content write on top of `base_revision`; a 409 carries the captured conflict.
  writeNoteContent: (noteId, payload, { keepalive } = {}) =>
    request(`/notes/${noteId}/content`, {
      method: "PUT",
      body: JSON.stringify(payload),
      keepalive,
    }),
  moveNote: (noteId, folderId) =>
    request(`/notes/${noteId}/move`, {
      method: "POST",
      body: JSON.stringify({ folder_id: folderId || null }),
    }),
  restoreNote: (noteId, folderId = null) =>
    request(`/notes/${noteId}/restore`, {
      method: "POST",
      body: JSON.stringify({ folder_id: folderId }),
    }),
  duplicateNote: (noteId) => request(`/notes/${noteId}/duplicate`, { method: "POST" }),
  deleteNotePermanently: (noteId) =>
    request(`/notes/${noteId}?permanent=true`, { method: "DELETE" }),
  emptyNotesTrash: () => request("/notes/trash", { method: "DELETE" }),
  noteVersions: (noteId) => request(`/notes/${noteId}/versions`),
  noteVersion: (noteId, versionId) => request(`/notes/${noteId}/versions/${versionId}`),
  restoreNoteVersion: (noteId, versionId, payload) =>
    request(`/notes/${noteId}/versions/${versionId}/restore`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  noteConflicts: (noteId, { includeResolved = false } = {}) =>
    request(`/notes/${noteId}/conflicts${includeResolved ? "?include_resolved=true" : ""}`),
  resolveNoteConflict: (noteId, conflictId, payload) =>
    request(`/notes/${noteId}/conflicts/${conflictId}/resolve`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  noteSettings: () => request("/notes/settings"),
  updateNoteSettings: (payload) =>
    request("/notes/settings", { method: "PATCH", body: JSON.stringify(payload) }),
  createNoteFolder: (payload) =>
    request("/notes/folders", { method: "POST", body: JSON.stringify(payload) }),
  updateNoteFolder: (folderId, payload) =>
    request(`/notes/folders/${folderId}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteNoteFolder: (folderId) => request(`/notes/folders/${folderId}`, { method: "DELETE" }),
  pinNote: (noteId, pinned) =>
    request(`/notes/${noteId}/pin`, {
      method: "POST",
      body: JSON.stringify({ pinned }),
    }),
  archiveNote: (noteId, archived) =>
    request(`/notes/${noteId}/archive`, {
      method: "POST",
      body: JSON.stringify({ archived }),
    }),
  deleteNote: (noteId) => request(`/notes/${noteId}`, { method: "DELETE" }),
  // A picture or file for a note; the note's next save is what references it.
  uploadNoteAttachment: (file, name = file.name) => {
    const form = new FormData();
    form.append("file", file, name);
    return request("/notes/attachments", { method: "POST", body: form });
  },
  // An attachment for a locked note, already encrypted here: stored as opaque bytes.
  uploadEncryptedNoteAttachment: (blob) => {
    const form = new FormData();
    form.append("file", blob, "encrypted");
    return request("/notes/attachments?encrypted=true", { method: "POST", body: form });
  },
  /** A stored file's bytes (an attachment to encrypt, decrypt or check). */
  fileBytes: async (fileId) => {
    const response = checked(await fetch(`${API_BASE}/files/${encodeURIComponent(fileId)}/download`, { headers: csrfHeaders("GET") }));
    if (!response.ok) {
      const error = new Error(`Couldn't read an attachment (${response.status}).`);
      error.status = response.status;
      throw error;
    }
    return new Uint8Array(await response.arrayBuffer());
  },

  // Locked notes: the profile password opens their keys (the key itself is unwrapped here).
  noteKeyState: () => request("/notes/keys"),
  setupNoteKeys: (password) => request("/notes/keys/setup", { method: "POST", body: JSON.stringify({ password }) }),
  unlockNoteKeys: (password) => request("/notes/keys/unlock", { method: "POST", body: JSON.stringify({ password }) }),
  rewrapNoteKeys: (password, earlierPassword) =>
    request("/notes/keys/rewrap", { method: "POST", body: JSON.stringify({ password, earlier_password: earlierPassword }) }),
  beginNoteTransition: (noteId, payload) =>
    request(`/notes/${noteId}/transitions`, { method: "POST", body: JSON.stringify(payload) }),
  stageNoteTransitionFile: (noteId, transitionId, blob, name) => {
    const form = new FormData();
    form.append("file", blob, name || "attachment");
    return request(`/notes/${noteId}/transitions/${transitionId}/files`, { method: "POST", body: form });
  },
  commitNoteTransition: (noteId, transitionId, payload) =>
    request(`/notes/${noteId}/transitions/${transitionId}/commit`, { method: "POST", body: JSON.stringify(payload) }),
  abortNoteTransition: (noteId, transitionId) =>
    request(`/notes/${noteId}/transitions/${transitionId}/abort`, { method: "POST" }),

  projectsList: (params = {}) => {
    const search = new URLSearchParams();
    if (params.q) search.set("q", params.q);
    if (params.tag) search.set("tag", params.tag);
    if (params.status) search.set("status", params.status);
    if (params.includeArchived) search.set("include_archived", "true");
    if (params.pinnedFirst === false) search.set("pinned_first", "false");
    search.set("limit", String(params.limit ?? 50));
    search.set("offset", String(params.offset ?? 0));
    return request(`/projects?${search.toString()}`);
  },
  projectsTags: () => request("/projects/tags"),
  project: (projectId) => request(`/projects/${projectId}`),
  createWorkspaceProject: (payload) =>
    request("/projects", { method: "POST", body: JSON.stringify(payload) }),
  updateWorkspaceProject: (projectId, payload) =>
    request(`/projects/${projectId}`, { method: "PATCH", body: JSON.stringify(payload) }),
  pinProject: (projectId, pinned) =>
    request(`/projects/${projectId}/pin`, {
      method: "POST",
      body: JSON.stringify({ pinned }),
    }),
  archiveProject: (projectId, archived) =>
    request(`/projects/${projectId}/archive`, {
      method: "POST",
      body: JSON.stringify({ archived }),
    }),
  deleteWorkspaceProject: (projectId) => request(`/projects/${projectId}`, { method: "DELETE" }),
  attachNoteToProject: (projectId, noteId) =>
    request(`/projects/${projectId}/notes`, {
      method: "POST",
      body: JSON.stringify({ note_id: noteId }),
    }),
  detachNoteFromProject: (projectId, noteId) =>
    request(`/projects/${projectId}/notes/${noteId}`, { method: "DELETE" }),
  projectNotes: (projectId) => request(`/projects/${projectId}/notes`),
  noteProjects: (noteId) => request(`/projects/notes/${noteId}/projects`),

  tasksList: (params = {}) => {
    const search = new URLSearchParams();
    if (params.q) search.set("q", params.q);
    if (params.status) search.set("status", params.status);
    if (params.priority) search.set("priority", params.priority);
    if (params.projectId) search.set("project_id", params.projectId);
    if (params.parentTaskId) search.set("parent_task_id", params.parentTaskId);
    if (params.tag) search.set("tag", params.tag);
    if (params.dueBefore) search.set("due_before", params.dueBefore);
    if (params.dueAfter) search.set("due_after", params.dueAfter);
    if (params.includeArchived) search.set("include_archived", "true");
    if (params.includeDone === false) search.set("include_done", "false");
    if (params.pinnedFirst === false) search.set("pinned_first", "false");
    search.set("limit", String(params.limit ?? 50));
    search.set("offset", String(params.offset ?? 0));
    return request(`/tasks?${search.toString()}`);
  },
  tasksTags: () => request("/tasks/tags"),
  task: (taskId) => request(`/tasks/${taskId}`),
  createTask: (payload) => request("/tasks", { method: "POST", body: JSON.stringify(payload) }),
  updateTask: (taskId, payload) =>
    request(`/tasks/${taskId}`, { method: "PATCH", body: JSON.stringify(payload) }),
  setTaskStatus: (taskId, status) =>
    request(`/tasks/${taskId}/status`, { method: "POST", body: JSON.stringify({ status }) }),
  pinTask: (taskId, pinned) =>
    request(`/tasks/${taskId}/pin`, { method: "POST", body: JSON.stringify({ pinned }) }),
  archiveTask: (taskId, archived) =>
    request(`/tasks/${taskId}/archive`, { method: "POST", body: JSON.stringify({ archived }) }),
  deleteTask: (taskId) => request(`/tasks/${taskId}`, { method: "DELETE" }),
  attachNoteToTask: (taskId, noteId) =>
    request(`/tasks/${taskId}/notes`, { method: "POST", body: JSON.stringify({ note_id: noteId }) }),
  detachNoteFromTask: (taskId, noteId) =>
    request(`/tasks/${taskId}/notes/${noteId}`, { method: "DELETE" }),
  taskNotes: (taskId) => request(`/tasks/${taskId}/notes`),
  noteTasks: (noteId) => request(`/tasks/notes/${noteId}/tasks`),
  projectTasks: (projectId, params = {}) => {
    const search = new URLSearchParams();
    if (params.status) search.set("status", params.status);
    if (params.includeDone === false) search.set("include_done", "false");
    if (params.includeArchived) search.set("include_archived", "true");
    return request(`/projects/${projectId}/tasks?${search.toString()}`);
  },
  createProjectTask: (projectId, payload) =>
    request(`/projects/${projectId}/tasks`, { method: "POST", body: JSON.stringify(payload) }),

  desk: () => request("/desk"),
  // Neo is open here, signed in: the small window may share it.
  deskHere: () => request("/desk/here", { method: "POST" }),
  deskChoose: (choice) => request("/desk", { method: "PATCH", body: JSON.stringify(choice) }),
  deskTaken: () => request("/desk/taken", { method: "POST" }),
  deskTalk: (chatId) => request("/desk/talk", { method: "POST", body: JSON.stringify({ chat_id: chatId }) }),
  deskMayTalk: (ticket) => request(`/desk/talk/${encodeURIComponent(ticket)}`, { method: "POST" }),
  deskQuit: () => request("/desk/quit", { method: "POST" }),

  computer: () => request("/computer"),
  computerEnable: (enabled) =>
    request("/computer/enable", { method: "POST", body: JSON.stringify({ enabled }) }),
  computerChoose: (choice) =>
    request("/computer/choices", { method: "PATCH", body: JSON.stringify(choice) }),
  computerPlace: (place) => request("/computer/places", { method: "PUT", body: JSON.stringify(place) }),
  computerApps: () => request("/computer/apps"),
  computerActivity: (before = "") =>
    request(`/computer/activity${before ? `?before=${encodeURIComponent(before)}` : ""}`),
  computerForget: (task = "") =>
    request(`/computer/activity${task ? `?task=${encodeURIComponent(task)}` : ""}`, { method: "DELETE" }),
  computerAsk: (what) => request("/computer/ask", { method: "POST", body: JSON.stringify({ what }) }),
  workflows: () => request("/workflows"),
  workflowDraft: (text, timezone, signal) =>
    request("/workflows/draft", { method: "POST", body: JSON.stringify({ text, timezone }), signal }),
  workflowCreate: (payload) => request("/workflows", { method: "POST", body: JSON.stringify(payload) }),
  workflowChange: (id, payload) => request(`/workflows/${id}`, { method: "PUT", body: JSON.stringify(payload) }),
  workflowDelete: (id) => request(`/workflows/${id}`, { method: "DELETE" }),
  workflowRun: (id, timezone) =>
    request(`/workflows/${id}/run`, { method: "POST", body: JSON.stringify({ timezone }) }).then(begun),
  workflowContinue: (runId, step, status) =>
    request(`/workflows/runs/${runId}/continue`, { method: "POST", body: JSON.stringify({ step, status }) }).then(begun),
  workflowStop: (runId) => request(`/workflows/runs/${runId}/stop`, { method: "POST" }),
  calendarEventsList: (start, end) =>
    request(`/calendar/events?${new URLSearchParams({ start, end }).toString()}`),
  calendarEvent: (eventId) => request(`/calendar/events/${eventId}`),
  createCalendarEvent: (payload) =>
    request("/calendar/events", { method: "POST", body: JSON.stringify(payload) }),
  // `only` (YYYY-MM-DD): just that date of an event that repeats.
  updateCalendarEvent: (eventId, payload, only = null) =>
    request(`/calendar/events/${eventId}${only ? `?only=${only}` : ""}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteCalendarEvent: (eventId, only = null) =>
    request(`/calendar/events/${eventId}${only ? `?only=${only}` : ""}`, { method: "DELETE" }),
  // Resolving a chat proposal goes through the proposal itself, not the generic
  // event routes: the server writes the event and records the decision on the
  // proposal message in one request, so the card can never disagree with the
  // calendar after a reload.
  // `scope`, for an event that repeats: "one" (the date on the card) or "all".
  approveCalendarProposal: (messageId, scope = null) =>
    request(`/calendar/proposals/${messageId}/approve`, { method: "POST", body: JSON.stringify({ scope }) }),
  declineCalendarProposal: (messageId) =>
    request(`/calendar/proposals/${messageId}/decline`, { method: "POST" }),
  calendarPendingReminders: () => request("/calendar/reminders/pending"),
  ackCalendarReminder: (deliveryId) =>
    request(`/calendar/reminders/${deliveryId}/ack`, { method: "POST" }),

  // Connected accounts. Nothing here ever carries a token: the backend builds
  // every connection shape from an allowlist (see store.PUBLIC_CONNECTION_FIELDS),
  // so there is no field for one to arrive in.
  integrationCatalog: () => request("/integrations/catalog"),
  integrationConnections: () => request("/integrations/connections"),
  // `return_origin` is where the provider's callback sends the browser back to.
  // It is checked against a fixed allowlist server-side before a state is minted
  // and again before it is followed, so passing window.location.origin is safe
  // and a tampered value is refused rather than obeyed.
  startIntegrationConnect: (provider, capabilities) =>
    request("/integrations/oauth/start", {
      method: "POST",
      body: JSON.stringify({
        provider,
        capabilities,
        return_origin: window.location.origin,
      }),
    }),
  setIntegrationSync: (connectionId, enabled) =>
    request(`/integrations/connections/${connectionId}/sync`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  disconnectIntegration: (connectionId) =>
    request(`/integrations/connections/${connectionId}`, { method: "DELETE" }),
  // Registering the OAuth client Neo identifies itself with. Neo is installed
  // rather than hosted, so the client belongs to whoever installed it. The
  // secret is write-only from here: the catalog reports that one is set, never
  // what it is.
  setIntegrationClient: (provider, clientId, clientSecret) =>
    request(`/integrations/providers/${provider}/client`, {
      method: "PUT",
      body: JSON.stringify({ client_id: clientId, client_secret: clientSecret }),
    }),
  clearIntegrationClient: (provider) =>
    request(`/integrations/providers/${provider}/client`, { method: "DELETE" }),

  createAgentSession: (payload) =>
    request("/agent-sessions", { method: "POST", body: JSON.stringify(payload) }),
  agentSession: (sessionId) => request(`/agent-sessions/${sessionId}`),
  agentSessions: (params = {}) => {
    const search = new URLSearchParams();
    if (params.limit) search.set("limit", params.limit);
    if (params.taskId) search.set("task_id", params.taskId);
    const query = search.toString();
    return request(`/agent-sessions${query ? `?${query}` : ""}`);
  },
  sendAgentMessage: (sessionId, content) =>
    request(`/agent-sessions/${sessionId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  decideAgentApproval: (sessionId, approvalId, decision, predicate) =>
    request(`/agent-sessions/${sessionId}/approvals/${approvalId}`, {
      method: "POST",
      body: JSON.stringify({ decision, predicate: predicate ?? null }),
    }),
  cancelAgentSession: (sessionId) =>
    request(`/agent-sessions/${sessionId}/cancel`, { method: "POST" }),
  setAgentSessionMode: (sessionId, mode) =>
    request(`/agent-sessions/${sessionId}`, { method: "PATCH", body: JSON.stringify({ mode }) }),
  deliverAgentChanges: (sessionId, payload) =>
    request(`/agent-sessions/${sessionId}/deliver`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  openPage: (sessionId, path, internet, signal) =>
    request("/pages", {
      method: "POST", signal,
      body: JSON.stringify({ session_id: sessionId, path, internet }),
    }),
  previewScopedDelivery: (sessionId, token) =>
    request(`/agent-sessions/${sessionId}/scoped-delivery/preview`, {
      method: "POST", headers: { "X-Neo-Disclosure-Csrf": token },
    }),
  applyScopedDelivery: (sessionId, reviewId, token) =>
    request(`/agent-sessions/${sessionId}/scoped-delivery/${reviewId}/apply`, {
      method: "POST", headers: { "X-Neo-Disclosure-Csrf": token },
    }),
  undoAgentRun: (sessionId) =>
    request(`/agent-sessions/${sessionId}/undo`, { method: "POST" }),
  exportAgentSession: (sessionId, target) =>
    request(`/agent-sessions/${sessionId}/export?target=${target}`, { method: "POST" }),

};
