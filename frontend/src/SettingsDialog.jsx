/**
 * Settings: one window. What most people need is on the first screens and
 * works where it is shown; everything else is under Advanced.
 *
 * It used to be a menu of thirty-one rows across seven groups, each of which
 * closed the menu and opened a dialog of its own, so changing two things meant
 * going there and back twice. Now each section renders its controls in place,
 * and the sections that are whole screens (Voice input, Keyboard, Connected
 * accounts, Coding engines) are drawn inside the window rather than on top of it.
 *
 * What belongs on a first screen was decided by asking who needs it: a setting
 * everybody touches (theme, name, password), or one a feature cannot work
 * without (a search provider, a voice model, a signed-in engine). Tuning knobs,
 * the model registry, agent definitions and the developer tools are kept, one
 * click further down, under Advanced. Pages that are places rather than
 * settings (Memory, Research, Notes) are in the sidebar; the three that have no
 * sidebar entry (Projects, Files, Repositories) are listed under Advanced so
 * they stay reachable.
 *
 * Every control saves the moment it changes; there is no Save button except
 * where a value has to be typed first (a URL, a key, a password). Writes go
 * through `createSetWriter`, so a burst of changes costs at most one request in
 * flight, replies never land out of order, and a failure puts the control back
 * to what the server last acknowledged rather than to a value it never stored.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { Modal } from "./App.jsx";
import { api } from "./api.js";
import { modelTitle } from "./chatPresentation.js";
import { NOTIFY_STORAGE_KEY, notificationsEnabled } from "./BackgroundTurnToast.jsx";
import { RING_STORAGE_KEY, SOUND_STORAGE_KEY, playChime, ring, ringWanted, soundWanted } from "./chime.js";
import { lazyPanel } from "./lazyPanel.jsx";
import OldChats from "./OldChats.jsx";
import QuitNeo from "./QuitNeo.jsx";
import { renderStatus, setPerformanceMode, subscribeRenderTier } from "./performance.js";
import { createSetWriter } from "./setWriter.js";
import WorkspaceIcon from "./WorkspaceIcon.jsx";

const AccountSettings = lazyPanel(() => import("./AccountSettings.jsx"));
const AiPrivacySettings = lazyPanel(() => import("./AiPrivacySettings.jsx"));
const AppearanceSettings = lazyPanel(() => import("./AppearanceSettings.jsx"));
const BackgroundSettings = lazyPanel(() => import("./BackgroundSettings.jsx"));
const SidebarItemsSettings = lazyPanel(() => import("./SidebarItemsSettings.jsx"));
const VoiceSettings = lazyPanel(() => import("./VoiceSettings.jsx"));
const Integrations = lazyPanel(() => import("./Integrations.jsx"));
const ExternalAgents = lazyPanel(() => import("./ExternalAgents.jsx"));
const ComputerSettings = lazyPanel(() => import("./ComputerSettings.jsx"));
const DeskSettings = lazyPanel(() => import("./DeskSettings.jsx"));
const KeyboardSettings = lazyPanel(() => import("./KeyboardSettings.jsx"));

//: The sections, in the order the window lists them. `preload` names the panels
//: a section draws, fetched when the pointer rests on its entry or it is focused.
//: `description` is left empty where the panel opens with an introduction of
//: its own, so the header does not say the same thing twice.
export const SETTINGS_SECTIONS = [
  {
    id: "general",
    title: "General",
    icon: "globe",
    description: "How Neo searches the web, how it tells you a chat is finished, and how hard it works your computer.",
    preload: [],
  },
  {
    id: "ai",
    title: "AI and privacy",
    icon: "shield",
    description: "Which AI does each job, and what can leave your computer.",
    preload: [AiPrivacySettings],
  },
  {
    id: "account",
    title: "Account",
    icon: "user",
    description: "",
    preload: [AccountSettings],
  },
  {
    id: "appearance",
    title: "Appearance",
    icon: "image",
    description: "The colours, the scene behind the conversation, and what the side menu shows.",
    preload: [AppearanceSettings, BackgroundSettings, SidebarItemsSettings],
  },
  {
    id: "voice",
    title: "Voice input",
    icon: "mic",
    description: "",
    preload: [VoiceSettings],
  },
  {
    id: "accounts",
    title: "Connected accounts",
    icon: "link",
    description: "Let Neo use your Google mail, calendar and documents.",
    preload: [Integrations],
  },
  {
    id: "engines",
    title: "Coding apps",
    icon: "terminal",
    description: "",
    preload: [ExternalAgents],
  },
  {
    id: "computer",
    title: "Your computer",
    icon: "computer",
    description: "",
    preload: [DeskSettings, ComputerSettings],
  },
  {
    id: "keyboard",
    title: "Keyboard",
    icon: "keyboard",
    description: "",
    preload: [KeyboardSettings],
  },
  {
    id: "advanced",
    title: "Advanced",
    icon: "sliders",
    description: "Fine tuning, AI models, roles, and tools for developers.",
    preload: [],
  },
];

export const SETTINGS_SECTION_IDS = SETTINGS_SECTIONS.map((section) => section.id);

/** A section id the window can show, or the first one. */
export function settingsSectionOf(id) {
  return SETTINGS_SECTION_IDS.includes(id) ? id : SETTINGS_SECTION_IDS[0];
}

/**
 * Pages Advanced hands off to, by group: [id, title, description, preload].
 *
 * `id` is what App.jsx opens; `preload` is the `data-preload` name of the page's
 * lazy panel (see PANEL_PRELOADS in App.jsx), or null for one that is not lazy.
 */
export const ADVANCED_PAGES = [
  {
    title: "Models",
    pages: [
      ["models", "Models and providers",
        "Add a model server or an API, choose which model does each job, and set fallbacks.", null],
      ["engine", "Built-in engine",
        "Where it runs models, how long they stay loaded, its version, protection and licences.", "engine"],
    ],
  },
  {
    title: "Agents",
    pages: [
      ["agents", "Agents", "Roles, permissions, tools and skills for agent runs.", "agents"],
      ["rules", "Rules and profiles",
        "Instructions Neo follows in a project, repository or task.", "rules"],
    ],
  },
  {
    title: "Workspace",
    pages: [
      ["projects", "Projects", "Group related chats and work.", "projects"],
      ["files", "Files", "Files you uploaded and files Neo made.", "files"],
      ["repos", "Repositories", "Folders with code that Neo can work in.", "repos"],
      ["github", "GitHub", "Import issues and pull requests from a repository.", "github"],
    ],
  },
  {
    title: "Developer tools",
    pages: [
      ["providerRuntime", "Provider runtime",
        "Route health, rate limits and a redacted log of model requests.", "providerRuntime"],
      ["evaluationHarness", "Evaluation harness",
        "Offline scoring runs, reports and baselines.", "evaluationHarness"],
      ["workspaceOrchestration", "Workspace orchestration",
        "Plans, evidence, readiness and risks for a workspace.", "workspaceOrchestration"],
      ["continuity", "Continuity", "Redacted workspace exports and import checks.", "continuity"],
      ["bundles", "Bundles", "Export and import sanitized archives.", "bundles"],
      ["contextMemory", "Context memory", "Summaries that compact long-running work.", "contextMemory"],
      ["memoryRetrieval", "Workspace retrieval",
        "Search workspace history, with scores and an audit.", "memoryRetrieval"],
      ["reliableWebSearch", "Reliable web search",
        "Search runs with evidence, citations and conflicts.", "reliableWebSearch"],
      ["lsp", "Language server", "Read-only code intelligence for a repository.", "lsp"],
      ["commandSandbox", "Command sandbox",
        "Propose, approve and run allowlisted commands.", "commandSandbox"],
    ],
  },
];

function errorMessage(error) {
  return error?.message || String(error || "");
}

/**
 * One saved value behind one control: loaded once, written on change.
 *
 * `undefined` until the first load lands, so the control can say it is loading
 * rather than showing a default the server may not hold.
 */
function useSavedValue(load, send, failure) {
  const [value, setValue] = useState(undefined);
  const [error, setError] = useState("");
  const writerRef = useRef(null);
  if (!writerRef.current) {
    writerRef.current = createSetWriter({
      send,
      equals: Object.is,
      initial: undefined,
      onState: (next) => setValue(next),
      onError: () => setError(failure),
    });
  }

  useEffect(() => {
    let cancelled = false;
    load()
      .then((loaded) => {
        if (cancelled) return;
        writerRef.current.adopt(loaded);
        setValue(loaded);
      })
      .catch((caught) => {
        if (!cancelled) setError(errorMessage(caught));
      });
    return () => {
      cancelled = true;
    };
    // Loaded once per mount: the writer, not a reload, keeps it current after.
  }, []);

  const change = useCallback((next) => {
    setError("");
    writerRef.current.set(next);
  }, []);

  return [value, change, error];
}

/** A labelled setting: what it is and does on the left, its control on the right. */
function SettingRow({ title, children, control, htmlFor }) {
  return (
    <div className="stg-row">
      <div className="stg-row-text">
        {htmlFor ? <label htmlFor={htmlFor}>{title}</label> : <strong>{title}</strong>}
        {children}
      </div>
      <div className="stg-row-control">{control}</div>
    </div>
  );
}

function Switch({ id, checked, disabled, onChange, label }) {
  return (
    <input
      id={id}
      className="stg-switch"
      type="checkbox"
      role="switch"
      checked={Boolean(checked)}
      disabled={disabled}
      aria-label={label}
      onChange={(event) => onChange(event.target.checked)}
    />
  );
}

function Group({ title, children }) {
  return (
    <section className="stg-group" aria-label={title}>
      <h4 className="stg-group-title">{title}</h4>
      {children}
    </section>
  );
}

// -- General: web search -----------------------------------------------------

/**
 * The providers the picker offers, in order: [id, label, hint].
 *
 * The ids are the server's (`PROVIDER_INFO` in app/services/search/providers.py).
 * Two of them are easy to confuse and used to be: `searxng` is the copy built
 * into Neo, and `external_searxng` is one you run yourself at an address. The
 * old picker had one "SearXNG" entry that chose the built-in copy while asking
 * for an address only the other one reads, so the address was silently ignored.
 */
export const SEARCH_CHOICES = [
  ["searxng", "SearXNG (built in)", "Runs inside Neo and asks several search sites at once. Nothing to set up."],
  ["duckduckgo", "DuckDuckGo", "Nothing to set up."],
  ["bing_html", "Bing", "Nothing to set up."],
  ["wikipedia", "Wikipedia", "Encyclopedia articles only."],
  ["tavily", "Tavily", "Needs a Tavily API key, which you can add here."],
  ["brave", "Brave Search", "Needs BRAVE_API_KEY set where Neo runs."],
  ["serper", "Serper", "Needs SERPER_API_KEY set where Neo runs."],
  ["external_searxng", "Your own SearXNG", "A SearXNG server you run, by its address."],
  ["disabled", "Off", "Neo will not search the web."],
];

//: Providers whose missing piece can be supplied right here, so they stay
//: choosable even while the server reports them as not set up.
const CONFIGURABLE_HERE = new Set(["tavily", "external_searxng"]);

const MEANWHILE = "Until then Neo asks other search sites.";

/** What is said about the built-in search while it is not there. */
export function builtInSearchHint(entry) {
  if (entry?.setting_up) return `Neo is setting this up, which takes a few minutes. ${MEANWHILE}`;
  if (!entry || entry.available !== false) return "";
  if (entry.problem) return `${entry.problem} Neo tries again at a later start. ${MEANWHILE}`;
  return `This is not set up on this computer. ${MEANWHILE}`;
}

/**
 * The picker's options: the list above, marked with what the server says can
 * be used now, plus any provider the server knows that this list does not.
 *
 * An option is disabled only when nothing on this screen could make it work,
 * so a key-less Brave is shown (and says what it needs) but cannot be chosen,
 * while a key-less Tavily can, because its key field is right below.
 */
export function searchChoices(catalog = []) {
  const byId = new Map(catalog.map((entry) => [entry.id, entry]));
  const known = new Set(SEARCH_CHOICES.map(([id]) => id));
  const rows = SEARCH_CHOICES
    .filter(([id]) => catalog.length === 0 || byId.has(id))
    .map(([id, label, hint]) => {
      const entry = byId.get(id);
      const usable = !entry || entry.available !== false || CONFIGURABLE_HERE.has(id);
      const missing = id === "searxng" ? builtInSearchHint(entry) : "";
      const state = entry?.setting_up ? ", being set up" : usable ? "" : ", not set up";
      return {
        id,
        label: `${label}${state}`,
        hint: missing || hint,
        selectable: usable,
      };
    });
  for (const entry of catalog) {
    if (!known.has(entry.id)) {
      rows.push({
        id: entry.id,
        label: `${entry.label || entry.id}${entry.available === false ? ", not set up" : ""}`,
        hint: "",
        selectable: entry.available !== false,
      });
    }
  }
  return rows;
}

function searchLabel(id) {
  return SEARCH_CHOICES.find(([choice]) => choice === id)?.[1] || id;
}

//: Asked of the provider by Test. Anything with plenty of results everywhere,
//: Wikipedia included, so a pass means the provider works rather than that the
//: query happened to be about something it covers.
const TEST_QUERY = "Python programming language";

function WebSearchSetting({ isGuest }) {
  const [config, setConfig] = useState(null);
  const [catalog, setCatalog] = useState([]);
  //: What the picker shows. Equal to the saved provider except while a choice
  //: is waiting on something typed (Tavily without a key yet) or being saved.
  const [choice, setChoice] = useState("");
  //: Tavily was chosen but there is no key yet, so nothing has been saved.
  const [awaitingKey, setAwaitingKey] = useState(false);
  const [address, setAddress] = useState("");
  const [key, setKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [status, setStatus] = useState(null);
  const [loadError, setLoadError] = useState("");

  //: Writes are serialised on this chain, so replies arrive in the order the
  //: changes were made. Only the newest write repaints; an older one that
  //: fails while a newer one waits leaves the newer one to say how it went.
  const chainRef = useRef(Promise.resolve());
  const sequenceRef = useRef(0);
  //: The configuration the server last acknowledged: the honest thing to show
  //: after a failure, because it is the only state known to be stored.
  const acknowledgedRef = useRef(null);

  const applyConfig = useCallback((next) => {
    acknowledgedRef.current = next;
    setConfig(next);
    setChoice(next.provider);
    setAddress(next.searxng_instance || "");
  }, []);

  const loadCatalog = useCallback(async () => {
    try {
      setCatalog(await api.searchProviders());
    } catch {
      // The picker still works from its own list; it just cannot grey anything out.
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.searchConfig(), api.searchProviders().catch(() => [])])
      .then(([loadedConfig, loadedCatalog]) => {
        if (cancelled) return;
        applyConfig(loadedConfig);
        setCatalog(loadedCatalog);
      })
      .catch((caught) => {
        if (!cancelled) setLoadError(errorMessage(caught));
      });
    return () => {
      cancelled = true;
    };
  }, [applyConfig]);

  const settingUp = catalog.some((entry) => entry.setting_up);
  useEffect(() => {
    if (!settingUp) return undefined;
    const timer = setInterval(loadCatalog, 5000);
    return () => clearInterval(timer);
  }, [settingUp, loadCatalog]);

  function write(patch) {
    const sequence = (sequenceRef.current += 1);
    const newest = () => sequence === sequenceRef.current;
    setSaving(true);
    setStatus(null);
    const run = async () => {
      try {
        const stored = await api.updateSearchConfig(patch);
        acknowledgedRef.current = stored;
        if (!newest()) return;
        applyConfig(stored);
        setAwaitingKey(false);
        setKey("");
        setStatus({
          kind: "ok",
          text: stored.provider === "disabled"
            ? "Saved. Web search is off."
            : `Saved. Neo searches with ${searchLabel(stored.provider)}.`,
        });
        loadCatalog();
      } catch (caught) {
        if (!newest()) return;
        if (acknowledgedRef.current) applyConfig(acknowledgedRef.current);
        setAwaitingKey(false);
        setStatus({ kind: "error", text: errorMessage(caught) });
      } finally {
        if (newest()) setSaving(false);
      }
    };
    chainRef.current = chainRef.current.then(run, run);
  }

  function choose(next) {
    setStatus(null);
    setChoice(next);
    // Tavily with no key saved yet cannot be switched to until one is typed:
    // the server refuses it, and saying so after a round trip is worse than
    // showing the field that fixes it.
    if (next === "tavily" && !config?.tavily_configured) {
      setAwaitingKey(true);
      return;
    }
    setAwaitingKey(false);
    write({ provider: next });
  }

  function saveAddress(event) {
    event.preventDefault();
    write({ provider: "external_searxng", searxng_instance: address.trim() });
  }

  function saveKey(event) {
    event.preventDefault();
    const typed = key.trim();
    if (!typed && !config?.tavily_configured) {
      setStatus({ kind: "error", text: "Enter your Tavily API key first." });
      return;
    }
    // Blank keeps the key already saved: the old form sent an empty string,
    // which the server read as "remove it" and then refused.
    write(typed ? { provider: "tavily", tavily_key: typed } : { provider: "tavily" });
  }

  async function test() {
    setTesting(true);
    setStatus(null);
    try {
      const result = await api.testSearchProvider({ query: TEST_QUERY });
      setStatus(
        result.success
          ? {
            kind: "ok",
            text: `Working. ${searchLabel(result.provider_used)} returned ${result.result_count} `
              + `result${result.result_count === 1 ? "" : "s"} in ${result.latency_ms} ms.`,
          }
          : {
            kind: "error",
            // Named, because the reasons the server gives ("Search returned no
            // results.") do not always say which provider they are about.
            text: `${searchLabel(result.provider_used || config?.provider)} did not pass the test. `
              + (result.error || result.message || "The search returned nothing."),
          },
      );
    } catch (caught) {
      setStatus({ kind: "error", text: errorMessage(caught) });
    } finally {
      setTesting(false);
    }
  }

  const options = searchChoices(catalog);
  const pending = awaitingKey;
  const disabled = config === null || isGuest;
  const hint = options.find((option) => option.id === choice)?.hint || "";

  return (
    <div className="stg-block">
      <SettingRow
        title="Search with"
        htmlFor="stg-search-provider"
        control={(
          <select
            id="stg-search-provider"
            className="stg-select"
            value={choice}
            disabled={disabled}
            onChange={(event) => choose(event.target.value)}
          >
            {config === null ? <option value="">Loading</option> : null}
            {options.map((option) => (
              <option key={option.id} value={option.id} disabled={!option.selectable}>
                {option.label}
              </option>
            ))}
          </select>
        )}
      >
        <p>
          For research and for questions about recent events.
          {hint ? ` ${hint}` : ""}
        </p>
        {isGuest ? (
          <p className="stg-note">Guest sessions use the default provider. Create a profile to choose one.</p>
        ) : null}
      </SettingRow>

      {choice === "external_searxng" && !isGuest ? (
        <form className="stg-inline-form" onSubmit={saveAddress}>
          <label htmlFor="stg-searxng-address">Server address</label>
          <input
            id="stg-searxng-address"
            value={address}
            readOnly={saving}
            onChange={(event) => setAddress(event.target.value)}
            placeholder="http://localhost:8080"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
          />
          <button
            type="submit"
            className="neo-button"
            disabled={saving || !address.trim()
              || (address.trim() === (config?.searxng_instance || "") && !pending)}
          >
            Save
          </button>
        </form>
      ) : null}

      {choice === "tavily" && !isGuest ? (
        <form className="stg-inline-form" onSubmit={saveKey}>
          <label htmlFor="stg-tavily-key">Tavily API key</label>
          <input
            id="stg-tavily-key"
            type="password"
            value={key}
            readOnly={saving}
            onChange={(event) => setKey(event.target.value)}
            placeholder={config?.tavily_configured ? "Saved. Leave blank to keep it." : "tvly-..."}
            autoComplete="off"
            spellCheck={false}
          />
          <button
            type="submit"
            className="neo-button"
            disabled={saving || (!key.trim() && !pending)}
          >
            Save
          </button>
        </form>
      ) : null}

      {pending ? (
        <p className="stg-note">Not switched yet. Neo keeps using {searchLabel(config.provider)} until you save.</p>
      ) : null}

      <div className="stg-actions">
        <button
          type="button"
          className="neo-button"
          onClick={test}
          disabled={disabled || saving || testing || pending || config?.provider === "disabled"}
        >
          {testing ? "Testing…" : "Test search"}
        </button>
        <span className="stg-saving" role="status">{saving ? "Saving…" : ""}</span>
      </div>

      {loadError ? <p className="neo-error" role="alert">{loadError}</p> : null}
      {status ? (
        <p className={status.kind === "error" ? "neo-error" : "settings-status"} role={status.kind === "error" ? "alert" : "status"}>
          {status.text}
        </p>
      ) : null}
    </div>
  );
}

/** The choices for "Your country": by the computer's clock, not at all, or one of them all. */
export function countryChoices({ countries = [], home_country_here: here } = {}) {
  const named = countries.find(({ code }) => code === here)?.name;
  return [
    { code: "", name: named ? `Automatic (${named})` : "Automatic" },
    { code: "none", name: "Do not use my country" },
    ...countries,
  ];
}

/** Whose laws, prices and phone numbers an answer is about. */
function CountrySetting({ isGuest }) {
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const [config, setConfig] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    api.searchConfig(timezone)
      .then((loaded) => { if (!cancelled) setConfig(loaded); })
      .catch((caught) => { if (!cancelled) setError(errorMessage(caught)); });
    return () => { cancelled = true; };
  }, [timezone]);

  async function choose(code) {
    setSaving(true);
    setError("");
    try {
      setConfig(await api.updateSearchConfig({ home_country: code, timezone }));
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="stg-block">
      <SettingRow
        title="Your country"
        htmlFor="stg-home-country"
        control={(
          <select
            id="stg-home-country"
            className="stg-select"
            value={config?.home_country ?? ""}
            disabled={config === null || saving || isGuest}
            onChange={(event) => choose(event.target.value)}
          >
            {countryChoices(config ?? undefined).map(({ code, name }) => <option key={code} value={code}>{name}</option>)}
          </select>
        )}
      >
        <p>
          For answers that depend on where you live, such as laws, prices and emergency numbers. The
          search sites and the AI then get its name. Automatic goes by this computer's clock.
        </p>
      </SettingRow>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
    </div>
  );
}

// -- General: notifications --------------------------------------------------

function notificationPermission() {
  if (typeof Notification === "undefined") return "unsupported";
  return Notification.permission;
}

function storeNotify(on) {
  try {
    window.localStorage.setItem(NOTIFY_STORAGE_KEY, on ? "1" : "0");
  } catch {
    // A browser refusing storage still gets the in-app messages.
  }
}

/**
 * The switch for system notifications: background chats and calendar reminders.
 *
 * It shows on only when Neo would actually notify, which takes two things: the
 * preference here, and the browser's permission. A permission revoked in the
 * browser after the switch was turned on used to leave it showing on while
 * nothing arrived.
 */
function NotificationsSetting() {
  const [wanted, setWanted] = useState(() => notificationsEnabled());
  const [permission, setPermission] = useState(() => notificationPermission());
  const [error, setError] = useState("");

  async function toggle(next) {
    setError("");
    if (!next) {
      storeNotify(false);
      setWanted(false);
      return;
    }
    if (permission === "unsupported") return;
    // Asked here, from a real click, and nowhere else. Browsers ignore a request
    // that does not follow a user gesture, and once someone has refused, the
    // prompt can never be shown again.
    const answer = permission === "granted"
      ? "granted"
      : await Promise.resolve(Notification.requestPermission()).catch(() => "denied");
    setPermission(answer);
    if (answer !== "granted") {
      setError(
        "Your browser is blocking notifications for Neo. Allow them in the browser's site "
          + "settings. Neo cannot ask again once they have been blocked.",
      );
      return;
    }
    storeNotify(true);
    setWanted(true);
  }

  const on = wanted && permission === "granted";

  return (
    <div className="stg-block">
      <SettingRow
        title="Desktop notifications"
        htmlFor="stg-notify"
        control={(
          <Switch
            id="stg-notify"
            checked={on}
            disabled={permission === "unsupported"}
            onChange={toggle}
          />
        )}
      >
        <p>
          When Neo is done or needs your yes while you are elsewhere, or a calendar reminder is
          due. Neo also tells you inside the app.
        </p>
        {permission === "unsupported" ? (
          <p className="stg-note">This browser cannot show desktop notifications.</p>
        ) : null}
        {wanted && permission === "denied" && !error ? (
          <p className="stg-note">
            Your browser is blocking notifications for Neo. Allow them in its site settings.
          </p>
        ) : null}
      </SettingRow>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
    </div>
  );
}

function SoundSetting() {
  const [on, setOn] = useState(() => soundWanted());
  function toggle(next) {
    try {
      window.localStorage.setItem(SOUND_STORAGE_KEY, next ? "1" : "0");
    } catch {
      return;
    }
    setOn(next);
    if (next) playChime();
  }
  const [rings, setRings] = useState(() => ringWanted());
  function toggleRing(next) {
    try {
      window.localStorage.setItem(RING_STORAGE_KEY, next ? "1" : "0");
    } catch {
      return;
    }
    setRings(next);
    if (next) ring();
  }
  return (
    <div className="stg-block">
      <SettingRow
        title="Sound"
        htmlFor="stg-sound"
        control={<Switch id="stg-sound" checked={on} onChange={toggle} />}
      >
        <p>A short, soft sound when Neo is done or needs your yes while you are elsewhere.</p>
      </SettingRow>
      <SettingRow
        title="Ring for reminders"
        htmlFor="stg-ring"
        control={<Switch id="stg-ring" checked={rings} onChange={toggleRing} />}
      >
        <p>Reminders ring twice. Timers and alarms ring until you stop them, for two minutes at most.</p>
      </SettingRow>
    </div>
  );
}

// -- General: performance ----------------------------------------------------

const PERFORMANCE_CHOICES = [
  { id: "auto", label: "Auto" },
  { id: "light", label: "Light" },
  { id: "full", label: "Full" },
];

const tierName = (tier) => (tier === "light" ? "Light" : "Full");

function rate(value) {
  return Number.isFinite(value) ? Math.round(value) : null;
}

/** What the model's tier rests on, in a sentence. Exported for tests. */
export function modelTierText(inference) {
  if (!inference) return "";
  const model = inference.model ? modelTitle(inference.model) : "the chat model";
  const name = tierName(inference.tier);
  const reading = rate(inference.cold_prefill_tps);
  const writing = rate(inference.decode_tps);
  const measured = reading !== null && writing !== null
    ? ` It reads about ${reading} and writes about ${writing} tokens a second here.`
    : "";
  switch (inference.reason) {
    case "chosen":
      return `Model: ${name}, as chosen.`;
    case "no_model":
      return "Model: no chat model is set up yet.";
    case "remote_provider":
      return `Model: Full. ${model} runs on its provider's servers, not on this computer.`;
    case "measured_slow":
      return `Model: Light, measured.${measured}`;
    case "measured_fast":
      return `Model: Full, measured.${measured}`;
    case "cpu_engine":
      return `Model: Light. ${model} runs on this computer's processor. Neo measures it as you chat.`;
    case "hybrid_engine":
      return `Model: Light. ${model} runs partly on this computer's processor. Neo measures it as you chat.`;
    case "gpu_engine":
      return `Model: Full. ${model} runs on the graphics processor.`;
    default:
      return `Model: ${name}. Neo has not measured ${model} yet.`;
  }
}

const RENDER_REASONS = {
  chosen: "as chosen",
  reduced_motion: "your system asks for reduced motion",
  reduced_transparency: "your system asks for reduced transparency",
  slow_frames: "the moving background could not keep up on this device",
  few_threads: "this device has few processor threads",
  default: "",
};

/** What the drawing tier rests on, in a sentence. Exported for tests. */
export function renderTierText(render) {
  if (!render) return "";
  const why = RENDER_REASONS[render.reason] || "";
  return `Drawing: ${tierName(render.tier)}${why ? `, ${why}` : ""}.`;
}

/**
 * Auto, Light or Full for both the model and the drawing.
 *
 * Light keeps everything Neo does; it changes how Neo spends a modest
 * computer: the model gets the machine first, background work waits, Research
 * starts in Quick, and the background holds still. Auto decides each half on
 * its own, from measurements, and the status lines say what it decided.
 */
function PerformanceSetting() {
  const [inference, setInference] = useState(null);
  const [render, setRender] = useState(() => renderStatus());
  const [mode, setMode, error] = useSavedValue(
    () => api.performance().then((state) => {
      setInference(state.inference || null);
      return state.mode;
    }),
    (next) => api.updatePerformance(next).then((state) => {
      setPerformanceMode(state.mode);
      setInference(state.inference || null);
      setRender(renderStatus());
      return state.mode;
    }),
    "Could not save that. It is back to the last saved choice.",
  );

  useEffect(() => subscribeRenderTier(() => setRender(renderStatus())), []);

  return (
    <>
      <SettingRow
        title="Performance"
        htmlFor="stg-performance"
        control={(
          <select
            id="stg-performance"
            className="stg-select stg-select-narrow"
            value={mode ?? ""}
            disabled={mode === undefined}
            onChange={(event) => setMode(event.target.value)}
          >
            {mode === undefined ? <option value="">Loading</option> : null}
            {PERFORMANCE_CHOICES.map((choice) => (
              <option key={choice.id} value={choice.id}>{choice.label}</option>
            ))}
          </select>
        )}
      >
        <p>
          Auto measures this computer and decides for you. Light keeps a modest one quick: the AI
          goes first, other work waits for a quiet moment, and the scene holds still. Nothing is
          turned off.
        </p>
        {inference ? <p className="stg-note">{modelTierText(inference)}</p> : null}
        <p className="stg-note">{renderTierText(render)}</p>
      </SettingRow>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
    </>
  );
}

const loadAwake = () => api.chatConfig().then((config) => config.stay_awake ?? null);
const sendAwake = (value) => api.updateChatConfig({ stay_awake: value })
  .then((config) => config.stay_awake);

function StayAwakeSetting() {
  const [on, setOn, error] = useSavedValue(
    loadAwake,
    sendAwake,
    "Could not save that. It is back to how it was last saved.",
  );
  return (
    <>
      <SettingRow
        title="Stay awake while working"
        htmlFor="stg-awake"
        control={<Switch id="stg-awake" checked={Boolean(on)} disabled={typeof on !== "boolean"} onChange={setOn} />}
      >
        <p>
          The computer does not fall asleep by itself while Neo is in the middle of something. The
          screen may still go dark, and closing a laptop still puts it to sleep.
        </p>
        {on === null ? <p className="stg-note">Neo cannot do this on this computer.</p> : null}
      </SettingRow>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
    </>
  );
}

const loadLooks = () => api.newVersion();
const sendLooks = (said) => api.lookForNewVersions(Boolean(said.looks));

function NewVersionSetting() {
  const [said, setSaid, error] = useSavedValue(
    loadLooks,
    sendLooks,
    "Could not save that. It is back to how it was last saved.",
  );
  return (
    <>
      <SettingRow
        title="Look for new versions"
        htmlFor="stg-versions"
        control={(
          <Switch id="stg-versions" checked={Boolean(said?.looks)} disabled={!said}
            onChange={(looks) => setSaid({ ...said, looks })} />
        )}
      >
        <p>
          Once a day Neo asks GitHub whether a newer version is out. That sends nothing about you,
          and Neo never installs anything by itself.
        </p>
        {said ? (
          <p className="stg-note">
            You have Neo {said.version}.{said.newer ? ` Neo ${said.newer.version} is out.` : ""}
          </p>
        ) : null}
      </SettingRow>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
    </>
  );
}

function GeneralSection({ profile, onChatsChanged }) {
  return (
    <>
      <Group title="Web search">
        <WebSearchSetting isGuest={Boolean(profile?.is_guest)} />
        <CountrySetting isGuest={Boolean(profile?.is_guest)} />
      </Group>
      <Group title="Notifications">
        <NotificationsSetting />
        <SoundSetting />
      </Group>
      <Group title="Chats from elsewhere">
        <OldChats onChatsChanged={onChatsChanged} />
      </Group>
      <Group title="This computer">
        <PerformanceSetting />
        <StayAwakeSetting />
        <NewVersionSetting />
        <QuitNeo />
      </Group>
    </>
  );
}

// -- Advanced ----------------------------------------------------------------

const CONCURRENCY_CHOICES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];

const loadConcurrency = () => api.chatConfig().then((config) => Number(config.max_concurrent_turns) || 3);
const sendConcurrency = (value) => api.updateChatConfig({ max_concurrent_turns: value })
  .then((config) => Number(config.max_concurrent_turns));

function ConcurrencySetting() {
  const [limit, setLimit, error] = useSavedValue(
    loadConcurrency,
    sendConcurrency,
    "Could not save that. It is back to the last saved number.",
  );
  return (
    <>
      <SettingRow
        title="Replies at the same time"
        htmlFor="stg-concurrency"
        control={(
          <select
            id="stg-concurrency"
            className="stg-select stg-select-narrow"
            value={limit ?? ""}
            disabled={limit === undefined}
            onChange={(event) => setLimit(Number(event.target.value))}
          >
            {limit === undefined ? <option value="">Loading</option> : null}
            {CONCURRENCY_CHOICES.map((value) => (
              <option key={value} value={value}>{value}</option>
            ))}
          </select>
        )}
      >
        <p>
          How many chats may be answered at once. The rest wait their turn and say so in the
          side menu. Neo usually talks to one model server, so a higher number makes more replies
          arrive slowly together, not sooner.
        </p>
      </SettingRow>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
    </>
  );
}

const loadDuplicates = () => api.galleryConfig().then((config) => Boolean(config.allow_duplicates));
const sendDuplicates = (value) => api.updateGalleryConfig({ allow_duplicates: value })
  .then((config) => Boolean(config.allow_duplicates));

function GalleryDuplicatesSetting() {
  const [allowed, setAllowed, error] = useSavedValue(
    loadDuplicates,
    sendDuplicates,
    "Could not save that. It is back to how it was last saved.",
  );
  return (
    <>
      <SettingRow
        title="Keep the same image twice"
        htmlFor="stg-duplicates"
        control={(
          <Switch
            id="stg-duplicates"
            checked={allowed}
            disabled={allowed === undefined}
            onChange={setAllowed}
          />
        )}
      >
        <p>
          Off, adding a picture the gallery already has keeps the one entry. On, every upload
          becomes its own image, so the same file can appear more than once.
        </p>
      </SettingRow>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
    </>
  );
}

function AdvancedSection({ onOpenPage }) {
  return (
    <>
      <Group title="Chats">
        <ConcurrencySetting />
      </Group>
      <Group title="Gallery">
        <GalleryDuplicatesSetting />
      </Group>
      {ADVANCED_PAGES.map((group) => (
        <Group title={group.title} key={group.title}>
          <div className="set-detail-list">
            {group.pages.map(([id, title, description, preload]) => (
              <button
                className="set-row"
                type="button"
                key={id}
                onClick={() => onOpenPage(id)}
                data-preload={preload || undefined}
              >
                <span className="set-row-text">
                  <strong>{title}</strong>
                  <small>{description}</small>
                </span>
                <span className="set-row-arrow"><WorkspaceIcon name="next" /></span>
              </button>
            ))}
          </div>
        </Group>
      ))}
    </>
  );
}

// -- The window --------------------------------------------------------------

/**
 * @param section            which section is showing (one of SETTINGS_SECTION_IDS)
 * @param onSectionChange    called with the id of a section the person chose
 * @param onOpenPage         called with an ADVANCED_PAGES id to hand off to
 * @param integrationReturn  how the last connected-account sign-in ended, if
 *                           Settings was opened because one just did
 */
export default function SettingsDialog({
  section,
  onSectionChange,
  onClose,
  onOpenPage,
  profile,
  onProfileUpdated,
  theme,
  onThemeChange,
  background,
  intensity,
  onBackgroundChange,
  onIntensityChange,
  hiddenSystemItems,
  onHiddenSystemItemsChange,
  voiceStatus,
  onVoiceStatusChange,
  keyboardPlatform,
  onKeyboardConfigChange,
  onEnginesChanged,
  onChatsChanged,
  integrationReturn = null,
}) {
  const activeId = settingsSectionOf(section);
  const active = SETTINGS_SECTIONS.find((entry) => entry.id === activeId);
  const paneRef = useRef(null);

  // A new section starts at its top, not wherever the last one was scrolled to.
  useEffect(() => {
    if (paneRef.current) paneRef.current.scrollTop = 0;
  }, [activeId]);

  const preload = (entry) => {
    for (const panel of entry.preload) panel.preload?.().catch(() => {});
  };

  let body = null;
  if (activeId === "general") {
    body = <GeneralSection profile={profile} onChatsChanged={onChatsChanged} />;
  } else if (activeId === "ai") {
    body = <AiPrivacySettings onSectionChange={onSectionChange} onOpenPage={onOpenPage} />;
  } else if (activeId === "account") {
    body = <AccountSettings profile={profile} onProfileUpdated={onProfileUpdated} />;
  } else if (activeId === "appearance") {
    body = (
      <>
        <Group title="Theme">
          <AppearanceSettings theme={theme} onThemeChange={onThemeChange} />
        </Group>
        <Group title="Scene">
          <BackgroundSettings
            theme={theme}
            background={background}
            intensity={intensity}
            onBackgroundChange={onBackgroundChange}
            onIntensityChange={onIntensityChange}
          />
        </Group>
        <Group title="Side menu">
          <SidebarItemsSettings
            hidden={hiddenSystemItems}
            onHiddenChange={onHiddenSystemItemsChange}
          />
        </Group>
      </>
    );
  } else if (activeId === "voice") {
    body = <VoiceSettings status={voiceStatus} onStatusChange={onVoiceStatusChange} />;
  } else if (activeId === "accounts") {
    body = <Integrations returned={integrationReturn} />;
  } else if (activeId === "engines") {
    body = <ExternalAgents onChanged={onEnginesChanged} />;
  } else if (activeId === "computer") {
    body = <><DeskSettings /><ComputerSettings /></>;
  } else if (activeId === "keyboard") {
    body = <KeyboardSettings platform={keyboardPlatform} onConfigChange={onKeyboardConfigChange} />;
  } else if (activeId === "advanced") {
    body = <AdvancedSection onOpenPage={onOpenPage} />;
  }

  return (
    <Modal title="Settings" onClose={onClose} className="settings-dialog">
      <div className="set-shell">
        <nav className="set-nav" aria-label="Settings sections">
          {SETTINGS_SECTIONS.map((entry) => (
            <button
              className={`set-nav-item${entry.id === activeId ? " is-active" : ""}${entry.id === "advanced" ? " is-advanced" : ""}`}
              type="button"
              key={entry.id}
              aria-current={entry.id === activeId ? "page" : undefined}
              onClick={() => onSectionChange(entry.id)}
              onPointerEnter={() => preload(entry)}
              onFocus={() => preload(entry)}
            >
              <WorkspaceIcon name={entry.icon} />
              <span>{entry.title}</span>
            </button>
          ))}
        </nav>
        <div className="set-detail" ref={paneRef}>
          <header className={`set-detail-head${active.description ? "" : " is-bare"}`}>
            <h3>{active.title}</h3>
            {active.description ? <p>{active.description}</p> : null}
          </header>
          {/* Keyed by section so each one mounts fresh: a panel's loading state
              and its in-flight edits belong to the visit that started them. */}
          <div className="stg-body" key={activeId}>
            {body}
          </div>
        </div>
      </div>
    </Modal>
  );
}
