import { memo, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";

import { api, pageOf, whenAnotherProfile } from "./api.js";
import { COPY_FAILED_MESSAGE, copyText as copyToClipboard } from "./clipboard.js";
import { useStableActions } from "./useStableActions.js";
import { createRequestId, createSendGuard } from "./sendGuard.js";
import { MemoryAsk } from "./MemoryAsk.jsx";
import { documentsLine, fileLink, fileState, sentFiles, unreadLine } from "./documents.js";
import { MemoryNote } from "./MemoryNote.jsx";
import ChatLines from "./ChatLines.jsx";
import { FolderChoice, WorkLeft, useFolderCopy } from "./FolderCopy.jsx";
import { MemoryQuestion, MemoryUsed } from "./MemoryUse.jsx";
import { OPEN_MEMORY } from "./memoryStatus.js";
import { MessageActionsMenu } from "./MessageActionsMenu.jsx";
import { printAnswer } from "./printAnswer.js";
import { ContextWindowIndicator } from "./ContextWindowIndicator.jsx";
import AgentTurn, { TERMINAL, executorFacts, senderName } from "./AgentTurn.jsx";
import { IDLE, isTurn, useChatStreams } from "./chatStream.js";
import { setGenerating, setPerformanceMode } from "./performance.js";
import BackgroundTurnToast, { isFresh, shouldNotify } from "./BackgroundTurnToast.jsx";
import NewVersion from "./NewVersion.jsx";
import { isPicture } from "./pictures.js";
import { FOR_A_TEXT, SMALL, heldByDesk, chipsAfterCall, openOutside, putAway, selectionFile } from "./smallWindow.js";
import { SmallWindowBar, useSmallWindow } from "./SmallWindow.jsx";
import FasterOffer from "./FasterOffer.jsx";
import { summary as runningSummary, useRunning } from "./running.js";
import TellMeWhenDone from "./TellMeWhenDone.jsx";
import { useFileDrop } from "./useFileDrop.js";
import { MobileNavBar, shellTitle, useNarrowShell, useNavDrawer, usePageBeside } from "./MobileShell.jsx";
import { registerModal } from "./modalStack.js";
import PagePreview from "./PagePreview.jsx";
import { useDialogFocus } from "./dialogFocus.js";
import { visibleSystemNav } from "./systemNav.js";
import { replaceRange } from "./voice/insertion.js";
import { useDictation } from "./voice/useDictation.js";
import { useTalk } from "./voice/useTalk.js";
import ChatBackground from "./ChatBackground.jsx";
import SceneSwitch from "./SceneSwitch.jsx";
import { pulseField } from "./fieldPulse.js";
import { DEFAULT_THEME_ID, applyTheme } from "./themes.js";
import {
  DEFAULT_BACKGROUND_ID,
  DEFAULT_INTENSITY_ID,
  applyBackground,
} from "./backgrounds/index.js";
import { COMMANDS } from "./keys/commands.js";
import { detectPlatform } from "./keys/engine.js";
import { buildKeymap } from "./keys/keymap.js";
import { useCommandHandlers, useKeyboardEngine, useScopes } from "./keys/useCommands.js";
import WorkspaceIcon from "./WorkspaceIcon.jsx";
import CalendarProposalCard from "./CalendarProposalCard.jsx";
import OwnListCard from "./OwnListCard.jsx";
import WaitingMessages from "./WaitingMessages.jsx";
import { firstBlank, matching } from "./savedPrompts.js";
import PromptChoices from "./PromptChoices.jsx";
import ReadAloud from "./ReadAloud.jsx";
import { BETWEEN, canReadAloud, expectAnswer, readAlong, readLines, stopReading, tidy, useReading } from "./readAloud.js";
import ReminderToast from "./ReminderToast.jsx";
import GalleryImages from "./GalleryImages.jsx";
import ImageLightbox from "./ImageLightbox.jsx";
import ProfilePicker from "./ProfilePicker.jsx";
import NeoLogo from "./NeoLogo.jsx";
import {
  agentArrivalKey,
  arrivalKeyFor,
  createArrivals,
  formatDuration,
  formatMessageTime,
  formatOutputTokens,
  formatResponseKind,
  modelTitle,
  clearMessageHtmlCache,
  parseNeoTimestamp,
  renderMessageHtml,
  renderStreamingHtml,
  replyArrivalKey,
  resolveContextWindow,
  splitGeneratedText,
  sumTotalTokens,
} from "./chatPresentation.js";

import { lazyPanel } from "./lazyPanel.jsx";
import { modelInstall, useModelInstall } from "./modelInstall.js";
import { pageAddress, pageAt } from "./pageAddress.js";
import { usePanelPreloading } from "./panelPreload.js";
import { createKeyedWriter } from "./setWriter.js";
import { SIDEBAR_FIELDS, patchSidebarChat, shouldCommitLoad } from "./chatView.js";
import { chatStatusKey, createStatusFor } from "./chatStatus.js";
import { effortTooltip, modelAlwaysReasons } from "./chatEffort.js";
import { useLocalAi } from "./useLocalAi.js";

const CommandPalette = lazyPanel(() => import("./CommandPalette.jsx"));
//: Settings is one window; the screens it shows are lazy panels of its own
//: (see SettingsDialog.jsx), fetched when their section is pointed at.
const SettingsDialog = lazyPanel(() => import("./SettingsDialog.jsx"));
const OpenFolderDialog = lazyPanel(() => import("./OpenFolderDialog.jsx"));
const ChatToolsPanel = lazyPanel(() => import("./ChatToolsPanel.jsx"));
const UsagePanel = lazyPanel(() => import("./UsagePanel.jsx"));
const SkillsPanel = lazyPanel(() => import("./SkillsPanel.jsx"));
const Running = lazyPanel(() => import("./Running.jsx"));
const SavedPrompts = lazyPanel(() => import("./SavedPrompts.jsx"));
const SideQuestion = lazyPanel(() => import("./SideQuestion.jsx"), null);
const CompareModels = lazyPanel(() => import("./CompareModels.jsx"));
const LocalModels = lazyPanel(() => import("./LocalModels.jsx"));
const LocalLibrary = lazyPanel(() => import("./LocalLibrary.jsx"));
const ModelSwitch = lazyPanel(() => import("./ModelSwitch.jsx"), null);
const FeatureNotice = lazyPanel(() => import("./FeatureNotice.jsx"), null);
const EngineSettings = lazyPanel(() => import("./EngineSettings.jsx"));
const LocalSetup = lazyPanel(() => import("./LocalSetup.jsx"));
const LocalAiCard = lazyPanel(() => import("./LocalAiCard.jsx"));
const Notes = lazyPanel(() => import("./Notes.jsx"));
const Projects = lazyPanel(() => import("./Projects.jsx"));
const Research = lazyPanel(() => import("./Research.jsx"));
const Tasks = lazyPanel(() => import("./Tasks.jsx"));
const Calendar = lazyPanel(() => import("./Calendar.jsx"));
const Workflows = lazyPanel(() => import("./Workflows.jsx"));
const Files = lazyPanel(() => import("./Files.jsx"));
const Gallery = lazyPanel(() => import("./Gallery.jsx"));
const Repos = lazyPanel(() => import("./Repos.jsx"));
const RulesProfiles = lazyPanel(() => import("./RulesProfiles.jsx"));
const AgentSettings = lazyPanel(() => import("./AgentSettings.jsx"));
const Bundles = lazyPanel(() => import("./Bundles.jsx"));
const GitHub = lazyPanel(() => import("./GitHub.jsx"));
const ContextMemory = lazyPanel(() => import("./ContextMemory.jsx"));
const CommandSandbox = lazyPanel(() => import("./CommandSandbox.jsx"));
const LspPanel = lazyPanel(() => import("./LspPanel.jsx"));
const WebSearch = lazyPanel(() => import("./WebSearch.jsx"));
const MemoryRetrieval = lazyPanel(() => import("./MemoryRetrieval.jsx"));
const ProviderRuntime = lazyPanel(() => import("./ProviderRuntime.jsx"));
const EvaluationHarness = lazyPanel(() => import("./EvaluationHarness.jsx"));
const WorkspaceOrchestration = lazyPanel(() => import("./WorkspaceOrchestration.jsx"));
const Continuity = lazyPanel(() => import("./Continuity.jsx"));
const MemoryDialog = lazyPanel(() => import("./MemoryDialog.jsx"));

//: Panels by the name their triggers carry in `data-preload` (panelPreload.js).
//: A trigger is any control that opens the panel: a sidebar destination, a
//: settings row, a composer action. The names of the sidebar's destinations
//: are the system-nav ids, which is also how the background list is chosen.
const PANEL_PRELOADS = {
  memory: MemoryDialog,
  research: Research,
  notes: Notes,
  calendar: Calendar,
  workflows: Workflows,
  gallery: Gallery,
  localModels: LocalModels,
  compareModels: CompareModels,
  projects: Projects,
  tasks: Tasks,
  files: Files,
  repos: Repos,
  commandPalette: CommandPalette,
  settings: SettingsDialog,
  openFolder: OpenFolderDialog,
  chatTools: ChatToolsPanel,
  skills: SkillsPanel,
  prompts: SavedPrompts,
  running: Running,
  aside: SideQuestion,
  usage: UsagePanel,
  rules: RulesProfiles,
  agents: AgentSettings,
  bundles: Bundles,
  github: GitHub,
  contextMemory: ContextMemory,
  memoryRetrieval: MemoryRetrieval,
  commandSandbox: CommandSandbox,
  engine: EngineSettings,
  lsp: LspPanel,
  reliableWebSearch: WebSearch,
  providerRuntime: ProviderRuntime,
  evaluationHarness: EvaluationHarness,
  workspaceOrchestration: WorkspaceOrchestration,
  continuity: Continuity,
};

// The guard key for a send that is creating its chat as it goes: there is no id
// to key by yet, and two such sends are the double-click the guard exists for.
const NEW_CHAT_GUARD_KEY = "new-chat";
//: The view's target while a new chat is being made: equal to no chat id, so
//: no load can put an old chat back on screen before the new one lands.
const NEW_CHAT_TARGET = Symbol("new chat");

const EMPTY_SIDEBAR = { projects: [], chats: [] };
const NOTHING_AHEAD = { chatId: null, messages: [], held: null, usedUp: null };

function errorMessage(error) {
  if (!error) {
    return "";
  }
  return error.message || String(error);
}

function browserChatContext() {
  let timezone = null;
  try {
    timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    timezone = null;
  }
  return {
    timezone,
    locale: navigator.language || null,
  };
}

function parseQueryId(params, key) {
  const value = params.get(key);
  if (!value) {
    return null;
  }
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
}

const BEGUN_KEY = "neo-chat-begun";

/** Whether the chat that opens first, by its address or as the last one, had messages in it. */
export function opensABegunChat() {
  try {
    if (SMALL || window.location.search) return false;
    const link = parsePermalink();
    const first = link?.type === "chat" || link?.type === "projectChat"
      ? String(link.id) : window.localStorage.getItem("neo-active-chat-id");
    return Boolean(first) && window.localStorage.getItem(BEGUN_KEY) === first;
  } catch {
    return false;
  }
}

function parsePermalink(pathname = window.location.pathname) {
  const projectChatMatch = pathname.match(/^\/projects\/(\d+)\/chat\/(\d+)\/?$/);
  if (projectChatMatch) {
    return {
      type: "projectChat",
      projectId: Number(projectChatMatch[1]),
      id: Number(projectChatMatch[2]),
    };
  }
  const chatMatch = pathname.match(/^\/chats\/(\d+)\/?$/);
  if (chatMatch) {
    return { type: "chat", id: Number(chatMatch[1]) };
  }
  const projectMatch = pathname.match(/^\/projects\/([^/]+)\/?$/);
  if (projectMatch) {
    return { type: "project", id: decodeURIComponent(projectMatch[1]) };
  }
  if (/^\/projects\/?$/.test(pathname)) {
    return { type: "projects", id: null };
  }
  const page = pageAt(pathname);
  return page ? { type: "page", id: page } : null;
}

function updatePermalink(path, { replace = false } = {}) {
  // A browser lets a page close its own window only while it has nowhere to go back to.
  const method = replace || SMALL ? "replaceState" : "pushState";
  if (`${window.location.pathname}${window.location.search}` !== path) {
    window.history[method]({}, "", path);
  }
}

function chatPermalink(chatId, projectId = null) {
  return projectId ? `/projects/${encodeURIComponent(projectId)}/chat/${chatId}` : `/chats/${chatId}`;
}

function projectPermalink(projectId) {
  return projectId ? `/projects/${encodeURIComponent(projectId)}` : "/projects";
}

function handlePermalinkClick(event, open) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
    return;
  }
  event.preventDefault();
  open();
}

function findChatInSidebar(sidebar, chatId) {
  for (const chat of sidebar.chats) {
    if (chat.id === chatId) {
      return chat;
    }
  }
  for (const project of sidebar.projects) {
    for (const chat of project.chats) {
      if (chat.id === chatId) {
        return chat;
      }
    }
  }
  return null;
}

function findProjectInSidebar(sidebar, projectId) {
  return sidebar.projects.find((project) => project.id === projectId) ?? null;
}

function clearSidebarQueryActions() {
  if (!window.location.search) {
    return;
  }
  window.history.replaceState({}, "", window.location.pathname);
}

function FolderIcon() {
  return (
    <svg className="project-folder-icon" viewBox="0 0 24 24" aria-hidden="true">
      <path
        d="M3 8a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.9"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M3 8h18v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.9"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function NavIcon({ name }) {
  const paths = {
    chat: ["M4 5h16v11H8l-4 4V5Z"],
    memory: ["M4 6c0-1.66 3.58-3 8-3s8 1.34 8 3", "M4 6v6c0 1.66 3.58 3 8 3s8-1.34 8-3V6", "M4 12v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6"],
    research: ["M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z", "m21 21-4.3-4.3"],
    notes: ["M5 3h14v18H5z", "M8 8h8", "M8 12h8", "M8 16h5"],
    projects: ["M3 8a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2", "M3 8h18v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"],
    tasks: ["M5 4h14v16H5z", "m8 12 2 2 5-5"],
    calendar: ["M5 4h14v16H5z", "M5 9h14", "M8 2v4", "M16 2v4"],
    workflows: ["M4 4h6v5H4z", "M14 15h6v5h-6z", "M7 9v5a3 3 0 0 0 3 3h4"],
    files: ["M6 2h8l4 4v16H6z", "M14 2v5h5"],
    link: ["M10 14a4 4 0 0 0 5.7 0l3-3A4 4 0 0 0 13 5.3l-1 1", "M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"],
    repos: ["M4 4h6l2 3h8v13H4z", "M8 12h8", "M8 16h5"],
    gallery: ["M4 5h16v14H4z", "m4 16 5-5 4 4 3-3 4 4", "M15.5 9h.01"],
    localModels: ["M5 5h14v10H5z", "M3 19h18"],
    compareModels: ["M4 5h6v14H4z", "M14 5h6v14h-6z"],
    settings: ["M4 7h9", "M19 7h1", "M4 17h1", "M11 17h9", "M16 4.8v4.4", "M8 14.8v4.4"],
    plus: ["M12 5v14", "M5 12h14"],
    close: ["m6 6 12 12", "M18 6 6 18"],
    shut: ["M4 5h16v14H4z", "M9.5 5v14"],
    caret: ["m9 6 6 6-6 6"],
    copy: ["M9 9h11v11H9z", "M15 9V4H4v11h5"],
  };
  return (
    <svg className="system-nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {(paths[name] || paths.chat).map((path) => <path d={path} key={path} />)}
    </svg>
  );
}

/**
 * Labelled form control used across the settings dialogs. It was referenced in
 * several dialogs but never defined, which made LLM Providers and Web Search
 * throw `Field is not defined` and blank the whole app.
 */
function Field({ label, hint, children }) {
  return (
    <label className="neo-field">
      <span className="neo-field-label">{label}</span>
      {children}
      {hint ? <small className="neo-field-hint">{hint}</small> : null}
    </label>
  );
}

function NeoButton({ children, className = "", type = "button", ...props }) {
  return (
    <button type={type} className={`neo-button ${className}`.trim()} {...props}>
      {children}
    </button>
  );
}

/**
 * Escape closes any dialog -- see modalStack.js for how that is routed when dialogs
 * stack. The corner "\u00d7" used to be the only way out, which reads as a trap in the
 * taller dialogs where it scrolls away; `backLabel` adds a second, spelled-out exit
 * next to the title for the ones you can get deep inside.
 *
 * `onBack` is for a dialog with steps inside it: the labelled exit returns to the
 * previous step while the corner "\u00d7" and Escape still leave altogether, which
 * is what both of those mean everywhere else. Without it the labelled exit closes,
 * as it always did.
 */
export function Modal({
  title,
  children,
  onClose,
  wide = false,
  className = "",
  backLabel = "",
  onBack = null,
}) {
  // Held in a ref so an inline onClose does not re-register the dialog on every
  // render, which would shuffle it back to the top of the stack.
  const closeRef = useRef(onClose);

  useEffect(() => {
    closeRef.current = onClose;
  }, [onClose]);

  useEffect(() => registerModal(() => closeRef.current?.()), []);
  const dialogRef = useDialogFocus();

  const dialog = (
    <div className="modal-backdrop" role="presentation">
      <section
        ref={dialogRef}
        tabIndex={-1}
        className={`neo-dialog ${wide ? "neo-dialog-wide" : ""} ${className}`.trim()}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="dialog-title-row">
          <div className="dialog-title-main">
            {backLabel ? (
              <button className="dialog-back" onClick={onBack || onClose} type="button">
                {"\u2190"} {backLabel}
              </button>
            ) : null}
            <h2>{title}</h2>
          </div>
          <button className="dialog-close" onClick={onClose} aria-label="Close dialog (Escape)"
            title="Close (Esc)" type="button">
            <NavIcon name="close" />
          </button>
        </div>
        {children}
      </section>
    </div>
  );

  // Portalled to <body> rather than rendered in place. The composer that opens the
  // workbench has a z-index of its own, so a dialog rendered inside it would stack
  // within the composer: under the sidebar and the messages' menus. Going through the
  // body keeps every dialog on top wherever it is opened from.
  return typeof document === "undefined" ? dialog : createPortal(dialog, document.body);
}

/**
 * One chat in the sidebar, owning its own rename editing state.
 *
 * The two lists (loose chats and chats inside a project) differ only in class names,
 * so they share this row rather than growing two copies of the rename flow.
 */
//: How far the menu sits from the row it belongs to, and the closest it will
//: come to the edge of the window before it is nudged back inside.
const ROW_MENU_GAP = 4;
const ROW_MENU_EDGE = 8;

//: Measuring is a browser-only job, and the sidebar is rendered to static markup
//: in tests, where `useLayoutEffect` only warns. It degrades to `useEffect`
//: there rather than making every row print a paragraph about hydration.
const useIsomorphicLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

/**
 * A row's own controls, behind a vertical "..." that only shows on hover or
 * focus. Same popover rules as the transcript's menu: escape, an outside click,
 * or choosing an action closes it.
 */
function RowActionsMenu({ label, className = "", children }) {
  const [open, setOpen] = useState(false);
  //: Where the open menu sits in the window, or null while it is still being
  //: measured. Viewport coordinates, because the menu is positioned against the
  //: window rather than against the row.
  const [at, setAt] = useState(null);
  const menuRef = useRef(null);
  const buttonRef = useRef(null);

  // The menu is taken out of the sidebar and placed against the window, because
  // the chat list is a scrolling box and an absolutely positioned menu inside
  // one is cut off at its edges. Flipping the menu upward is not enough on its
  // own: a list holding three chats is shorter than the menu, so there is no
  // room in either direction and the choice is only which end gets clipped.
  //
  // Below the row when the window has room for it, above when it does not, and
  // pulled back inside the window rather than allowed off the edge. Measured
  // after the menu exists but before it is painted, so it never appears in one
  // place and jumps to another.
  useIsomorphicLayoutEffect(() => {
    if (!open) {
      setAt(null);
      return;
    }
    const button = buttonRef.current;
    const menu = menuRef.current;
    if (!button || !menu) {
      return;
    }
    const rect = button.getBoundingClientRect();
    const { offsetWidth: width, offsetHeight: height } = menu;
    const below = rect.bottom + ROW_MENU_GAP;
    const top =
      below + height + ROW_MENU_EDGE <= window.innerHeight
        ? below
        : Math.max(ROW_MENU_EDGE, rect.top - ROW_MENU_GAP - height);
    // Right-aligned with the trigger, the way it was when it hung off the row.
    const left = Math.min(
      Math.max(ROW_MENU_EDGE, rect.right - width),
      window.innerWidth - width - ROW_MENU_EDGE
    );
    setAt({ top, left });
  }, [open]);

  // Rendered through the body, the menu is no longer the next thing after the
  // trigger in tab order -- it is at the end of the document, which for a
  // keyboard is the same as unreachable. So opening moves focus into it, and
  // Escape hands focus back to the trigger below. Waits for the placement,
  // because a menu still `visibility: hidden` for measurement cannot take focus.
  useEffect(() => {
    if (!open || !at) {
      return;
    }
    menuRef.current?.querySelector("button")?.focus();
  }, [open, at]);

  useEffect(() => {
    if (!open) {
      return undefined;
    }

    function onPointerDown(event) {
      if (menuRef.current?.contains(event.target) || buttonRef.current?.contains(event.target)) {
        return;
      }
      setOpen(false);
    }

    // A menu placed against the window cannot follow the row it belongs to, so
    // anything that moves the row closes it rather than leaving it stranded
    // where the row no longer is. Capture, because the scroll that matters is
    // the chat list's own and scroll events do not bubble -- and only scrolls
    // that actually carry this row, so a transcript auto-scrolling behind a
    // streaming reply does not close a menu the user just opened.
    function onScroll(event) {
      const scrolled = event.target === document ? document.documentElement : event.target;
      if (scrolled?.contains?.(buttonRef.current)) {
        setOpen(false);
      }
    }

    function onResize() {
      setOpen(false);
    }

    // Escape goes through the dialog stack rather than a listener of this
    // popover's own. Two reasons: a popover opened over a dialog closes only
    // itself, and the keyboard engine stands down whenever anything is on that
    // stack, so one Escape cannot both close this and blur the composer.
    const releaseEscape = registerModal(() => {
      setOpen(false);
      buttonRef.current?.focus();
    });

    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onResize);
    return () => {
      releaseEscape();
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onResize);
    };
  }, [open]);

  const menu = (
    <span
      ref={menuRef}
      className="row-actions-menu"
      hidden={!open}
      // Hidden rather than mispositioned for the one frame between existing and
      // being measured: `visibility` still lays the menu out, which is what the
      // measurement needs.
      style={
        open
          ? { top: at?.top ?? 0, left: at?.left ?? 0, visibility: at ? "visible" : "hidden" }
          : undefined
      }
      onClick={() => setOpen(false)}
    >
      {children}
    </span>
  );

  return (
    <span className={`row-actions ${className}`.trim()}>
      <button
        ref={buttonRef}
        type="button"
        className={`row-actions-trigger${open ? " is-open" : ""}`}
        aria-expanded={open}
        aria-haspopup="true"
        aria-label={label}
        title={label}
        onClick={(event) => {
          event.preventDefault();
          setOpen((current) => !current);
        }}
      >
        {"\u22ee"}
      </button>
      {/* Through the body only while it is open: closed, it is a hidden span
          that may as well stay on the row, and server-rendered there is no body
          to go through. */}
      {open && typeof document !== "undefined" ? createPortal(menu, document.body) : menu}
    </span>
  );
}

const TURN_STATUS_LABELS = {
  queued: "Waiting for a free slot",
  running: "Working on a reply",
  waiting_approval: "Waiting for your approval",
  done: "Finished while you were away",
};

//: Per-list class names, as constants so a memoized row sees the same object
//: every render. The template literals that join them stay exactly as they are:
//: an inactive row's class ends in a space, which keeps it out of the workspace
//: suffix sweep in index.css.
const PROJECT_ROW_CLASSES = { item: "project-chat-item", link: "project-chat-link", menu: "project-chat-menu" };
const CHAT_ROW_CLASSES = { item: "chat-item", link: "chat-item-title", menu: "chat-item-menu" };
const ARCHIVED_ROW_CLASSES = { item: "chat-item is-archived", link: "chat-item-title", menu: "chat-item-menu" };

const SidebarChatRow = memo(function SidebarChatRow({
  chat,
  href,
  isActive,
  classes,
  status,
  onOpenChat,
  onDeleteChat,
  onRenameChat,
  onPinChat,
  onArchiveChat,
}) {
  const [renaming, setRenaming] = useState(false);
  const [draft, setDraft] = useState(chat.title);

  function startRename() {
    setDraft(chat.title);
    setRenaming(true);
  }

  function cancelRename() {
    setDraft(chat.title);
    setRenaming(false);
  }

  function submitRename(event) {
    event.preventDefault();
    const cleaned = draft.trim();
    // Closing an untouched field, or one emptied by mistake, keeps the old title
    // instead of reporting an error the user did not ask for.
    if (cleaned && cleaned !== chat.title) {
      onRenameChat(chat, cleaned);
    }
    setRenaming(false);
  }

  if (renaming) {
    return (
      <div className={`${classes.item} ${isActive ? "active" : ""}`} data-chat-id={chat.id}>
        <form className="chat-rename-form" onSubmit={submitRename}>
          <input
            className="chat-rename-input"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                cancelRename();
              }
            }}
            onBlur={submitRename}
            aria-label={`Rename chat ${chat.title}`}
            maxLength={120}
            autoFocus
          />
        </form>
      </div>
    );
  }

  return (
    <div className={`${classes.item} ${isActive ? "active" : ""}`} data-chat-id={chat.id}>
      <a
        className={classes.link}
        href={href}
        aria-current={isActive ? "page" : undefined}
        onClick={(event) => handlePermalinkClick(event, () => onOpenChat(chat.id))}
      >
        {chat.pinned ? <span className="chat-item-pin" aria-label="Pinned" title="Pinned">{"\u25c6"}</span> : null}
        {chat.title}
        {status ? (
          <span
            className={`chat-item-badge is-${status}`}
            aria-label={TURN_STATUS_LABELS[status] || status}
            title={TURN_STATUS_LABELS[status] || status}
          />
        ) : null}
      </a>
      <RowActionsMenu label={`Actions for ${chat.title}`} className={classes.menu}>
        <button type="button" onClick={startRename}>
          Rename
        </button>
        {chat.archived ? null : (
          <button type="button" onClick={() => onPinChat?.(chat, !chat.pinned)}>
            {chat.pinned ? "Unpin chat" : "Pin chat"}
          </button>
        )}
        {/* Offered on every chat, pinned ones included. Archiving used to be
            something the list did to old chats and a pin was the exemption from
            it; now it is only ever something you choose, and there is no reason
            a pinned thread should have to be unpinned before it can be put
            away. */}
        {onArchiveChat ? (
          <button type="button" onClick={() => onArchiveChat(chat, !chat.archived)}>
            {chat.archived ? "Unarchive" : "Archive"}
          </button>
        ) : null}
        <button type="button" className="row-actions-danger" onClick={() => onDeleteChat(chat)}>
          Delete
        </button>
      </RowActionsMenu>
    </div>
  );
});

/**
 * Memoized: its handlers arrive as stable wrappers (`sidebarActions` in NeoApp)
 * and its status function changes only with a status, so a keystroke, a
 * streamed token or a dictation tick re-renders none of it.
 */
export const Sidebar = memo(function Sidebar({
  sidebar,
  activeChatId,
  statusFor,
  selectedProjectId,
  showNewProjectForm,
  onToggleProjectForm,
  onCreateProject,
  onNewChat,
  onOpenChat,
  onDeleteChat,
  onRenameChat,
  onPinChat,
  onArchiveChat,
  onDeleteProject,
  onOpenSettings,
  onOpenChatHome,
  onOpenMemory,
  onOpenResearch,
  onOpenNotes,
  onOpenTasks,
  onOpenCalendar,
  onOpenWorkflows,
  onOpenGallery,
  onOpenLocalModels,
  onOpenCompareModels,
  //: Neo's AI is being set up: show how far it is (LocalAiCard.jsx).
  localSetupCard = false,
  onOpenLocalSetup,
  //: What goes on that the open chat does not show (running.js), in words.
  runningAsks = "",
  runningWorks = "",
  onOpenRunning,
  //: The places this profile turned off. Passed in rather than fetched
  //: here so the sidebar stays a rendering component and the settings panel can
  //: move it without a round trip.
  hiddenSystemItems = [],
  activeView,
  profile,
  onSwitchProfile,
  collapsed = false,
  onToggleCollapsed,
  //: On a phone the sidebar is a drawer: { open, onClose }, or null beside a screen.
  drawer = null,
  //: Opens the command palette. Shown only on touch screens (CSS), where there
  //: is no keyboard shortcut for it and it is the way to screens like Tasks.
  onOpenPalette,
}) {
  const going = { asks: runningAsks, works: runningWorks };
  const [projectName, setProjectName] = useState("");
  const asideRef = useRef(null);
  // A closed drawer is off screen; inert keeps it out of the tab order and away
  // from screen readers too.
  useLayoutEffect(() => {
    if (asideRef.current) asideRef.current.inert = Boolean(drawer && !drawer.open);
  }, [drawer]);
  const [projectsCollapsed, setProjectsCollapsed] = useState(false);
  const [chatsCollapsed, setChatsCollapsed] = useState(false);
  const [search, setSearch] = useState("");
  // The archive is closed until asked for, and only then fetched. The count in
  // the section heading rides along on the sidebar payload, so the heading is
  // honest about how much is in there without loading any of it.
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [archived, setArchived] = useState([]);
  const [archiveLoading, setArchiveLoading] = useState(false);
  const [archiveError, setArchiveError] = useState("");
  const archivedCount = sidebar.archived_count ?? 0;

  const loadArchived = useCallback(async () => {
    setArchiveLoading(true);
    setArchiveError("");
    try {
      setArchived(await api.archivedChats());
    } catch (error) {
      setArchiveError(errorMessage(error));
    } finally {
      setArchiveLoading(false);
    }
  }, []);

  // Re-read on every sidebar change while the section is open. Keyed on the
  // whole payload rather than on the count, because the count is exactly what
  // stays still in the case that matters: unarchiving one chat evicts another,
  // so four archived chats become four different archived chats and a list
  // keyed on "4" would go on showing the one that just left. There is no timer
  // behind the sidebar -- it is re-read after real changes -- so this costs a
  // request per change, not a poll.
  useEffect(() => {
    if (!archiveOpen) {
      return;
    }
    loadArchived();
  }, [archiveOpen, sidebar, loadArchived]);

  function submitProject(event) {
    event.preventDefault();
    const cleaned = projectName.trim();
    if (!cleaned) {
      return;
    }
    onCreateProject(cleaned);
    setProjectName("");
  }

  const query = search.trim().toLowerCase();
  const filteredProjects = sidebar.projects
    .map((project) => ({
      ...project,
      chats: project.chats.filter((chat) => !query || chat.title.toLowerCase().includes(query)),
    }))
    .filter((project) => !query || project.name.toLowerCase().includes(query) || project.chats.length);
  /* The sidebar registers its own search command, which is why `search` above
     could stay a useState in here rather than being lifted into NeoApp for the
     keyboard's benefit. Commands are addressed by id, so whichever component
     owns the state owns the handler. */
  const searchRef = useRef(null);
  useCommandHandlers({
    "sidebar.focusSearch": () => {
      if (!searchRef.current) return false;
      searchRef.current.focus();
      searchRef.current.select();
      return true;
    },
  });

  const filteredChats = sidebar.chats.filter((chat) => !query || chat.title.toLowerCase().includes(query));
  const filteredArchived = archived.filter((chat) => !query || chat.title.toLowerCase().includes(query));
  // What was said in a chat is searched on the server, which also knows the ones not listed here.
  const [found, setFound] = useState({ query: "", chats: [] });
  useEffect(() => {
    if (query.length < 2) return undefined;
    let over = false;
    const soon = setTimeout(() => {
      api.searchChats(query).then((chats) => { if (!over) setFound({ query, chats }); })
        .catch(() => { if (!over) setFound({ query, chats: [] }); });
    }, 220);
    return () => { over = true; clearTimeout(soon); };
  }, [query]);
  const listed = new Set([...filteredChats, ...filteredProjects.flatMap((project) => project.chats)].map((chat) => chat.id));
  const alsoFound = query.length < 2 ? [] : found.chats.filter(({ chat }) => !listed.has(chat.id));
  /* The catalogue lives in `systemNav.js`; this only says where each entry goes.
     Splitting them is what lets the settings panel offer the same list without
     either screen owning the other's half, and it keeps "what the sidebar can
     take you to" in one place when the next entry is added. */
  const systemHandlers = {
    memory: onOpenMemory,
    research: onOpenResearch,
    notes: onOpenNotes,
    calendar: onOpenCalendar,
    workflows: onOpenWorkflows,
    gallery: onOpenGallery,
    localModels: onOpenLocalModels,
    compareModels: onOpenCompareModels,
  };
  const systemItems = visibleSystemNav(hiddenSystemItems).map((item) => [
    item.id,
    item.label,
    systemHandlers[item.id],
  ]);

  // Minimised, the sidebar gives the scene its room and keeps every place one
  // click away. A drawer is never minimised; it is open in full or out of the way.
  if (collapsed && !drawer) {
    return (
      <aside className="neo-sidebar neo-sidebar-rail">
        <button className="sidebar-rail-brand" type="button" onClick={onOpenChatHome} title="Neo" aria-label="Open chat home">
          <NeoLogo />
        </button>
        <button className="sidebar-rail-button" type="button" onClick={onToggleCollapsed} aria-label="Expand sidebar" aria-expanded={false} title="Expand sidebar">
          <NavIcon name="shut" />
        </button>
        <button className="sidebar-rail-button" type="button" onClick={() => onNewChat()} aria-label="New chat" title="New chat">
          <NavIcon name="plus" />
        </button>
        {onOpenPalette && (
          <button className="sidebar-palette-button" type="button" onClick={onOpenPalette} aria-label="Go to a screen or run a command" title="Go to a screen or run a command">
            <NavIcon name="research" />
          </button>
        )}
        <div className="sidebar-spacer" />
        {systemItems.length ? (
          <nav className="sidebar-rail-nav" aria-label="Neo system">
            {systemItems.map(([id, label, onClick]) => (
              <button className={activeView === id ? "sidebar-rail-button active" : "sidebar-rail-button"} type="button" onClick={onClick}
                key={id} data-preload={id} aria-label={label} aria-current={activeView === id ? "page" : undefined} title={label}>
                <NavIcon name={id} />
              </button>
            ))}
          </nav>
        ) : null}
        <button className="sidebar-rail-button" type="button" onClick={onOpenSettings} data-preload="settings" aria-label="Settings" title="Settings">
          <NavIcon name="settings" />
        </button>
      </aside>
    );
  }

  return (
    <aside
      ref={asideRef}
      className={drawer ? `neo-sidebar is-drawer${drawer.open ? " open" : ""}` : "neo-sidebar"}
      id={drawer ? "neo-nav-drawer" : undefined}
      aria-label={drawer ? "Navigation" : undefined}
    >
      <div className="sidebar-brand-row">
        <button className="sidebar-brand" type="button" onClick={onOpenChatHome} aria-label="Open chat home">
          <NeoLogo />
          <span>neo</span>
        </button>
        {onOpenPalette && !drawer && (
          <button className="sidebar-palette-button" type="button" onClick={onOpenPalette} aria-label="Go to a screen or run a command" title="Go to a screen or run a command">
            <NavIcon name="research" />
          </button>
        )}
        {drawer ? (
          <button className="sidebar-collapse-button" type="button" onClick={drawer.onClose} aria-label="Close navigation" title="Close navigation">
            <NavIcon name="close" />
          </button>
        ) : (
          <button
            className="sidebar-collapse-button"
            type="button"
            onClick={onToggleCollapsed}
            aria-label="Minimise sidebar"
            aria-expanded
            title="Minimise sidebar"
          >
            <NavIcon name="shut" />
          </button>
        )}
      </div>
      <div className="sidebar-primary-action">
        {/* Always a chat outside every project, whichever one is open; each
            project's own "+ New Chat" is how to start one inside it. */}
        <NeoButton onClick={() => onNewChat()}>
          <NavIcon name="plus" />
          New chat
        </NeoButton>
      </div>
      <label className="sidebar-search">
        <NavIcon name="research" />
        <input ref={searchRef} value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search chats" aria-label="Search conversations" />
      </label>

      {showNewProjectForm && (
        <form
          className="sidebar-form"
          onSubmit={submitProject}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              setProjectName("");
              onToggleProjectForm();
            }
          }}
        >
          <label>
            <span>Project name</span>
            <input
              value={projectName}
              onChange={(event) => setProjectName(event.target.value)}
              placeholder="Trip to Lisbon"
            />
          </label>
          <div className="sidebar-form-actions">
            <NeoButton type="submit" className="sidebar-form-submit">
              Create
            </NeoButton>
            <NeoButton
              type="button"
              className="secondary"
              onClick={() => {
                setProjectName("");
                onToggleProjectForm();
              }}
            >
              Cancel
            </NeoButton>
          </div>
        </form>
      )}

      {/* The label names what the controls act on: this header owns the project list,
          and Chats below is its own section. Collapsing lives on the label itself so the
          only button left is "+", which can no longer be confused with the toggle. */}
      <div className="sidebar-section sidebar-section-row">
        <button
          className="sidebar-section-collapse"
          type="button"
          aria-expanded={!projectsCollapsed}
          title={projectsCollapsed ? "Show projects" : "Hide projects"}
          onClick={() => setProjectsCollapsed((collapsed) => !collapsed)}
        >
          Projects
          <NavIcon name="caret" />
        </button>
        <button
          className="sidebar-section-toggle"
          type="button"
          aria-label="Create project"
          title="Create project"
          onClick={onToggleProjectForm}
        >
          <NavIcon name="plus" />
        </button>
      </div>
      {projectsCollapsed ? null : filteredProjects.length === 0 ? (
        <p className="sidebar-caption">{query ? "No projects match." : "A project keeps chats, notes and files together."}</p>
      ) : (
        filteredProjects.map((project) => (
          <details
            className="project-folder"
            key={project.id}
            open={project.id === selectedProjectId}
          >
            <summary>
              <FolderIcon />
              <span className="project-folder-title">{project.name}</span>
              <button
                className="project-folder-delete"
                type="button"
                title="Delete project"
                aria-label="Delete project"
                onClick={(event) => {
                  event.preventDefault();
                  onDeleteProject(project);
                }}
              >
                <NavIcon name="close" />
              </button>
            </summary>
            <button
              className="project-folder-new-chat"
              type="button"
              onClick={() => onNewChat(project.id)}
            >
              New chat in this project
            </button>
            {project.chats.map((chat) => (
              <SidebarChatRow
                key={chat.id}
                chat={chat}
                href={chatPermalink(chat.id, project.id)}
                isActive={chat.id === activeChatId}
                classes={PROJECT_ROW_CLASSES}
                status={statusFor?.(chat)}
                onOpenChat={onOpenChat}
                onDeleteChat={onDeleteChat}
                onRenameChat={onRenameChat}
                onPinChat={onPinChat}
                onArchiveChat={onArchiveChat}
              />
            ))}
          </details>
        ))
      )}

      <div className="sidebar-section sidebar-section-row">
        <button
          className="sidebar-section-collapse"
          type="button"
          aria-expanded={!chatsCollapsed}
          title={chatsCollapsed ? "Show chats" : "Hide chats"}
          onClick={() => setChatsCollapsed((collapsed) => !collapsed)}
        >
          Chats
          <NavIcon name="caret" />
        </button>
      </div>
      {/* Ten rows tall and scrolling inside itself, however many chats there
          are. The whole history stays in the list -- nothing is put away for
          being far down it -- and the sidebar below (the places, Settings, the
          profile) keeps its place instead of being pushed off the bottom by a
          long history. */}
      {chatsCollapsed ? null : filteredChats.length === 0 ? (
        <p className="sidebar-caption">{query ? (alsoFound.length ? "No title matches." : "No chats match.") : "Your chats will be listed here."}</p>
      ) : (
        <div className="sidebar-scroll-list">
          {filteredChats.map((chat) => (
            <SidebarChatRow
              key={chat.id}
              chat={chat}
              href={chatPermalink(chat.id)}
              isActive={chat.id === activeChatId}
              classes={CHAT_ROW_CLASSES}
              status={statusFor?.(chat)}
              onOpenChat={onOpenChat}
              onDeleteChat={onDeleteChat}
              onRenameChat={onRenameChat}
              onPinChat={onPinChat}
              onArchiveChat={onArchiveChat}
            />
          ))}
        </div>
      )}

      {alsoFound.length ? (
        <>
          <div className="sidebar-section">Found in what was said</div>
          <div className="sidebar-scroll-list">
            {alsoFound.map(({ chat, snippet }) => (
              <button type="button" className={`found-chat${chat.id === activeChatId ? " active" : ""}`} key={chat.id}
                onClick={() => onOpenChat(chat.id)}>
                <strong>{chat.title}</strong>
                {snippet ? <span>{snippet}</span> : null}
              </button>
            ))}
          </div>
        </>
      ) : null}

      {/* Where a chat goes when you choose Archive on it, and where you get it
          back from. Nothing else puts a chat here. Hidden entirely until there
          is something in it: an empty Archived heading is a permanent reminder
          of a feature nobody used. */}
      {archivedCount > 0 && (
        <>
          <div className="sidebar-section sidebar-section-row">
            <button
              className="sidebar-section-collapse"
              type="button"
              aria-expanded={archiveOpen}
              title={archiveOpen ? "Hide archived chats" : "Show archived chats"}
              onClick={() => setArchiveOpen((open) => !open)}
            >
              Archived
              <span className="sidebar-section-count">{archivedCount}</span>
              <NavIcon name="caret" />
            </button>
          </div>
          {archiveOpen ? (
            archiveLoading && archived.length === 0 ? (
              <p className="sidebar-caption">Loading</p>
            ) : archiveError ? (
              <p className="sidebar-caption">{archiveError}</p>
            ) : filteredArchived.length === 0 ? (
              <p className="sidebar-caption">{query ? "No archived chats match." : "Nothing archived."}</p>
            ) : (
              /* Bounded and scrolling like the chat list above it, and for the
                 same reason: an archive of a hundred threads must not be able
                 to bury the rest of the sidebar when it is opened. */
              <div className="sidebar-scroll-list">
                {filteredArchived.map((chat) => (
                  <SidebarChatRow
                    key={chat.id}
                    chat={chat}
                    href={chatPermalink(chat.id)}
                    isActive={chat.id === activeChatId}
                    classes={ARCHIVED_ROW_CLASSES}
                    onOpenChat={onOpenChat}
                    onDeleteChat={onDeleteChat}
                    onRenameChat={onRenameChat}
                    onArchiveChat={onArchiveChat}
                  />
                ))}
              </div>
            )
          ) : null}
        </>
      )}

      <div className="sidebar-spacer" />
      {localSetupCard ? <LocalAiCard onOpen={onOpenLocalSetup} /> : null}
      {systemItems.length ? (
          <nav className="system-nav" aria-label="Neo system">
            {systemItems.map(([id, label, onClick]) => (
              <button className={activeView === id ? "active" : ""} type="button" onClick={onClick} key={id} data-preload={id}
                aria-current={activeView === id ? "page" : undefined}>
                <NavIcon name={id} />
                <span>{label}</span>
              </button>
            ))}
          </nav>
      ) : null}
      <div className="sidebar-end">
      {going.asks || going.works ? (
        <button type="button" className={`running-line${going.asks ? " is-asking" : ""}`} onClick={onOpenRunning} data-preload="running">
          <span className="running-dot" aria-hidden="true" />
          <span>{[going.asks, going.works].filter(Boolean).join(", ")}</span>
        </button>
      ) : null}
      <NewVersion ready={sidebar.chats.length >= 5} />
      <div className="sidebar-footer">
        <button className={activeView === "settings" ? "sidebar-settings active" : "sidebar-settings"} type="button" onClick={onOpenSettings} data-preload="settings">
          <NavIcon name="settings" />
          <span>Settings</span>
        </button>
        <button className="sidebar-profile" type="button" onClick={onSwitchProfile} title="Log out and choose another profile" aria-label="Log out and choose another profile">
          {profile.avatar_data ? <img src={profile.avatar_data} alt="" /> : profile.username.slice(0, 1).toUpperCase()}
        </button>
      </div>
      </div>
    </aside>
  );
});

function formatElapsedDuration(durationMs) {
  if (!Number.isFinite(durationMs)) {
    return "0.0 s";
  }
  const seconds = durationMs / 1000;
  return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s`;
}

function previousUserMessage(messages, message) {
  const index = messages.findIndex((item) => item.id === message.id);
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    if (messages[cursor]?.role === "user") {
      return messages[cursor];
    }
  }
  return null;
}

/**
 * A model's reasoning, laid out the way the model wrote it.
 *
 * Reasoning arrives as Markdown -- numbered plans, nested bullets, bold step
 * names -- so it goes through the same escaping renderer as the answer. Dropped
 * in as a plain string it collapsed into one run of text with every line break
 * lost and its asterisks showing. The styling keeps it quieter than the answer.
 */
function ThinkingBody({ text }) {
  // Uncached: live thinking is a new prefix every frame (see renderStreamingHtml).
  const html = useMemo(() => renderStreamingHtml(text), [text]);
  return (
    <>
      <span className="thinking-label">Thinking</span>
      {/* Escaped by renderMessageHtml before any tag is emitted. */}
      <div className="chat-content thinking-content" dangerouslySetInnerHTML={{ __html: html }} />
    </>
  );
}

/**
 * Whether this mount is the first appearance of something new.
 *
 * Read once, in the state initializer, so the answer cannot flip while the
 * entrance plays; the key is consumed only after the mount commits, so the
 * StrictMode double render reads the same answer twice and a later remount of
 * the same row reads `false`. No registry (tests, static markup): never.
 */
function useArrival(arrivals, key) {
  const [arriving] = useState(() => Boolean(key && arrivals?.has(key)));
  useEffect(() => {
    if (arriving) arrivals.consume(key);
  }, [arriving, arrivals, key]);
  return arriving;
}

export function ChatMessage({
  message,
  messages,
  arrivals,
  previousUser: suppliedPreviousUser,
  editingMessageId,
  editingValue,
  onCancelEdit,
  onCopy,
  onEdit,
  onRerun,
  onAnswer,
  onSaveEdit,
  onSetEditingValue,
  onToggleThinking,
  thinkingOpen,
  onOpenCalendar,
  onOpenOwn,
  onOpenSettings,
  onOpenGalleryItem,
  onProposalResolved,
  agentRun,
  agentEntries,
  agentBusy,
  agentPatch,
  agentPatchSessionId,
  onAgentDecide,
  onAgentDeliver,
  onSeePage,
  onAgentReviewScoped,
  onAgentUndo,
  onAgentFork,
  onSavePrompt,
  onUseComments,
  onCloseAgentPatch,
  contextWindowIndex,
  sessionTokensUsed,
}) {
  const isUser = message.role === "user";
  const arriving = useArrival(arrivals, arrivalKeyFor(message));
  // Keyed on the text, so a reload that replaces the message object keeps it,
  // and cached by text (renderMessageHtml), so a remount renders nothing anew.
  const contentHtml = useMemo(() => renderMessageHtml(message.content), [message.content]);
  const hasThinking = Boolean(message.thinking?.trim());
  const isEditing = isUser && editingMessageId === message.id;
  const previousUser = isUser ? null : (suppliedPreviousUser === undefined
    ? previousUserMessage(messages, message) : suppliedPreviousUser);

  // An agent turn is an assistant turn that did some work first. The work is
  // drawn above the bubble; the bubble itself holds the answer, exactly as it
  // does for a reply, which is what makes the two read as one conversation.
  const isAgentTurn = message.response_kind === "agent_run";
  const run = isAgentTurn ? agentRun : null;
  // Which engine produced this turn. It signs the message, in the same slot
  // every other reply signs "Neo", rather than sitting in a badge above the
  // bubble correcting a signature that was already wrong.
  const runExecutor = run?.session?.executor || "neo";
  const metadataItems = isUser
    ? []
    : [
      formatResponseKind(message),
      formatDuration(message.duration_ms),
      formatOutputTokens(message),
      // What the CLI reported and the turn row does not store: cost, and the
      // engine's own count of the turns it took inside this one.
      ...executorFacts(runExecutor, (run?.session?.external_meta || {})[runExecutor]),
    ].filter(Boolean);

  const sentAt = formatMessageTime(message.created_at);
  const isCompactionSummary = message.response_kind === "compaction_summary";
  const calendarProposal =
    message.response_kind === "calendar_proposal" ? message.metadata?.calendar_proposal : null;
  // What this turn showed Neo. Read from the stored turn rather than from
  // composer state, so a reloaded thread still shows the picture instead of a
  // message that reads as though nothing was sent with it.
  const messageImageIds = message.metadata?.image_ids ?? [];
  // What a gallery lookup found for this reply, stored with it so the pictures
  // are still under the answer after a reload. Titles ride along as captions.
  const galleryResults = isUser ? [] : message.metadata?.gallery_results ?? [];
  const delivery = run?.delivery;
  const hasChanges = Boolean(delivery?.deliverable?.length || delivery?.blocked?.length);
  const canUndo = hasChanges && delivery?.mode === "live" && Boolean(delivery?.undoable);
  const patchOpen = isAgentTurn && Boolean(run?.session?.id) && run.session.id === agentPatchSessionId;
  // While the run works the answer has not been written yet, so there is no
  // bubble to show -- the trace above is the whole turn.
  const canSeePage = run?.session?.status === "completed" && Boolean(delivery?.pages?.length);
  const hideEmptyBubble = isAgentTurn && !message.content?.trim() && !canSeePage;
  const canKeep = !isUser && typeof message.id === "number" && Boolean(message.content?.trim());
  const actionsMenu = (
    <MessageActionsMenu label={isUser ? "Message actions" : "Response actions"}>
      <button type="button" onClick={() => onCopy(message.content)}>
        Copy
      </button>
      <button type="button" onClick={() => onAgentFork?.(message)}>
        New chat from here
      </button>
      {isUser ? (
        <>
          <button type="button" onClick={() => onEdit(message)}>
            Edit
          </button>
          {message.content?.trim() ? (
            <button type="button" onClick={() => onSavePrompt?.(message.content)}>
              Save as a prompt
            </button>
          ) : null}
        </>
      ) : isAgentTurn ? (
        <>
          <button type="button" onClick={() => onToggleThinking(message.id)}>
            {thinkingOpen ? "Hide thinking" : "Show thinking"}
          </button>
          {/* Only offered when this run actually produced changes, so
              the menu never shows an action that would do nothing. */}
          {hasChanges && delivery?.mode !== "private_scoped" ? (
            <button type="button" onClick={() => onAgentDeliver?.(run, "patch")}>
              {patchOpen ? "Hide changes" : "Show changes"}
            </button>
          ) : null}
          {delivery?.mode === "private_scoped" ? (
            <button type="button" onClick={() => onAgentReviewScoped?.(run)}>
              Review changes
            </button>
          ) : null}
          {hasChanges && delivery?.mode !== "live" && delivery?.deliverable?.length ? (
            <button type="button" onClick={() => onAgentDeliver?.(run, "working_tree")}>
              Apply changes
            </button>
          ) : null}
          {canUndo ? (
            <button
              type="button"
              className="row-actions-danger"
              onClick={() => onAgentUndo?.(run)}
            >
              Undo this run
            </button>
          ) : null}
          {hasChanges && delivery?.mode === "live" && delivery?.undo_unavailable_reason ? (
            // Said, not just withheld: a missing button reads as a bug.
            <span className="agent-undo-unavailable" role="note">
              {delivery.undo_unavailable_reason}
            </span>
          ) : null}
        </>
      ) : isCompactionSummary ? null : (
        <>
          <button
            type="button"
            disabled={!previousUser}
            onClick={() => previousUser && onRerun(previousUser.content)}
          >
            Ask again
          </button>
          <button
            type="button"
            title={
              hasThinking
                ? "Show the model reasoning returned for this response"
                : "Explain why reasoning is unavailable for this response"
            }
            onClick={() => onToggleThinking(message.id)}
          >
            {thinkingOpen ? "Hide thinking" : "Show thinking"}
          </button>
        </>
      )}
      {canKeep ? (
        <>
          <button type="button" onClick={() => printAnswer(contentHtml, message.content)}>
            Print or save as PDF
          </button>
          <a href={api.answerFileUrl(message.chat_id, message.id, "word")} download>
            Save as Word
          </a>
          {contentHtml.includes("<table>") ? (
            <a href={api.answerFileUrl(message.chat_id, message.id, "excel")} download>
              Save table for Excel
            </a>
          ) : null}
        </>
      ) : null}
    </MessageActionsMenu>
  );

  return (
    <article className={`neo-chat-message ${isUser ? "user" : "assistant"}${isAgentTurn ? " agent-turn-message" : ""}${isCompactionSummary ? " compaction-summary-message" : ""}${arriving ? " is-arriving" : ""}`}>
      <div className="message-stack">
        {/* Who is speaking shows in where the words stand. It is only written out
            when it is somebody other than the two of you. */}
        <span className={runExecutor === "neo" ? "sr-only" : "message-sender"}>{isUser ? "You" : senderName(runExecutor)}</span>
        {isAgentTurn ? (
          <AgentTurn
            run={run}
            entries={agentEntries}
            reply={message.content}
            traceOpen={thinkingOpen}
            busy={agentBusy}
            onDecide={(decision, predicate) => onAgentDecide(run, decision, predicate)}
            patch={patchOpen ? agentPatch : ""}
            onClosePatch={onCloseAgentPatch}
            onUseComments={onUseComments}
          />
        ) : null}
        {hideEmptyBubble ? null : (
        <div className="message-bubble">
        {isEditing ? (
          <form
            className="message-edit-form"
            onSubmit={(event) => {
              event.preventDefault();
              onSaveEdit(message);
            }}
          >
            <textarea
              value={editingValue}
              onChange={(event) => onSetEditingValue(event.target.value)}
              rows={3}
              autoFocus
            />
            <div className="message-actions">
              <button type="submit">Save</button>
              <button type="button" onClick={onCancelEdit}>
                Cancel
              </button>
            </div>
          </form>
        ) : (
          <>
            {isCompactionSummary && (
              <div className="compaction-summary-header">
                <CompactIcon />
                <span>Conversation shortened</span>
                {Number.isFinite(message.metadata?.compacted_message_count) ? (
                  <span className="compaction-summary-count">
                    {message.metadata.compacted_message_count} earlier message
                    {message.metadata.compacted_message_count === 1 ? "" : "s"} summarized
                  </span>
                ) : null}
              </div>
            )}
            {/* Escaped by renderMessageHtml before any tag is emitted. */}
            <div
              className="chat-content"
              dangerouslySetInnerHTML={{ __html: contentHtml }}
            />
            {messageImageIds.length ? (
              <GalleryImages items={messageImageIds} onOpenGallery={onOpenGalleryItem} />
            ) : null}
            {isUser && message.metadata?.files?.length ? (
              <div className="message-files">
                {message.metadata.files.map((file) => (
                  <a key={file.id} {...fileLink(file, api.fileDownloadUrl)}>
                    <NavIcon name={file.url ? "link" : "files"} />
                    <span>{file.name}</span>
                  </a>
                ))}
              </div>
            ) : null}
            {galleryResults.length ? (
              <GalleryImages items={galleryResults} onOpenGallery={onOpenGalleryItem} />
            ) : null}
            {calendarProposal ? (
              <CalendarProposalCard
                proposal={calendarProposal}
                messageId={message.id}
                onResolved={onProposalResolved}
                onOpenCalendar={onOpenCalendar}
              />
            ) : null}
            {message.metadata?.own_lists?.ids ? (
              <OwnListCard about={message.metadata.own_lists} onOpen={onOpenOwn} />
            ) : null}
            {message.response_kind === "computer_offer" && onOpenSettings ? (
              <button type="button" className="neo-button primary message-offer" onClick={() => onOpenSettings("computer")}>
                Open Settings
              </button>
            ) : null}
            {canSeePage ? (
              <button type="button" className="neo-button message-offer" onClick={() => onSeePage(run)}>
                See the page
              </button>
            ) : null}
            {!isUser && message.metadata?.search_offer && onRerun ? (
              <button type="button" className="neo-button message-offer" onClick={() => onRerun(`Search the web: ${message.metadata.search_offer}`)}>
                Search the web for this
              </button>
            ) : null}
            {!isUser && message.metadata?.documents?.length ? (
              <div className="message-documents">{documentsLine(message.metadata.documents)}</div>
            ) : null}
            {!isUser && message.metadata?.answered_for ? (
              <div className="message-documents">Answered for {message.metadata.answered_for}</div>
            ) : null}
            {!isUser && message.metadata?.links_unread?.length ? (
              <div className="message-documents">{unreadLine(message.metadata.links_unread)}</div>
            ) : null}
            {message.metadata?.timings?.cloud ? (
              <div className="message-cloud">Answered online by {message.metadata.timings.cloud}</div>
            ) : null}
            {isUser ? null : <MemoryQuestion message={message} />}
            {isUser ? null : <MemoryAsk message={message} />}
            {message.failed && (
              <div className="chat-message-status">Not sent. Edit and try again.</div>
            )}
            {message.unanswered ? (
              <div className="message-unanswered" role="status">
                <p>{message.unanswered}</p>
                <button type="button" className="neo-button" onClick={() => onAnswer?.(message)}>Try again</button>
              </div>
            ) : null}
            {/* The turn's own record -- when it was sent, what answered, and what
                you can do with it -- rides inside the bubble it belongs to. */}
            <div className="message-footer">
              {isUser || isCompactionSummary ? null : (
                <button type="button" className="message-copy" onClick={() => onCopy(message.content)} aria-label="Copy reply" title="Copy reply">
                  <NavIcon name="copy" />
                </button>
              )}
              {isUser || isCompactionSummary ? null : <ReadAloud id={message.id} content={message.content} />}
              {isUser ? null : actionsMenu}
              {sentAt ? <time className="message-time">{sentAt}</time> : null}
              {metadataItems.length > 0 || !isUser ? (
                <span className="message-meta">
                  {metadataItems.map((item) => <span key={item}>{item}</span>)}
                  {!isUser ? (
                    <ContextWindowIndicator
                      message={message}
                      contextWindowIndex={contextWindowIndex}
                      sessionTokensUsed={sessionTokensUsed}
                    />
                  ) : null}
                </span>
              ) : null}
              {isUser ? null : <MemoryUsed message={message} />}
              {isUser ? null : <MemoryNote message={message} />}
              {isUser ? actionsMenu : null}
            </div>
            {!isUser && !isAgentTurn && !isCompactionSummary && thinkingOpen && (
              <div className="thinking-panel">
                {hasThinking ? (
                  <ThinkingBody text={message.thinking} />
                ) : (
                  <>
                    <strong>Reasoning unavailable for this response.</strong>
                    <p>
                      The selected model returned an answer but did not send a reasoning trace.
                      Neo does not invent one. Choose a reasoning-capable model to view model-provided
                      reasoning when it is available.
                    </p>
                  </>
                )}
              </div>
            )}
          </>
        )}
        </div>
        )}
      </div>
    </article>
  );
}

const MemoChatMessage = memo(ChatMessage);

export const ChatTranscript = memo(function ChatTranscript({
  messages, contextWindowIndex, sessionTokensUsed, editingMessageId, editingValue,
  openThinkingMessageId, agentRuns, agentBusy, agentPatch, agentPatchSessionId, actions, arrivals,
}) {
  let previousUser = null;
  return messages.map((message) => {
    const preceding = previousUser;
    if (message.role === "user") previousUser = message;
    const editing = editingMessageId === message.id;
    const run = agentRuns[message.id];
    const shown = (
      <MemoChatMessage
        key={message.id}
        message={message}
        arrivals={arrivals}
        previousUser={preceding}
        contextWindowIndex={contextWindowIndex}
        sessionTokensUsed={sessionTokensUsed}
        editingMessageId={editing ? editingMessageId : null}
        editingValue={editing ? editingValue : ""}
        thinkingOpen={openThinkingMessageId === message.id}
        agentRun={run}
        agentEntries={run?.liveEntries}
        agentBusy={run ? agentBusy : false}
        agentPatch={run?.session?.id === agentPatchSessionId ? agentPatch : ""}
        agentPatchSessionId={run?.session?.id === agentPatchSessionId ? agentPatchSessionId : null}
        {...actions}
      />
    );
    return message.unanswered && message.arrived
      ? [shown, <ArrivedOnly key={`${message.id}-arrived`} content={message.arrived} />]
      : shown;
  });
});

/** As much of an answer as had come when it broke off. */
function ArrivedOnly({ content }) {
  const html = useMemo(() => renderMessageHtml(content), [content]);
  return (
    <article className="neo-chat-message assistant">
      <div className="message-stack">
        <span className="sr-only">As much of the answer as arrived</span>
        {/* Escaped by renderMessageHtml before any tag is emitted. */}
        <div className="message-bubble"><div className="chat-content" dangerouslySetInnerHTML={{ __html: html }} /></div>
      </div>
    </article>
  );
}

/**
 * The "Neo is generating" clock, and the reason it is its own component.
 *
 * It ticks ten times a second, and it used to do that by setting state on `App`
 * -- which is a five-thousand-line component holding well over a hundred pieces
 * of state, with no memoised children beneath it. So a running generation was
 * re-rendering the entire application, including every message in the
 * transcript, ten times a second, to move one number by a tenth of a second.
 *
 * Owning the interval here costs the same timer and re-renders one `<span>`.
 * The reset comes free as well: the clock is keyed on when the turn started, so
 * a new turn starts a new count without anyone having to zero it.
 */
function GenerationTimer({ startedAt }) {
  const [elapsedMs, setElapsedMs] = useState(() => (startedAt ? Date.now() - startedAt : 0));

  useEffect(() => {
    if (!startedAt) {
      return undefined;
    }
    let timer;
    const update = () => {
      window.clearTimeout(timer);
      if (document.hidden) return;
      const elapsed = Math.max(0, Date.now() - startedAt);
      setElapsedMs(elapsed);
      // Match the label's rounding boundaries. After ten seconds it only
      // displays whole seconds, so nine out of ten old ticks did no useful work.
      const step = elapsed < 10_000 ? 100 : 1000;
      timer = window.setTimeout(update, Math.max(1, step - ((elapsed + step / 2) % step)));
    };
    update();
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [startedAt]);

  return <span className="pending-message-timer">{formatElapsedDuration(elapsedMs)}</span>;
}

export const PendingAssistantMessage = memo(function PendingAssistantMessage({ generation, startedAt, arrivals, arrivalKey }) {
  const arriving = useArrival(arrivals, arrivalKey);
  const hasThinking = Boolean(generation?.thinking);
  const hasContent = Boolean(generation?.content);
  const contentHtml = useMemo(
    () => renderStreamingHtml(generation?.content || ""),
    [generation?.content],
  );

  return (
    <article className={`neo-chat-message assistant thinking${arriving ? " is-arriving" : ""}`}>
      <div className="message-stack">
        <span className="sr-only">Neo</span>
        <div className="message-bubble pending-message-bubble">
        <div className="pending-message-header">
          <span>{hasContent ? "Writing" : hasThinking ? "Thinking" : "Working"}</span>
          <GenerationTimer startedAt={startedAt} />
        </div>
        {hasThinking || !hasContent || generation.statusDetail ? (
          <div className="thinking-panel live-thinking-panel">
            {hasThinking
              ? <ThinkingBody text={generation.thinking} />
              : (generation?.statusDetail || "Reading your message")}
          </div>
        ) : null}
        {hasContent && (
          // Rendered while streaming too, so a code block does not appear only once the
          // closing fence arrives. Escaped by renderMessageHtml.
          <div
            className="chat-content live-answer"
            dangerouslySetInnerHTML={{ __html: contentHtml }}
          />
        )}
        </div>
      </div>
    </article>
  );
});

function formatFileSize(value) {
  if (!Number.isFinite(value)) return "";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

const DISMISSED_LIMITS_KEY = "neo.dismissedUsageWarnings";

/** Identifies one filling of one window, so a dismissal expires when it resets. */
function limitKey(executor, limit) {
  return `${executor}:${limit.key}:${limit.resets_at ?? "none"}`;
}

/* Storage is a convenience here, never a source of truth: it can be absent
   (server rendering in tests), empty (a fresh browser), or throw outright
   (Safari with site data blocked). Every path has to end with the warning
   *shown*, because failing open on a limit notice is the safe direction. */
function readDismissedLimits() {
  try {
    const raw = globalThis.localStorage?.getItem(DISMISSED_LIMITS_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((entry) => typeof entry === "string") : [];
  } catch {
    return [];
  }
}

function writeDismissedLimits(keys) {
  try {
    // Bounded: each entry dies with its window, but a long-lived browser should
    // not accumulate them without limit either.
    globalThis.localStorage?.setItem(DISMISSED_LIMITS_KEY, JSON.stringify(keys.slice(-40)));
  } catch {
    /* A browser that will not store this still renders the dismissal for now. */
  }
}

/** " -- resets in 2h", when the window said when. Relative, because the question
    behind a limit warning is "how long until I can carry on", not "at what time". */
function resetPhrase(epochSeconds) {
  if (typeof epochSeconds !== "number") return "";
  const remaining = Math.round(epochSeconds * 1000 - Date.now());
  if (remaining <= 0) return "";
  const minutes = Math.round(remaining / 60000);
  if (minutes < 60) return ` (resets in ${Math.max(1, minutes)}m)`;
  const hours = Math.round(minutes / 60);
  return hours < 24 ? ` (resets in ${hours}h)` : ` (resets in ${Math.round(hours / 24)}d)`;
}

/** Attaching files reads the same in both modes, so it is written once. */
function AttachFilesAction({ attaching, onPick }) {
  return (
    <button
      type="button"
      className="composer-menu-action chat-attach-button"
      onClick={onPick}
      disabled={attaching}
      title="Add files"
      aria-label="Add files"
    >
      <span>{attaching ? "Adding files" : "Add files"}</span>
    </button>
  );
}

/** A shrinking bracket -- the closest glyph to "make this smaller". */
function CompactIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M9 5H5v4" />
      <path d="m5 5 6 6" />
      <path d="M15 19h4v-4" />
      <path d="m19 19-6-6" />
    </svg>
  );
}

/** Compacting reads the same in both modes, so it is written once, like AttachFilesAction. */
function CompactConversationAction({ compacting, disabled, onCompact }) {
  return (
    <button
      type="button"
      className="composer-menu-action chat-compact-button"
      onClick={onCompact}
      disabled={disabled || compacting}
      title="Summarize older messages to reduce context window usage."
      aria-label={compacting ? "Shortening this conversation" : "Shorten this conversation"}
    >
      <span>{compacting ? "Shortening" : "Shorten this conversation"}</span>
    </button>
  );
}

/** m:ss, which is how long a dictation is ever worth showing. */
function formatDictationTime(seconds) {
  const whole = Math.max(0, Math.floor(seconds ?? 0));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

/** A microphone, drawn to sit beside the paperclip rather than to be noticed. */
function MicrophoneIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="9" y="2" width="6" height="12" rx="3" />
      <path d="M5 11a7 7 0 0 0 14 0" />
      <path d="M12 18v4" />
    </svg>
  );
}

/**
 * Dictation, in the slot the send button occupies while there is nothing to send.
 *
 * It used to be a row in the "+" menu, which put the microphone two clicks away and
 * behind a popover -- and put it there permanently, next to things you do once a
 * conversation. Speaking is not that: it is one of the two ways to fill the composer,
 * so it belongs where the other one ends. The slot was free for the asking, because a
 * send button with nothing to send has never done anything: `handleSendMessage`
 * returns on an empty prompt, and attachments alone cannot be sent either.
 *
 * When speech recognition is installed but its model is not downloaded, this opens the
 * settings screen instead of recording. An unset-up capability is a task, not a
 * choice, and every other control here takes effect the moment it is pressed.
 */
/**
 * The recording clock and level bar: the only part of the composer that moves
 * with the microphone. It reads the hook's meter store directly, so a level
 * tick re-renders these two spans and nothing above them. A plain
 * `{ seconds, level }` (what tests pass) still renders the same markup.
 */
const NO_METER = Object.freeze({ subscribe: () => () => {}, getSnapshot: () => null });
function DictationMeter({ dictation }) {
  const meter = dictation.meter ?? NO_METER;
  // The third argument is the server snapshot: static rendering requires it.
  const live = useSyncExternalStore(meter.subscribe, meter.getSnapshot, meter.getSnapshot);
  const seconds = live ? live.seconds : dictation.seconds;
  const level = live ? live.level : dictation.level;
  return (
    <>
      <span className="composer-dictation-time">{formatDictationTime(seconds)}</span>
      <span
        className="composer-dictation-level"
        aria-hidden="true"
        style={{ "--level": Math.min(1, (level ?? 0) * 6) }}
      />
    </>
  );
}

/** What is going on while somebody talks with Neo, and what they can say now. */
export function talkSays({ phase, reading, asking, generating }) {
  if (phase === "opening") return "Opening the microphone…";
  if (phase === "waiting") return "Click anywhere to begin talking";
  if (phase === "hearing") return "Listening";
  if (phase === "understanding") return "Writing down what you said…";
  if (asking) return "Neo needs your yes. Only a button can give it.";
  if (reading) return "Reading aloud. Just speak to interrupt.";
  if (generating) return "Neo is working. Say “stop”, or what to do differently.";
  return "Listening. It goes by itself when you pause.";
}

function DictateButton({ available, reason, message, recording, busy, talking, onDictate, onSetUp }) {
  /* The control always does something. Every unavailable state that a person can fix
     routes to the settings screen instead of being greyed out, because a disabled
     control that never says why is the thing the old menu entry got wrong. Only a
     browser that cannot record at all -- no secure context, no AudioWorklet -- is
     genuinely inert, and nothing in Neo can change that. It still renders in that
     case, carrying the reason in its title: the slot held a disabled button when the
     composer was empty before this, so nothing is lost by it, and a microphone that
     vanishes on some machines is harder to explain than one that is dimmed. */
  const setUpStates = ["dependency_missing", "model_not_downloaded", "model_downloading", "disabled"];
  const needsSetUp = !available && setUpStates.includes(reason);
  const inert = !available && !needsSetUp;

  const hint = {
    dependency_missing: "Voice setup required",
    model_not_downloaded: "Download voice model",
    model_downloading: "Downloading voice model…",
    disabled: "Turn on voice input",
  }[reason];

  const label = talking ? "End hands-free" : recording ? "Stop dictation" : busy ? "Transcribing…" : "Dictate";

  return (
    <button
      type="button"
      className={`send-button chat-dictate-button${recording ? " is-recording" : ""}`}
      onClick={needsSetUp ? onSetUp : onDictate}
      data-preload={needsSetUp ? "voice" : undefined}
      disabled={busy || inert}
      /* The idle tooltip explains the feature; once it is running the tooltip has to
         say what pressing it does now, or it describes the button you are no longer
         looking at. Unavailable states say why instead, which is the more useful
         sentence when the press is going to open settings. */
      title={
        available
          ? recording || busy
            ? label
            : "Speak instead of typing. The text lands here for you to check."
          : message
      }
      /* The hint is the accessible name's second half, not decoration: a screen-reader
         user gets "Dictate, voice setup required" rather than an unexplained button.
         There is no visible label any more -- the slot is 40px square -- so this and
         the title are the only things carrying the state. */
      aria-label={needsSetUp ? `${label}, ${hint}` : label}
      aria-pressed={recording}
    >
      <MicrophoneIcon />
    </button>
  );
}

/** From the Mac's small window, which has no microphone: on in the browser, listening already. */
function talkInBrowser(chatId) {
  const here = chatId ? `/chats/${chatId}` : "/";
  api.deskTalk(chatId).then(({ open }) => { openOutside(open); putAway(); }).catch(() => openOutside(here));
}

function SubmitArrowIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 19V5" />
      <path d="m5 12 7-7 7 7" />
    </svg>
  );
}

/**
 * Which engines the picker may offer, and what each is called there.
 *
 * Only the ones that are actually usable -- installed, signed in, switched on.
 * An engine you have not signed in to is not a choice you are declining to
 * make, it is a task, and this control cannot do tasks: every other row in the
 * menu takes effect the moment it is picked, and one that instead opened a
 * browser and waited on a sign-in was the odd one out. Signing in lives in
 * Settings > Engines now, and this offers what that produced.
 *
 * The one engine offered regardless is the one this chat is *already* running
 * on. A stored executor whose CLI has since signed out or been switched off
 * would otherwise leave the select with no matching option, and a select with
 * no match silently shows its first -- telling someone their chat is on Neo
 * when the next turn will be refused. So it is offered, carrying `available:
 * false`; the composer states that in a line of its own underneath rather than
 * in the label, because the chip truncates at 160px and "Claude Code - not
 * con..." is not a thing anyone should have to finish in their head.
 *
 * Exported as a plain function because the rule is the whole point of the
 * control, and the frontend suite renders to static markup with no way to fire
 * a change event at it.
 */
export function engineOptions(executor = "neo", externalAgents = []) {
  const options = [{ id: "neo", name: "Neo", available: true }];
  // Neo's choice between the person's own plans. Offered once there is a plan to choose;
  // always usable, because Neo does the task itself when no plan can.
  if (executor === "auto" || externalAgents.some((agent) => agent.available)) {
    options.push({ id: "auto", name: "Automatic", available: true });
  }
  for (const agent of externalAgents) {
    if (agent.available || agent.id === executor) {
      options.push({ id: agent.id, name: agent.name, available: Boolean(agent.available) });
    }
  }
  // A chat can carry an executor Neo no longer detects at all -- the CLI was
  // removed, or the profile was moved to another machine. Naming it is still
  // more honest than showing "Neo".
  if (executor !== "neo" && !options.some((option) => option.id === executor)) {
    options.push({ id: executor, name: executor, available: false });
  }
  return options;
}

/**
 * One engine's entry in a per-engine settings map, set or cleared.
 *
 * Both the Model and the Effort chip patch their whole map with one key
 * changed, which keeps the endpoint free of merge semantics only this caller
 * needs. Clearing *removes* the key rather than storing "", so "leave the CLI
 * alone" has exactly one representation and cannot reach an adapter as an empty
 * flag value.
 */
export function withEngineSetting(current, executor, value) {
  const next = { ...(current || {}) };
  if (value) next[executor] = value;
  else delete next[executor];
  return next;
}

/** Ways to begin: what the button says, and the words it puts in the box. */
const OPENINGS = [
  ["Write an email", "Write a short email to "],
  ["Explain something", "Explain how "],
  ["Plan a weekend", "Plan a weekend in "],
  ["Look something up", "Look up "],
  ["Remember something", "Remember that I "],
];

/**
 * The composer is one solid object in front of the scene: the message first,
 * and under it what the next turn will be on the left, who answers and send on
 * the right.
 */
const NOW_KEYS = /Mac|iPhone|iPad/.test(globalThis.navigator?.platform || "") ? "⌘ Enter" : "Ctrl+Enter";

/**
 * Memoized: NeoApp hands it stable handler wrappers (`composerActions`) and
 * memoized derived values, so it re-renders for what it shows -- the draft, the
 * chips, a running turn -- and not for a streamed token or an unrelated click.
 */
export const ChatComposer = memo(function ChatComposer({
  //: Nothing said yet: the box stands in the scene and offers ways to begin.
  home = false,
  value,
  onChange,
  onSubmit,
  llms,
  llmId,
  onLlmChange,
  mode,
  onModeChange,
  agentDefinitions,
  selectedAgentDefinitionId,
  onAgentDefinitionChange,
  repos = [],
  selectedRepoId,
  chatId,
  guest,
  onCopyShown,
  onCombined,
  onUseComments,
  onRepoChange,
  agentMode = "normal",
  onAgentModeChange,
  executor = "neo",
  onExecutorChange,
  externalAgents = [],
  onOpenEngineSettings,
  engineModels = null,
  externalModel = "",
  onExternalModelChange,
  externalEffort = "",
  onExternalEffortChange,
  effort = "low",
  onEffortChange = () => {},
  //: True once a Low reply from the chosen model reasoned anyway (see chatEffort.js).
  effortAlwaysReasons = false,
  onOpenFolder,
  folderAttaching = false,
  onOpenToolsPanel,
  onOpenSkillsPanel,
  onOpenUsagePanel,
  onOpenDisclosurePicker,
  onOpenDisclosureGrants,
  onClearDisclosure,
  disclosureSource = null,
  //: What /api/voice/status said, and the dictation state machine driving it.
  //: Passed in rather than owned here so the composer stays a rendering component
  //: and a test can put it in any state without a microphone.
  voice = null,
  dictation = null,
  //: Talking without hands (see useTalk.js), and whether an answer is being read aloud.
  talk = null,
  reading = false,
  //: Whether Neo waits for a yes.
  asking = false,
  onDictate,
  onOpenVoiceSettings,
  //: Windows of the active engine that are close to or past their limit. Passed
  //: in rather than fetched here so the composer stays a rendering component,
  //: and so a test can hand it a warning without a server.
  usageWarnings = [],
  //: Why Neo cannot answer yet and what to press: { text, action }, or null.
  modelNotice = null,
  onOpenLocalSetup,
  onOpenAiSettings,
  agentMessage,
  attachments = [],
  images = [],
  onAttachFiles,
  onRemoveAttachment,
  attaching = false,
  dropping = false,
  attachError = "",
  /* Something to know about the text that came along, or did not. */
  askNote = "",
  generating = false,
  onStop,
  stopping = false,
  //: What was written ahead while Neo works: { messages, held }, or null.
  ahead = null,
  //: What "send now" does to what is running, in words.
  nowMeans = "",
  onSubmitNow,
  onAheadChange,
  onAheadRemove,
  onAheadNow,
  onAheadFirst,
  onAheadGo,
  onCarryOn,
  onCompactConversation,
  compacting = false,
  //: The person's saved prompts, or null until they have been read.
  prompts = null,
  onPromptUsed,
  onOpenPrompts,
  //: Asks what is in the box on the side; null where there is no conversation to ask about.
  onAside = null,
  //: The open window with a question on the side, over the box.
  aside = null,
  onComposerReady,
  //: Focusing the box is a sign a message is coming: read its prompt ahead.
  onComposerFocus,
}) {
  const folderCopy = useFolderCopy(guest ? null : chatId, selectedRepoId, generating, onCombined, onUseComments);
  useLayoutEffect(() => {
    onCopyShown?.({ chatId, id: folderCopy.id });
  }, [chatId, folderCopy.id, onCopyShown]);
  const textareaRef = useRef(null);
  //: Where the caret should land once a programmatic edit has been rendered.
  //: The textarea is controlled, so the new value only exists after React has
  //: put it there, and setting the selection before that moves it in the old one.
  const pendingCaretRef = useRef(null);
  const usePromptRef = useRef(null);
  const attachInputRef = useRef(null);
  // Everything the run needs but the objective itself lives behind the "+":
  // repo, permission mode, agent, and whatever the clip attaches.
  // Both read off the capability contract the API returns, so the interface
  // never asserts an enforcement the CLI does not provide.
  const activeExecutor = externalAgents.find((agent) => agent.id === executor) || null;
  const toolTogglesApply = !activeExecutor || activeExecutor.capabilities?.tool_denylist !== false;
  const engineChoices = engineOptions(executor, externalAgents);
  // The engine this chat would actually run on, and whether it still can. A
  // chat outlives the engine it was pointed at -- the CLI signs out, or the
  // profile switch goes off -- and that has to be said before the next turn is
  // refused, not after.
  const activeChoice = engineChoices.find((choice) => choice.id === executor);
  const engineBroken = Boolean(activeChoice) && !activeChoice.available;
  // An external engine answers on its own model, so Neo's LLM picker is not
  // choosing anything on an agent turn -- it would be a control whose value the
  // turn ignores, sitting where the answer's author is named. It comes back the
  // moment the turn would be Neo's again, which is either mode.
  // Automatic is not one engine: it has no model of its own to set, and Neo's model is the
  // one that steps in when every plan is used up.
  const externalEngine = mode === "agent" && executor !== "neo" && executor !== "auto";
  // A recording is running, or the take it produced is still being transcribed.
  // Either way dictation owns the send slot -- see the note where that is chosen.
  const dictating = Boolean(dictation?.recording || dictation?.busy);
  // Whether anything beyond Neo is genuinely connected, which decides whether
  // the line below the picker is an invitation or a way back to the panel.
  const hasConnectedEngine = externalAgents.some((agent) => agent.available);
  const [menuOpen, setMenuOpen] = useState(false);
  /* Which limit warnings have been waved away. Keyed by the window's *reset
     time*, not just its name, so dismissing is an acknowledgement of this
     window rather than a permanent mute: once the allowance resets and fills up
     again, that is news, and the warning comes back on its own. Persisted so a
     page reload does not resurrect something already dealt with. */
  const [dismissedLimits, setDismissedLimits] = useState(readDismissedLimits);
  const liveWarnings = usageWarnings.filter(
    (limit) => !dismissedLimits.includes(limitKey(executor, limit)),
  );

  function dismissLimit(limit) {
    const next = [...dismissedLimits, limitKey(executor, limit)];
    setDismissedLimits(next);
    writeDismissedLimits(next);
  }

  useLayoutEffect(() => {
    const at = pendingCaretRef.current;
    if (at === null) return;
    pendingCaretRef.current = null;
    textareaRef.current?.setSelectionRange(at.start ?? at, at.end ?? at);
  }, [value]);

  /* The keyboard needs to put the caret in here, and the DOM node is nobody
     else's business. Rather than forwarding a ref through a component that
     already takes thirty props, the composer hands out the three things anyone
     outside it actually needs, once, on mount. Every method reports whether it
     did anything, so a command declines instead of swallowing the key when
     there is no composer on screen. */
  useEffect(() => {
    if (typeof onComposerReady !== "function") return undefined;

    onComposerReady({
      focus(where = "caret") {
        const node = textareaRef.current;
        if (!node) return false;
        node.focus();
        const end = node.value.length;
        if (where === "end") node.setSelectionRange(end, end);
        else if (where === "start") node.setSelectionRange(0, 0);
        else if (where === "after") {
          const at = Math.min((node.selectionStart ?? end) + 1, end);
          node.setSelectionRange(at, at);
        }
        return true;
      },
      newLine() {
        const node = textareaRef.current;
        if (!node || typeof onChange !== "function") return false;
        node.focus();
        pendingCaretRef.current = (value ?? "").length + 1;
        onChange(`${value ?? ""}\n`);
        return true;
      },
      /* Where the caret is, so dictation can put words there rather than at the end.
         Returns null rather than a guess when there is no composer on screen. */
      selection() {
        const node = textareaRef.current;
        if (!node) return null;
        return { start: node.selectionStart ?? 0, end: node.selectionEnd ?? 0 };
      },
      /* Insert at the caret, replacing whatever is selected -- the same thing typing
         would do. Spacing is decided by insertion.js, which knows what sits either
         side; the caller passes bare text. */
      insert(text) {
        const node = textareaRef.current;
        if (!node) return false;
        return this.replaceRange(
          { start: node.selectionStart ?? 0, end: node.selectionEnd ?? 0 },
          text,
        );
      },
      /* Replace a span, which is how each partial refines the one before it. Written
         through onChange with the caret parked in pendingCaretRef, exactly as newLine
         does, because the textarea is controlled and setting selection before React
         has re-rendered would land in the wrong place. */
      replaceRange(range, text) {
        const node = textareaRef.current;
        if (!node || typeof onChange !== "function") return false;
        const next = replaceRange(value ?? "", range, text);
        pendingCaretRef.current = next.caret;
        onChange(next.value);
        return next.range;
      },
      /* After what is there, as a paragraph of its own. */
      append(text) {
        const node = textareaRef.current;
        if (!node || typeof onChange !== "function") return false;
        const next = [(value ?? "").trimEnd(), text].filter(Boolean).join("\n\n");
        node.focus();
        pendingCaretRef.current = next.length;
        onChange(next);
        return true;
      },
      use: (prompt) => usePromptRef.current(prompt),
      openAttach() {
        if (!attachInputRef.current) return false;
        attachInputRef.current.click();
        return true;
      },
      isEmpty() {
        return (value ?? "").trim() === "";
      },
    });
    return () => onComposerReady(null);
  }, [onComposerReady, onChange, value]);
  // Which attached image is open full-screen, or -1 for none.
  const [zoomedImage, setZoomedImage] = useState(-1);
  const menuRef = useRef(null);
  const menuButtonRef = useRef(null);

  const resizeComposer = useCallback(() => {
    const textarea = textareaRef.current;
    if (!textarea) {
      return;
    }

    const styles = window.getComputedStyle(textarea);
    const maxHeight = Number.parseFloat(styles.getPropertyValue("--composer-max-height"));
    const minHeight = Number.parseFloat(styles.getPropertyValue("--composer-min-height"));
    const viewportMax = Math.max(132, Math.floor(window.innerHeight * 0.34));
    const boundedMax = Math.min(Number.isFinite(maxHeight) ? maxHeight : 224, viewportMax);
    const boundedMin = Number.isFinite(minHeight) ? minHeight : 42;

    textarea.style.height = "auto";
    textarea.style.overflowY = "hidden";
    const contentHeight = textarea.scrollHeight;
    const nextHeight = Math.min(Math.max(contentHeight, boundedMin), boundedMax);
    textarea.style.height = `${nextHeight}px`;
    textarea.style.overflowY = contentHeight > nextHeight ? "auto" : "hidden";
  }, []);

  useLayoutEffect(() => {
    resizeComposer();
  }, [resizeComposer, value]);

  useEffect(() => {
    window.addEventListener("resize", resizeComposer);
    return () => window.removeEventListener("resize", resizeComposer);
  }, [resizeComposer]);

  // The menu is a popover, so it closes the way one is expected to: escape, or a
  // click anywhere that is not the menu or the button that opened it.
  useEffect(() => {
    if (!menuOpen) {
      return undefined;
    }

    function onPointerDown(event) {
      if (menuRef.current?.contains(event.target) || menuButtonRef.current?.contains(event.target)) {
        return;
      }
      setMenuOpen(false);
    }

    // Escape goes through the dialog stack rather than a listener of this
    // popover's own. Two reasons: a popover opened over a dialog closes only
    // itself, and the keyboard engine stands down whenever anything is on that
    // stack, so one Escape cannot both close this and blur the composer.
    const releaseEscape = registerModal(() => {
      setMenuOpen(false);
      menuButtonRef.current?.focus();
    });

    document.addEventListener("mousedown", onPointerDown);
    return () => {
      releaseEscape();
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [menuOpen]);

  // Mode switches carry no context with them, so a menu left open would be
  // showing another mode's controls.
  useEffect(() => {
    setMenuOpen(false);
  }, [mode]);

  // Something selected in another app came along, and nothing is said about it yet.
  const forText = !value.trim() && !generating && attachments.some((file) => file.selected);
  const [atOnce, setAtOnce] = useState("");
  const formRef = useRef(null);
  useEffect(() => {
    if (!atOnce) return;
    setAtOnce("");
    if (value === atOnce) formRef.current?.requestSubmit();
  }, [atOnce, value]);
  function sendAtOnce(text) {
    onChange(text);
    setAtOnce(text);
  }

  // A "/" in an empty message brings up the saved prompts, until Escape puts them away.
  const [promptAt, setPromptAt] = useState(0);
  const [promptsAway, setPromptsAway] = useState(false);
  const asked = prompts && !promptsAway ? matching(prompts, value) : null;
  const choices = asked && (asked.length || value === "/") ? asked : null;
  const promptsId = useId();
  useEffect(() => {
    setPromptAt(0);
    if (!value?.startsWith("/")) setPromptsAway(false);
  }, [value]);
  function usePrompt(prompt) {
    pendingCaretRef.current = firstBlank(prompt.text) ?? prompt.text.length;
    onChange(prompt.text);
    textareaRef.current?.focus();
    onPromptUsed?.(prompt);
  }
  usePromptRef.current = usePrompt;
  /** Whether the key was for the list. */
  function promptKey(event) {
    if (!choices || event.nativeEvent?.isComposing) return false;
    if (event.key === "Escape") setPromptsAway(true);
    else if (!choices.length || event.shiftKey || event.metaKey || event.ctrlKey || event.altKey) return false;
    else if (event.key === "ArrowDown") setPromptAt((promptAt + 1) % choices.length);
    else if (event.key === "ArrowUp") setPromptAt((promptAt + choices.length - 1) % choices.length);
    else if (event.key === "Enter" || event.key === "Tab") usePrompt(choices[Math.min(promptAt, choices.length - 1)]);
    else return false;
    event.preventDefault();
    event.stopPropagation();
    return true;
  }

  function askAside() {
    setMenuOpen(false);
    onChange("");
    onAside(value.trim());
  }

  // A way to begin is the first words of a message, never a message of its own.
  function begin(text) {
    pendingCaretRef.current = text.length;
    onChange(text);
    textareaRef.current?.focus();
  }

  return (
    <div className={`chat-input-wrap ${mode === "agent" ? "agent-mode" : "chatbot-mode"}${home ? " is-home" : ""}`}>
      {aside}
      {folderCopy.line}
      <div className={`chat-input-shell${dropping ? " is-dropping" : ""}`}>
        {dropping ? <p className="composer-drop" role="status">Let go to add it to your message</p> : null}
        {images.length > 0 ? (
          <div className="chat-attachments chat-attachment-images">
            {images.map((item, position) => (
              <span className="chat-attachment-image" key={item.id}>
                <button
                  type="button"
                  className="chat-attachment-open"
                  onClick={() => setZoomedImage(position)}
                  title={`${item.title || "Pasted image"} (click to enlarge)`}
                  aria-label={`Enlarge ${item.title || "image"}`}
                >
                  <img
                    src={api.galleryThumbnailUrl(item.id)}
                    alt={item.title || "Pasted image"}
                  />
                </button>
                <button
                  type="button"
                  className="chat-attachment-remove"
                  onClick={() => onRemoveAttachment?.(item.id)}
                  aria-label={`Remove ${item.title || "image"}`}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        ) : null}
        {zoomedImage >= 0 && images[zoomedImage] ? (
          <ImageLightbox
            images={images.map((item) => ({
              id: item.id,
              title: item.title || "",
              alt: item.alt_text || item.title || "Pasted image",
            }))}
            index={zoomedImage}
            onIndexChange={setZoomedImage}
            onClose={() => setZoomedImage(-1)}
          />
        ) : null}
        {attachments.length > 0 ? (
          <div className="chat-attachments">
            {attachments.map((file) => {
              const state = fileState(file, formatFileSize(file.size_bytes));
              return (
                <span className={`chat-attachment${state.problem ? " has-problem" : ""}${file.selected ? " is-words" : ""}`} key={file.id}>
                  <span className="chat-attachment-name">
                    {file.metadata?.relative_path || file.display_name}
                  </span>
                  <small role={state.busy || state.problem ? "status" : undefined}>{state.text}</small>
                  <button
                    type="button"
                    onClick={() => onRemoveAttachment?.(file.id)}
                    aria-label={`Remove ${file.display_name}`}
                  >
                    ×
                  </button>
                </span>
              );
            })}
          </div>
        ) : null}
        {attachError ? (
          <div className="chat-attach-error">{attachError}</div>
        ) : null}
        {askNote ? (
          <div className="composer-usage-warning"><span><span role="status">{askNote}</span></span></div>
        ) : null}
        {/* Above the form rather than inside the "+" menu, because a warning
            nobody sees until they open a menu is not a warning. This is the one
            thing about a limit worth saying before a turn is sent: the run is
            going to stop, and roughly when the window frees up. The panel behind
            the menu carries the rest. */}
        {modelNotice && !externalEngine ? (
          <div className="composer-usage-warning">
            <span>
              <span role="status">{modelNotice.text}</span>
              {modelNotice.action ? <button type="button" className="composer-notice-action" onClick={modelNotice.open || onOpenLocalSetup}>{modelNotice.action}</button> : null}
            </span>
          </div>
        ) : mode === "agent" && !externalEngine ? <FeatureNotice feature="agent" model={llmId} onOpen={onOpenAiSettings} /> : null}
        {externalEngine && liveWarnings.length ? (
          <div className="composer-usage-warning">
            {liveWarnings.map((limit) => (
              <span key={limit.key}>
                <span>
                  {activeExecutor?.name || "This engine"}
                  {limit.severity === "exhausted"
                    ? ` has used all of its ${limit.title.toLowerCase()} limit`
                    : ` is at ${Math.round(limit.used_percent)}% of its ${limit.title.toLowerCase()} limit`}
                  {resetPhrase(limit.resets_at)}
                </span>
                <button
                  type="button"
                  className="composer-usage-dismiss"
                  onClick={() => dismissLimit(limit)}
                  title="Hide this until the window resets"
                  aria-label="Dismiss usage warning"
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        ) : null}
        {/* The button in the send slot says *that* a recording is running; this says
            how it is going. The elapsed time matters because transcription has a
            ceiling, the level meter is the only way to catch a microphone muted at the
            operating system level, and Cancel is the exit the button does not offer --
            stopping keeps the take, and somebody who mis-spoke wants it dropped. */}
        {dictation?.recording || dictation?.busy || talk?.on ? (
          <div
            className={`composer-dictation${dictation?.nearLimit ? " is-near-limit" : ""}`}
            /* Announced, because the visual cue for "your microphone is open" is a
               coloured dot, and that is exactly the cue a screen-reader user does not
               get. Polite rather than assertive: it should not interrupt speech
               already in progress. */
            role="status"
            aria-live="polite"
          >
            <span className="composer-dictation-dot" aria-hidden="true" />
            <span className="composer-dictation-label">
              {talk?.on ? talkSays({ phase: talk.phase, reading, asking, generating })
                : dictation.busy ? "Transcribing…" : "Listening"}
            </span>
            {talk?.on ? (
              <>
                {talk.phase === "opening" || talk.phase === "waiting" ? null : <DictationMeter dictation={talk} />}
                {reading ? (
                  <button type="button" className="composer-dictation-stop" onClick={stopReading}>Skip</button>
                ) : null}
                <button type="button" className="composer-dictation-stop" onClick={talk.end}>End</button>
              </>
            ) : dictation.recording ? (
              <>
                <DictationMeter dictation={dictation} />
                {talk ? (
                  <button type="button" className="composer-dictation-stop" onClick={talk.begin}
                    title="Neo sends what you say when you pause, reads the answer aloud and listens again.">
                    Hands-free
                  </button>
                ) : null}
                <button type="button" className="composer-dictation-stop" onClick={dictation.stop}>
                  Stop
                </button>
                <button type="button" className="composer-dictation-cancel" onClick={dictation.cancel}>
                  Cancel
                </button>
              </>
            ) : null}
          </div>
        ) : null}
        {(talk?.error ?? dictation?.error) ? (
          /* An error nobody is told about is an error that reads as the feature
             silently not working. */
          <div className="composer-dictation-error" role="alert">
            <span>
              {(talk?.error ?? dictation.error).message}
              {(talk?.error ?? dictation.error).remedy ? ` ${(talk?.error ?? dictation.error).remedy}` : ""}
            </span>
            <button
              type="button"
              className="composer-usage-dismiss"
              onClick={talk?.error ? talk.dismissError : dictation.dismissError}
              aria-label="Dismiss"
            >
              ×
            </button>
          </div>
        ) : null}
        {ahead?.messages.length || (ahead?.usedUp && !generating) ? (
          <WaitingMessages
            messages={ahead.messages}
            held={ahead.held}
            usedUp={generating ? null : ahead.usedUp}
            working={generating}
            nowMeans={nowMeans}
            onChange={onAheadChange}
            onRemove={onAheadRemove}
            onNow={onAheadNow}
            onFirst={onAheadFirst}
            onGo={onAheadGo}
            onCarryOn={onCarryOn}
          />
        ) : null}
        <form ref={formRef} className="chat-input-form" onSubmit={onSubmit}>
          {forText || (home && mode !== "agent" && !SMALL && !value.trim()) ? (
            <div className="composer-openings" role="group" aria-label={forText ? "What to do with it" : "Ways to begin"}>
              {(forText ? FOR_A_TEXT : OPENINGS).map(([label, text, whole]) => (
                <button type="button" key={label} onClick={() => (whole ? sendAtOnce(text) : begin(text))}>{label}</button>
              ))}
            </div>
          ) : null}
          {choices ? (
            <PromptChoices id={promptsId} prompts={choices} at={promptAt} onAt={setPromptAt} onPick={usePrompt} onOpen={onOpenPrompts} />
          ) : null}
          <textarea
            ref={textareaRef}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            aria-controls={choices ? promptsId : undefined}
            aria-activedescendant={choices?.length ? `${promptsId}-${promptAt}` : undefined}
            placeholder={
              generating
                ? "Write the next message"
                : mode === "agent"
                  ? "What should Neo do?"
                  : "Message Neo"
            }
            rows={1}
            onFocus={onComposerFocus}
            onKeyDown={(event) => {
              /* Dictation owns both keys while it runs. Escape cancels it rather
                 than blurring the box, and Enter finishes it *without sending* --
                 finalising and then submitting would put a variable pause between
                 the keypress and the message, and would send text the user never
                 got to read, which is the one thing this feature must not do.
                 Handled here rather than through the modal stack: the keyboard
                 engine goes inert whenever anything is on that stack, which would
                 disable the very shortcut needed to stop. */
              if (promptKey(event)) return;
              if (talk?.on && event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                talk.end();
                return;
              }
              if (dictation?.recording) {
                if (event.key === "Escape") {
                  event.preventDefault();
                  event.stopPropagation();
                  dictation.cancel();
                  return;
                }
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  dictation.stop();
                  return;
                }
              }
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                // With Command or Ctrl it does not wait its turn: it is for what is running now.
                if (generating && (event.metaKey || event.ctrlKey)) onSubmitNow?.(event);
                else event.currentTarget.form?.requestSubmit();
              }
            }}
            /* Ctrl+V is how a screenshot actually arrives. Without this the
               only way in is the file picker, which means saving the capture
               to disk first. */
            onPaste={(event) => {
              const pasted = Array.from(event.clipboardData?.items ?? [])
                .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
                .map((item) => item.getAsFile())
                .filter(Boolean);
              if (!pasted.length) return;
              event.preventDefault();
              onAttachFiles?.(pasted);
            }}
          />
          <div className="composer-foot">
            {/* What the next turn will be, kept away from the button that sends
                it: the choice is made before typing, the send after it. */}
            <div className="composer-choice-group">
              <div className="composer-tools">
                <input
                  ref={attachInputRef}
                  type="file"
                  multiple
                  hidden
                  onChange={(event) => {
                    const picked = Array.from(event.target.files || []);
                    event.target.value = "";
                    if (picked.length) onAttachFiles?.(picked);
                  }}
                />
                <button
                  ref={menuButtonRef}
                  type="button"
                  className={`composer-tool composer-menu-button${menuOpen ? " is-open" : ""}`}
                  onClick={() => setMenuOpen((open) => !open)}
                  aria-expanded={menuOpen}
                  aria-haspopup="true"
                  aria-controls="composer-menu"
                  aria-label={menuOpen ? "Close the composer menu" : "Open the composer menu"}
                  title="More"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M12 5v14" />
                    <path d="M5 12h14" />
                  </svg>
                </button>
                <div
                  ref={menuRef}
                  id="composer-menu"
                  className="composer-menu"
                  aria-label="Composer options"
                  hidden={!menuOpen}
                >
                  {mode === "agent" ? (
                    <>
                      <label className="agent-chip">
                        <span className="agent-chip-label">Folder</span>
                        <select disabled={folderCopy.active} value={selectedRepoId} onChange={(event) => onRepoChange(event.target.value)}
                          aria-label="Folder for this task"
                          title="The folder tasks in this chat work on. Without one Neo can still search, look things up and remember.">
                          <option value="">None</option>
                          {repos.map((repo) => <option key={repo.id} value={repo.id}>{repo.name}</option>)}
                        </select>
                      </label>
                      {!guest && (folderCopy.active || repos.some((repo) => repo.id === selectedRepoId && repo.access === "live"))
                        ? folderCopy.menu(() => setMenuOpen(false)) : null}
                      <label className="agent-chip">
                        <span className="agent-chip-label">Permission</span>
                        <select value={agentMode} onChange={(event) => onAgentModeChange(event.target.value)}
                          aria-label="Permission">
                          <option value="plan">Only make a plan</option>
                          <option value="normal">Ask first</option>
                          <option value="auto">Do it without asking</option>
                        </select>
                      </label>
                      <label className="agent-chip">
                        <span className="agent-chip-label">Done by</span>
                        <select value={executor} onChange={(event) => onExecutorChange(event.target.value)}
                          aria-label="Done by"
                          title="Who does the tasks in this chat. A coding app appears here once you have signed in to it in Settings, and runs on your own subscription in the chosen folder.">
                          {/* Only engines that would actually run the next turn.
                              Picking one here is a switch and nothing else -- no
                              sign-in, no browser, no waiting. */}
                          {engineChoices.map((choice) => (
                            <option key={choice.id} value={choice.id}>{choice.name}</option>
                          ))}
                        </select>
                      </label>
                      <button
                        type="button"
                        className={`composer-menu-action${engineBroken ? " is-broken" : ""}`}
                        onClick={() => {
                          setMenuOpen(false);
                          onOpenEngineSettings?.();
                        }}
                        /* Three jobs, one line. The picker no longer advertises
                           engines you cannot use, so this says they exist; it
                           points at the one place they are set up; and when the
                           engine this chat is on has stopped working, it says so
                           instead -- which is the only warning there would be. */
                        title="Sign in to a coding app so it can do tasks in this chat."
                      >
                        {engineBroken
                          ? `${activeChoice.name} is not connected. Set it up in Settings`
                          : hasConnectedEngine
                            ? "Manage coding apps in Settings"
                            : "Connect a coding app"}
                      </button>
                      {externalEngine ? (
                        <>
                          {/* Both chips work the same way: the empty value sends
                              no flag, so whatever the CLI is already configured
                              to use applies. That row is *named after the setting
                              it resolves to* rather than labelled "Default" --
                              the model the turn will run on is the useful thing
                              to read, and the word added nothing to it. */}
                          <label className="agent-chip">
                            <span className="agent-chip-label">Model</span>
                            <select
                              value={externalModel}
                              onChange={(event) => onExternalModelChange?.(event.target.value)}
                              aria-label="Select engine model"
                              title="Which model this engine runs on. The first entry is the one its own CLI configuration is set to."
                            >
                              <option value="">{engineModels?.default || "Automatic"}</option>
                              {(engineModels?.options || []).map((option) => (
                                <option key={option.id} value={option.id}>{option.id}</option>
                              ))}
                            </select>
                          </label>
                          <label className="agent-chip">
                            <span className="agent-chip-label">Effort</span>
                            <select
                              value={externalEffort}
                              onChange={(event) => onExternalEffortChange?.(event.target.value)}
                              aria-label="Select engine effort"
                              title="How hard this engine reasons before answering. The first entry is the level its own CLI configuration is set to."
                            >
                              <option value="">{engineModels?.effort_default || "Automatic"}</option>
                              {(engineModels?.efforts || []).map((level) => (
                                <option key={level} value={level}>{level}</option>
                              ))}
                            </select>
                          </label>
                        </>
                      ) : null}
                      <label className="agent-chip">
                        <span className="agent-chip-label">Role</span>
                        <select value={selectedAgentDefinitionId} onChange={(event) => onAgentDefinitionChange(event.target.value)}
                          aria-label="Role">
                          <option value="general">General</option>
                          {agentDefinitions.filter((agent) => agent.name !== "general").map((agent) => <option key={agent.id} value={agent.id}>{agent.display_name || agent.name}</option>)}
                        </select>
                      </label>
                      {executor === "auto" ? (
                        <p className="dialog-caption">
                          Neo uses the plan with the most left and moves on when one runs out.
                        </p>
                      ) : null}
                      {activeExecutor?.notes?.length ? (
                        /* Collapsed. The caveats are real and stay available in
                           full, but rendered open they were the largest thing in
                           the menu and the only thing that changed on success --
                           which made a working engine look like a broken one. */
                        <details className="agent-executor-note">
                          <summary>Runs under {activeExecutor.name}&apos;s own permissions</summary>
                          <span className="agent-executor-note-list">
                            {activeExecutor.notes.map((note) => (
                              <span key={note}>{note}</span>
                            ))}
                          </span>
                        </details>
                      ) : null}
                      <button
                        type="button"
                        className="composer-menu-action agent-folder-button"
                        data-preload="openFolder"
                        onClick={() => {
                          setMenuOpen(false);
                          onOpenFolder?.();
                        }}
                        disabled={folderAttaching || folderCopy.active}
                        title="Open a folder on this computer. The agent edits it directly."
                        aria-label={folderAttaching ? "Opening a folder" : "Open a folder"}
                      >
                        <span>{folderAttaching ? "Opening a folder" : "Open a folder"}</span>
                      </button>
                      <AttachFilesAction
                        attaching={attaching}
                        onPick={() => {
                          setMenuOpen(false);
                          attachInputRef.current?.click();
                        }}
                      />
                      <button type="button" className="composer-menu-action" data-preload="prompts"
                        onClick={() => {
                          setMenuOpen(false);
                          onOpenPrompts?.();
                        }}>
                        Saved prompts
                      </button>
                      {onAside ? (
                        <button type="button" className="composer-menu-action" data-preload="aside" onClick={askAside}
                          title="A quick question about this chat that does not become part of it">
                          Ask on the side
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className="composer-menu-action agent-tools-button"
                        data-preload="chatTools"
                        onClick={() => {
                          setMenuOpen(false);
                          onOpenToolsPanel?.();
                        }}
                        /* Not disabled when it does not apply: the toggles still
                           govern Neo's own turns in this chat, and a dead control
                           would misrepresent that. What changes is the label, so
                           the limit is stated rather than discovered. */
                        title={
                          toolTogglesApply
                            ? "Choose which tools the agent can use in this chat, or add a new one."
                            : `${activeExecutor?.name || "This engine"} manages its own tools, so these toggles apply to Neo's turns only.`
                        }
                        aria-label="Tools"
                      >
                        <span>{toolTogglesApply ? "Tools" : "Tools (Neo turns only)"}</span>
                      </button>
                      <button
                        type="button"
                        className="composer-menu-action agent-skills-button"
                        data-preload="skills"
                        onClick={() => {
                          setMenuOpen(false);
                          onOpenSkillsPanel?.();
                        }}
                        title="Choose which skills agent turns in this chat can use, or add a new one."
                        aria-label="Skills"
                      >
                        <span>Skills</span>
                      </button>
                      {externalEngine ? (
                        <button
                          type="button"
                          className="composer-menu-action"
                          onClick={() => {
                            setMenuOpen(false);
                            onOpenDisclosurePicker?.();
                          }}
                        >
                          <span>Add from Neo…</span>
                        </button>
                      ) : null}
                      {externalEngine ? (
                        <button type="button" className="composer-menu-action"
                          onClick={() => {
                            setMenuOpen(false);
                            onOpenDisclosureGrants?.();
                          }}>
                          Review shared context
                        </button>
                      ) : null}
                      {externalEngine && disclosureSource ? (
                        <button type="button" className="composer-menu-action"
                          onClick={onClearDisclosure}>
                          Remove shared {disclosureSource.kind === "note"
                            ? `note ${disclosureSource.title}` : `message #${disclosureSource.id}`}
                        </button>
                      ) : null}
                      {/* Hidden rather than disabled, which is the opposite of
                          the Tools button above -- and the difference is real. Tool
                          toggles still govern Neo's own turns when the engine
                          ignores them, so a dead control there would misrepresent
                          something that is happening. Here there is nothing behind
                          the button at all until a CLI is connected: usage is a
                          fact about the CLI that is signed in, and with none of
                          them signed in there is no allowance to report. */}
                      {hasConnectedEngine ? (
                        <button
                          type="button"
                          className="composer-menu-action agent-usage-button"
                        data-preload="usage"
                          onClick={() => {
                            setMenuOpen(false);
                            onOpenUsagePanel?.();
                          }}
                          title="How much of your coding app subscription is used."
                          aria-label="Usage"
                        >
                          <span>Usage</span>
                        </button>
                      ) : null}
                      <CompactConversationAction
                        compacting={compacting}
                        disabled={generating}
                        onCompact={() => {
                          setMenuOpen(false);
                          onCompactConversation?.();
                        }}
                      />
                    </>
                  ) : (
                    <>
                      <AttachFilesAction
                        attaching={attaching}
                        onPick={() => {
                          setMenuOpen(false);
                          attachInputRef.current?.click();
                        }}
                      />
                      <button type="button" className="composer-menu-action" data-preload="prompts"
                        onClick={() => {
                          setMenuOpen(false);
                          onOpenPrompts?.();
                        }}>
                        Saved prompts
                      </button>
                      {onAside ? (
                        <button type="button" className="composer-menu-action" data-preload="aside" onClick={askAside}
                          title="A quick question about this chat that does not become part of it">
                          Ask on the side
                        </button>
                      ) : null}
                      <CompactConversationAction
                        compacting={compacting}
                        disabled={generating}
                        onCompact={() => {
                          setMenuOpen(false);
                          onCompactConversation?.();
                        }}
                      />
                    </>
                  )}
                </div>
              </div>
              <div className="chat-mode-switch" role="tablist" aria-label="Interaction mode">
                <button type="button" role="tab" aria-selected={mode === "chatbot"}
                  className={mode === "chatbot" ? "active" : ""} onClick={() => onModeChange("chatbot")}>Chat</button>
                <button type="button" role="tab" aria-selected={mode === "agent"}
                  className={mode === "agent" ? "active" : ""} onClick={() => onModeChange("agent")}>Task</button>
              </div>
              {mode === "chatbot" ? (
                <label className="chat-answer-style">
                  <select value={effort} onChange={(event) => onEffortChange(event.target.value)}
                    aria-label="Choose answer style"
                    title={effortTooltip(effortAlwaysReasons)}>
                    <option value="low">Quick answer</option>
                    <option value="high">Detailed answer</option>
                  </select>
                </label>
              ) : null}
              {generating && onAside && value.trim() ? (
                <button type="button" className="ahead-word composer-aside" data-preload="aside" onClick={askAside}
                  title="Ask this now, without adding it to the chat">Ask on the side</button>
              ) : null}
            </div>
            <div className="composer-actions">
              {externalEngine ? null : (
              <div className="chat-llm-picker">
                <select
                  value={llmId || ""}
                  onChange={(event) => onLlmChange(event.target.value)}
                  aria-label="Choose which AI answers"
                >
                  {[["On this computer", true], ["Online, sent to another service", false]].map(([label, here]) => {
                    const group = llms.filter((llm) => llm.enabled && (llm.on_this_computer !== false) === here
                      && (llm.available !== false || llm.id === llmId));
                    return group.length ? (
                      <optgroup key={label} label={label}>
                        {group.map((llm) => <option key={llm.id} value={llm.id}>{modelName(llm)}{here ? " on this computer" : " online"}</option>)}
                      </optgroup>
                    ) : null;
                  })}
                </select>
              </div>
              )}
              {/* One slot, three jobs, in the order of what is happening rather than
                  of what is nominally the primary action.

                  A turn in flight outranks everything: it is stopped the same way
                  whichever kind it is, and the toggle opposite decides what the next
                  one does, not what this button is called.

                  Otherwise the slot follows the composer. Empty, it dictates -- a send
                  button with nothing to send was inert anyway, so this costs no
                  affordance and saves the microphone from living two clicks deep in a
                  menu. The first character that survives a trim turns it back into
                  send. Dictation in progress holds the slot regardless of what is in
                  the field, because the control that started a recording has to be the
                  one that stops it: text typed before dictating, or landing in the
                  field when a previous take transcribed, must not strand it. */}
              {generating ? (
                <button
                  type="button"
                  className="send-button stop-button"
                  onClick={onStop}
                  disabled={stopping}
                  aria-label="Stop generating"
                  title="Stop generating"
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <rect x="7" y="7" width="10" height="10" rx="1.5" />
                  </svg>
                </button>
              ) : null}
              {/* While something runs, words in the box get a send of their own beside Stop. */}
              {generating ? (value.trim() ? (
                <NeoButton type="submit" className="send-button"
                  aria-label="Send when Neo is done"
                  title={`Goes out when Neo is done. ${NOW_KEYS} sends it right away.`}>
                  <SubmitArrowIcon />
                </NeoButton>
              ) : null) : !value.trim() && heldByDesk() ? (voice?.available ? (
                <button type="button" className="send-button chat-dictate-button" disabled={!chatId} onClick={() => talkInBrowser(chatId)}
                  aria-label="Talk with Neo" title="Talk with Neo. It opens in your browser and keeps listening there.">
                  <MicrophoneIcon />
                </button>
              ) : <span className="send-place" />) : dictating || !value.trim() ? (
                <DictateButton
                  available={voice?.available}
                  reason={voice?.reason}
                  message={voice?.message}
                  recording={dictation?.recording || talk?.on}
                  talking={talk?.on}
                  busy={dictation?.busy}
                  onDictate={onDictate}
                  onSetUp={onOpenVoiceSettings}
                />
              ) : (
                <NeoButton type="submit" className="send-button"
                  aria-label="Send message" title="Send message">
                  <SubmitArrowIcon />
                </NeoButton>
              )}
            </div>
          </div>
        </form>
        {mode === "agent" && agentMessage ? <div className="agent-mode-message">{agentMessage}</div> : null}
      </div>
    </div>
  );
});

function modelName(llm) {
  return llm.title || modelTitle(llm.model) || llm.name;
}

const EMPTY_PROVIDER_FORM = {
  id: "",
  name: "",
  provider_type: "ollama",
  base_url: "http://127.0.0.1:11434",
  api_key_ref: "",
  default_model: "",
  enabled: true,
  priority: 100,
  timeout_seconds: 60,
};

const EMPTY_MODEL_FORM = {
  id: "",
  provider_id: "",
  model_name: "",
  display_name: "",
  context_window: "",
  //: Blank means no cap of the model's own, so replies get Neo's default length.
  //: It was 512, which every model added here inherited, and which editing any
  //: model and saving it unchanged wrote over a blank value.
  max_output_tokens: "",
  supports_tools: false,
  supports_json: false,
  supports_vision: false,
  supports_embeddings: false,
  enabled: true,
};

function LLMSettingsDialog({ onClose, onChanged, backLabel, onBack }) {
  const [registry, setRegistry] = useState({ providers: [], models: [], routes: [], calls: [] });
  const [providerForm, setProviderForm] = useState(EMPTY_PROVIDER_FORM);
  const [modelForm, setModelForm] = useState(EMPTY_MODEL_FORM);
  const [editingProviderId, setEditingProviderId] = useState(null);
  const [editingModelId, setEditingModelId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testingId, setTestingId] = useState(null);
  const [discoveringId, setDiscoveringId] = useState(null);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");

  const load = useCallback(async () => {
    const [providers, models, routes, usage, legacy] = await Promise.all([
      api.llmProviders(), api.llmModels(), api.llmRoutes(), api.llmUsage(), api.llms(),
    ]);
    const next = {
      providers: providers.providers || [], models: models.models || [],
      routes: routes.routes || [], calls: usage.calls || [],
    };
    setRegistry(next);
    onChanged(legacy);
    return next;
  }, [onChanged]);

  useEffect(() => {
    let cancelled = false;
    load()
      .catch((nextError) => {
        if (!cancelled) setError(errorMessage(nextError));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [load]);

  function updateProviderField(key, value) {
    setProviderForm((current) => {
      const next = { ...current, [key]: value };
      if (key === "provider_type" && !editingProviderId) {
        next.base_url = value === "ollama" ? "http://127.0.0.1:11434" : "";
      }
      return next;
    });
  }

  function resetProviderForm() {
    setEditingProviderId(null);
    setProviderForm(EMPTY_PROVIDER_FORM);
  }

  function editProvider(provider) {
    setEditingProviderId(provider.id);
    // The text fields are trimmed on save, and the server stores an empty one
    // as null, so a provider with no endpoint or default model could not be
    // saved again ("Cannot read properties of null").
    setProviderForm({
      ...EMPTY_PROVIDER_FORM, ...provider,
      base_url: provider.base_url || "",
      api_key_ref: provider.api_key_ref || "",
      default_model: provider.default_model || "",
    });
    setStatus("");
    setError("");
  }

  async function saveProvider(event) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setStatus("");
    try {
      const payload = {
        ...providerForm,
        id: providerForm.id.trim() || null,
        name: providerForm.name.trim(),
        base_url: providerForm.base_url.trim() || null,
        api_key_ref: providerForm.api_key_ref.trim() || null,
        default_model: providerForm.default_model.trim() || null,
        priority: Number(providerForm.priority),
        timeout_seconds: Number(providerForm.timeout_seconds),
      };
      if (editingProviderId) {
        delete payload.id;
        await api.updateLlmProvider(editingProviderId, payload);
      } else {
        await api.createLlmProvider(payload);
      }
      await load();
      setStatus(editingProviderId ? "Provider updated." : "Provider added.");
      resetProviderForm();
    } catch (nextError) {
      setError(errorMessage(nextError));
    } finally {
      setSaving(false);
    }
  }

  function editModel(model) {
    setEditingModelId(model.id);
    setModelForm({
      ...EMPTY_MODEL_FORM, ...model,
      // Null for a model added without one; trimmed on save, so it has to be text.
      display_name: model.display_name || "",
      context_window: model.context_window || "",
      max_output_tokens: model.max_output_tokens ?? "",
    });
  }

  async function saveModel(event) {
    event.preventDefault();
    setSaving(true); setError(""); setStatus("");
    try {
      const payload = {
        ...modelForm,
        id: modelForm.id.trim() || null,
        model_name: modelForm.model_name.trim(),
        display_name: modelForm.display_name.trim() || null,
        context_window: modelForm.context_window ? Number(modelForm.context_window) : null,
        max_output_tokens: String(modelForm.max_output_tokens).trim()
          ? Number(modelForm.max_output_tokens)
          : null,
      };
      if (editingModelId) {
        delete payload.id; delete payload.provider_id;
        await api.updateLlmModel(editingModelId, payload);
      } else {
        await api.createLlmModel(payload);
      }
      await load();
      setStatus(editingModelId ? "Model updated." : "Model added.");
      setEditingModelId(null); setModelForm(EMPTY_MODEL_FORM);
    } catch (nextError) {
      setError(errorMessage(nextError));
    } finally {
      setSaving(false);
    }
  }

  async function discoverModels(provider) {
    setDiscoveringId(provider.id);
    setError("");
    setStatus("");
    try {
      const result = await api.discoverLlmModels(provider.id);
      await load();
      const names = (result.added || []).map((model) => model.model_name);
      setStatus(
        names.length
          ? `Registered ${names.length} model${names.length === 1 ? "" : "s"}: ${names.join(", ")}.`
          : "No new models. Everything this provider serves is already registered.",
      );
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setDiscoveringId(null);
    }
  }

  async function testProvider(provider) {
    const model = registry.models.find((item) => item.provider_id === provider.id && item.enabled);
    if (!model) { setError("Add an enabled model before testing this provider."); return; }
    setTestingId(provider.id); setError(""); setStatus("");
    try {
      const result = await api.testLlmProvider(provider.id, model.id);
      setStatus(result.available ? `Health passed in ${result.latency_ms} ms.` : result.error);
    } catch (nextError) {
      setError(errorMessage(nextError));
    } finally {
      setTestingId(null);
    }
  }

  async function updateRoute(route, modelId, fallback = false) {
    const model = registry.models.find((item) => item.id === modelId);
    try {
      const payload = fallback
        ? { fallback_provider_id: model?.provider_id || null, fallback_model_id: model?.id || null }
        : { provider_id: model?.provider_id || null, model_id: model?.id || null };
      await api.updateLlmRoute(route.route_name, payload);
      await load(); setStatus(`${route.route_name} route updated.`);
    } catch (nextError) {
      setError(errorMessage(nextError));
    }
  }

  async function allowCloud(route, allow) {
    setError("");
    try {
      await api.allowHostedFallback(route, allow);
      await load();
      setStatus(allow ? `${route.route_name} may now use its fallback.` : `${route.route_name} no longer uses its fallback.`);
    } catch (nextError) {
      setError(errorMessage(nextError));
    }
  }

  async function toggleProvider(provider) {
    setError("");
    try {
      await api.updateLlmProvider(provider.id, { enabled: !provider.enabled });
      await load();
      setStatus(`${provider.name} ${provider.enabled ? "disabled" : "enabled"}.`);
    } catch (nextError) {
      setError(errorMessage(nextError));
    }
  }

  /**
   * A route picker's options: the enabled models, plus the one the route uses
   * now even when it is disabled or gone. Without it the picker showed the first
   * enabled model as if the route used that one, which it did not.
   */
  function routeModelOptions(currentId, excludeId = null) {
    const options = registry.models
      .filter((model) => (model.enabled || model.id === currentId) && model.id !== excludeId)
      .map((model) => (
        <option key={model.id} value={model.id}>
          {(model.display_name || model.model_name) + (model.enabled ? "" : " (disabled)")}
        </option>
      ));
    if (currentId && !registry.models.some((model) => model.id === currentId)) {
      options.unshift(<option key={currentId} value={currentId}>Missing model</option>);
    }
    return options;
  }

  const builtIn = providerForm.provider_type === "native";

  async function testRoute(routeName) {
    setTestingId(routeName); setError("");
    try {
      const result = await api.testLlmRoute(routeName);
      setStatus(result.available ? `${routeName} is available.` : result.error);
    } catch (nextError) {
      setError(errorMessage(nextError));
    } finally {
      setTestingId(null);
    }
  }

  return (
    <Modal title="Models and providers" onClose={onClose} backLabel={backLabel} onBack={onBack}
      wide className="llm-settings-dialog">
      <p className="dialog-caption">API keys are read from environment variables only. Fallbacks and failures are recorded in usage history.</p>
      <div className="llm-settings-layout">
        <section className="llm-config-list">
          <div className="llm-section-heading">Providers and models</div>
          {loading ? (
            <p className="dialog-caption">Loading…</p>
          ) : registry.providers.length === 0 ? (
            <p className="dialog-caption">No providers configured.</p>
          ) : (
            registry.providers.map((provider) => (
              <article className="llm-config-card" key={provider.id}>
                <div className="llm-config-title">
                  <strong>{provider.name}</strong><span>{provider.enabled ? "Enabled" : "Disabled"}</span>
                </div>
                {provider.provider_type === "native" ? (
                  <div className="llm-config-meta">Neo built-in · runs on the computer Neo is installed on</div>
                ) : (
                  <>
                    <div className="llm-config-meta">{provider.provider_type} · {provider.base_url || "No endpoint"}</div>
                    <div className="llm-config-meta">Key: {provider.api_key_ref || "not required"} {provider.api_key_configured ? "(available)" : ""}</div>
                  </>
                )}
                {registry.models.filter((model) => model.provider_id === provider.id).map((model) => (
                  <button type="button" className="llm-model-row" key={model.id} onClick={() => editModel(model)}>
                    {model.display_name || model.model_name} · {model.enabled ? "enabled" : "disabled"}
                  </button>
                ))}
                <div className="llm-card-actions">
                  <NeoButton onClick={() => testProvider(provider)} disabled={testingId === provider.id}>
                    {testingId === provider.id ? "Testing..." : "Health"}
                  </NeoButton>
                  {provider.provider_type === "ollama" && (
                    <NeoButton
                      onClick={() => discoverModels(provider)}
                      disabled={discoveringId === provider.id}
                      title="Register models this provider already serves"
                    >
                      {discoveringId === provider.id ? "Syncing..." : "Sync models"}
                    </NeoButton>
                  )}
                  <NeoButton onClick={() => editProvider(provider)}>Edit</NeoButton>
                  <NeoButton onClick={() => toggleProvider(provider)}>
                    {provider.enabled ? "Disable" : "Enable"}
                  </NeoButton>
                </div>
              </article>
            ))
          )}
        </section>

        <form className="llm-config-form" onSubmit={saveProvider}>
          <div className="llm-section-heading">{editingProviderId ? "Edit provider" : "Add provider"}</div>
          <Field label="Connection type">
            <select value={providerForm.provider_type} disabled={builtIn} onChange={(event) => updateProviderField("provider_type", event.target.value)}>
              {builtIn && <option value="native">Neo built-in</option>}
              <option value="ollama">Local / Ollama</option>
              <option value="openai_compatible">OpenAI-compatible / API or local</option>
              <option value="disabled">Disabled</option>
            </select>
          </Field>
          <Field label="Provider ID">
            <input value={providerForm.id} onChange={(event) => updateProviderField("id", event.target.value)} placeholder="my-provider" disabled={Boolean(editingProviderId)} />
          </Field>
          <Field label="Display name">
            <input value={providerForm.name} onChange={(event) => updateProviderField("name", event.target.value)} required />
          </Field>
          {builtIn ? <p className="dialog-caption">Neo&apos;s own engine has no address or key to set.</p> : (
            <>
              <Field label="Endpoint">
                <input value={providerForm.base_url} onChange={(event) => updateProviderField("base_url", event.target.value)} placeholder="https://provider.example/v1" />
              </Field>
              <Field label="API key environment variable">
                <input value={providerForm.api_key_ref} onChange={(event) => updateProviderField("api_key_ref", event.target.value)} placeholder="OPENAI_API_KEY" />
              </Field>
            </>
          )}
          <Field label="Default model name">
            <input value={providerForm.default_model} onChange={(event) => updateProviderField("default_model", event.target.value)} />
          </Field>
          <div className="llm-number-fields">
            <Field label="Timeout (seconds)">
              <input type="number" min="1" max="3600" value={providerForm.timeout_seconds} onChange={(event) => updateProviderField("timeout_seconds", event.target.value)} />
            </Field>
            <Field label="Priority">
              <input type="number" min="0" value={providerForm.priority} onChange={(event) => updateProviderField("priority", event.target.value)} />
            </Field>
          </div>
          <label className="llm-enabled-toggle">
            <input type="checkbox" checked={providerForm.enabled} onChange={(event) => updateProviderField("enabled", event.target.checked)} />
            Enabled
          </label>
          <div className="settings-actions">
            <NeoButton type="submit" disabled={saving}>{saving ? "Saving..." : editingProviderId ? "Save provider" : "Add provider"}</NeoButton>
            {editingProviderId && <NeoButton type="button" onClick={resetProviderForm}>Cancel</NeoButton>}
          </div>
        </form>
      </div>

      <div className="llm-settings-layout llm-registry-secondary">
        <form className="llm-config-form" onSubmit={saveModel}>
          <div className="llm-section-heading">{editingModelId ? "Edit model" : "Add model"}</div>
          <Field label="Provider"><select value={modelForm.provider_id} disabled={Boolean(editingModelId)} onChange={(event) => setModelForm({ ...modelForm, provider_id: event.target.value })}><option value="">Select provider</option>{registry.providers.map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select></Field>
          <Field label="Model ID"><input value={modelForm.id} disabled={Boolean(editingModelId)} onChange={(event) => setModelForm({ ...modelForm, id: event.target.value })} placeholder="optional-stable-id" /></Field>
          <Field label="Model name"><input value={modelForm.model_name} onChange={(event) => setModelForm({ ...modelForm, model_name: event.target.value })} required /></Field>
          <Field label="Display name"><input value={modelForm.display_name} onChange={(event) => setModelForm({ ...modelForm, display_name: event.target.value })} /></Field>
          <Field label="Max output tokens" hint="Leave blank to use Neo's default reply length."><input type="number" min="1" value={modelForm.max_output_tokens} placeholder="Default" onChange={(event) => setModelForm({ ...modelForm, max_output_tokens: event.target.value })} /></Field>
          <div className="llm-capabilities"><label><input type="checkbox" checked={modelForm.supports_tools} onChange={(event) => setModelForm({ ...modelForm, supports_tools: event.target.checked })} /> Tools</label><label><input type="checkbox" checked={modelForm.supports_json} onChange={(event) => setModelForm({ ...modelForm, supports_json: event.target.checked })} /> JSON</label><label><input type="checkbox" checked={modelForm.supports_vision} onChange={(event) => setModelForm({ ...modelForm, supports_vision: event.target.checked })} /> Vision</label><label><input type="checkbox" checked={modelForm.supports_embeddings} onChange={(event) => setModelForm({ ...modelForm, supports_embeddings: event.target.checked })} /> Embeddings</label></div>
          <label className="llm-enabled-toggle"><input type="checkbox" checked={modelForm.enabled} onChange={(event) => setModelForm({ ...modelForm, enabled: event.target.checked })} /> Enabled</label>
          <div className="settings-actions"><NeoButton type="submit" disabled={saving || !modelForm.provider_id}>{editingModelId ? "Save model" : "Add model"}</NeoButton>{editingModelId && <NeoButton type="button" onClick={() => { setEditingModelId(null); setModelForm(EMPTY_MODEL_FORM); }}>Cancel</NeoButton>}</div>
        </form>
        <section className="llm-config-list">
          <div className="llm-section-heading">Role routes and fallbacks</div>
          {registry.routes.map((route) => (
            <div className="llm-route-row" key={route.id}>
              <strong>{route.route_name}</strong>
              <select aria-label={`${route.route_name} primary model`} value={route.model_id || ""} onChange={(event) => updateRoute(route, event.target.value)}>
                {routeModelOptions(route.model_id)}
              </select>
              <select aria-label={`${route.route_name} fallback model`} value={route.fallback_model_id || ""} onChange={(event) => updateRoute(route, event.target.value, true)}>
                <option value="">No fallback</option>
                {routeModelOptions(route.fallback_model_id, route.model_id)}
              </select>
              <NeoButton onClick={() => testRoute(route.route_name)}>{testingId === route.route_name ? "Testing..." : "Test"}</NeoButton>
              {route.hosted_fallback ? (
                <div className="llm-route-cloud">
                  <p>
                    {route.hosted_fallback.allowed
                      ? `Allowed: if the first model fails, Neo sends this feature's messages, with any files and memories in them, to ${route.hosted_fallback.provider} (${route.hosted_fallback.address}).`
                      : `Not used yet. This fallback would send this feature's messages, with any files and memories in them, to ${route.hosted_fallback.provider} (${route.hosted_fallback.address})${route.hosted_fallback.from_this_computer ? ". Without it they stay on this computer." : "."}`}
                  </p>
                  <NeoButton onClick={() => allowCloud(route, !route.hosted_fallback.allowed)}>
                    {route.hosted_fallback.allowed ? "Stop allowing" : "Allow"}
                  </NeoButton>
                </div>
              ) : null}
            </div>
          ))}
        </section>
      </div>
      <section className="llm-usage-section"><div className="llm-section-heading">Usage history</div>{registry.calls.length === 0 ? <p className="dialog-caption">No routed calls recorded yet.</p> : <div className="llm-usage-list">{registry.calls.slice(0, 20).map((call) => <div key={call.id}><strong>{call.route_name}</strong> · {call.status} · {call.total_tokens ?? "-"} tokens · {call.latency_ms ?? "-"} ms{call.fallback_used ? " · fallback" : ""}{call.error ? ` · ${call.error}` : ""}</div>)}</div>}</section>
      {error && <div className="neo-error">{error}</div>}
      {status && <div className="settings-status">{status}</div>}
    </Modal>
  );
}

function ConfirmDeleteDialog({ pendingDelete, onCancel, onConfirm }) {
  if (!pendingDelete) {
    return null;
  }

  const isChat = pendingDelete.type === "chat";
  const isEdit = pendingDelete.type === "edit";
  const title = isEdit ? "Edit this message?"
    : isChat ? `Delete chat ${pendingDelete.label}?` : `Delete project ${pendingDelete.label}?`;
  const caption = isEdit
    ? "Everything after this message is removed from the chat. A task there changed files in private, and you have not kept those changes yet."
    : isChat
    ? "This will permanently delete the chat and its messages. What Neo remembered from it stays in Memory."
    : `This will permanently delete the project and ${pendingDelete.chatCount} chat(s) inside it.`;

  return (
    <Modal title={isEdit ? title : "Confirm deletion"} onClose={onCancel}>
      {isEdit ? null : <p className="delete-copy"><strong>{title}</strong></p>}
      <p className="dialog-caption">{caption}</p>
      <WorkLeft work={pendingDelete.work} />
      {pendingDelete.error && <p className="copy-error" role="alert">{pendingDelete.error}</p>}
      <div className="dialog-actions confirm-actions">
        <NeoButton className="danger" onClick={onConfirm}>
          {isEdit ? "Edit anyway" : pendingDelete.work ? "Delete anyway" : "Confirm"}
        </NeoButton>
        <NeoButton onClick={onCancel}>{pendingDelete.work ? "Keep" : "Cancel"}</NeoButton>
      </div>
    </Modal>
  );
}

/**
 * Asked before signing out, because for a guest the answer is irreversible.
 *
 * Ending a guest session does not just forget who you are -- the server deletes
 * the guest profile's whole directory, so every chat, note and memory in it goes
 * with it. That was one unconfirmed click away from the avatar in the footer,
 * which is not a button anyone aims at deliberately.
 *
 * A saved profile only loses its session, so it gets the mild wording. Both are
 * told about work still in flight: turns keep running on the server, but the
 * chat they land in is one you have to sign back in to read.
 */
export function ConfirmSignOutDialog({ profile, workingCount, onCancel, onConfirm }) {
  const isGuest = Boolean(profile?.is_guest);

  return (
    <Modal title={isGuest ? "End guest session" : "Log out"} onClose={onCancel}>
      <p className="delete-copy">
        <strong>
          {isGuest
            ? "End this guest session and delete its data?"
            : `Log out of ${profile?.username ?? "this profile"}?`}
        </strong>
      </p>
      <p className="dialog-caption">
        {isGuest
          ? "Guest profiles are not kept. Signing out permanently deletes this one along with its " +
            "chats, notes, and memory. Save what you need first, or create a profile to keep it."
          : "You will be returned to the profile picker. Nothing is deleted. Your chats and " +
            "memory are here when you sign back in."}
      </p>
      {workingCount > 0 && (
        <p className="dialog-caption">
          {workingCount === 1 ? "One chat is" : `${workingCount} chats are`} still working on a
          reply.{" "}
          {isGuest
            ? "Their answers will be deleted with the profile."
            : "They keep going, but you will not see the answers until you sign back in."}
        </p>
      )}
      <div className="dialog-actions confirm-actions">
        <NeoButton className={isGuest ? "danger" : ""} onClick={onConfirm}>
          {isGuest ? "Delete and sign out" : "Log out"}
        </NeoButton>
        <NeoButton onClick={onCancel}>Cancel</NeoButton>
      </div>
    </Modal>
  );
}

/** Closing it leaves the page as it is, so that something typed here can still be copied. */
export function AnotherProfileDialog({ profile, why = "another", onClose, onReload }) {
  if (why === "nobody") {
    return (
      <Modal title="You are logged out" onClose={onClose}>
        <p className="dialog-caption">
          {profile?.is_guest ? "The guest profile ended, in another tab or with Neo itself. " : "It happened in another tab, or you were away for a long time. "}
          If you typed something here that is not saved, copy it first.
        </p>
        <div className="dialog-actions confirm-actions">
          <NeoButton onClick={onReload}>{profile?.is_guest ? "Choose a profile" : "Log in"}</NeoButton>
          <NeoButton onClick={onClose}>Not yet</NeoButton>
        </div>
      </Modal>
    );
  }
  return (
    <Modal title="Another profile is open" onClose={onClose}>
      <p className="delete-copy">
        <strong>This page still shows {profile?.is_guest ? "the guest profile" : profile?.username ?? "the earlier profile"}.</strong>
      </p>
      <p className="dialog-caption">
        Neo has been opened for another profile in another tab, so nothing on this page can be
        loaded or saved any more. If you typed something here that is not saved, copy it first.
      </p>
      <div className="dialog-actions confirm-actions">
        <NeoButton onClick={onReload}>Reload</NeoButton>
        <NeoButton onClick={onClose}>Not yet</NeoButton>
      </div>
    </Modal>
  );
}

//: Statuses in which a run is still going, so a reload has to rejoin it.
const ACTIVE_RUN_STATUSES = new Set(["queued", "running", "waiting_approval"]);

/**
 * The stored run, brought up to date by whatever is streaming.
 *
 * The thread payload describes a run as it stood when the chat was loaded, which
 * for a run still working is immediately out of date. The live state is layered
 * over it rather than replacing it, because only some of a run arrives as events
 * -- delivery and grants are read once, when it finishes.
 */
function mergeLiveRun(run, live, messageId) {
  if (!live.sessionId || live.sessionId !== run.session?.id) return run;
  return {
    ...run,
    session: {
      ...run.session,
      status: live.sessionStatus || run.session.status,
      todo: live.todo ?? run.session.todo,
    },
    pending_approval: live.approval ?? null,
    liveStatusText: live.statusText,
    liveEntries: live.messageId === messageId || !live.messageId ? live.entries : null,
  };
}

function NeoApp({ profile, onProfileUpdated, onSwitchProfile, theme, onThemeChange,
  background, intensity, onBackgroundChange, onIntensityChange,
  //: Resolved above the first-paint gate with the theme, not fetched here. A
  //: sidebar that draws its full list and then drops entries is indistinguishable
  //: from one whose setting did not save.
  hiddenSystemItems, onHiddenSystemItemsChange }) {
  const [sidebar, setSidebar] = useState(EMPTY_SIDEBAR);
  const [activeChat, setActiveChat] = useState(null);
  // What each chat is doing, keyed by chat id, because more than one of them can
  // be working at a time. Everything about a turn that used to be a single piece
  // of state -- which turn, when it started, whether Stop has been pressed --
  // lives in one entry here, so a chat you walked away from keeps its own.
  const [turns, setTurns] = useState(() => new Map());
  const activeChatId = activeChat?.id ?? null;
  const currentTurn = activeChatId === null ? null : turns.get(activeChatId) ?? null;
  // Derived, not stored. "This chat is busy" is exactly "this chat has a turn",
  // and a separate flag beside the map is the thing that drifts out of sync with
  // it -- which is how a background chat finishing used to clear the spinner on
  // the chat you were actually reading.
  const sending = Boolean(currentTurn);
  const activeTurn = currentTurn;
  const stopping = Boolean(currentTurn?.stopping);
  const generationStartedAt = currentTurn?.startedAt ?? null;

  // Callbacks that run from the stream need to read the current turns without
  // being rebuilt every time one changes -- a stale closure here would re-attach
  // to a turn that has already ended.
  const turnsRef = useRef(turns);
  turnsRef.current = turns;

  const setTurnFor = useCallback((chatId, value) => {
    if (!chatId) return;
    setTurns((current) => {
      const next = new Map(current);
      if (value === null) next.delete(chatId);
      else next.set(chatId, { ...(current.get(chatId) ?? {}), ...value });
      return next;
    });
  }, []);

  // The turn an event ended, and not one that has followed it since.
  const endTurnFor = useCallback((chatId, event) => {
    setTurns((current) => {
      if (!current.has(chatId) || !isTurn(current.get(chatId), event)) return current;
      const next = new Map(current);
      next.delete(chatId);
      return next;
    });
  }, []);

  // One guard per chat, not one for the app. Held in refs, not state, so a second
  // click in the same tick is refused before React can re-render the disabled
  // button -- but a click in a *different* chat was never the double-click this
  // is defending against, and a single shared guard refused it outright.
  const sendGuardsRef = useRef(new Map());
  const guardFor = useCallback((chatId) => {
    const guards = sendGuardsRef.current;
    if (!guards.has(chatId)) guards.set(chatId, createSendGuard());
    return guards.get(chatId);
  }, []);
  // Which reply last triggered an auto-compact, per chat, keyed by that message's
  // id (a global PK) so the same reply never re-fires it while any new one always
  // can.
  const lastAutoCompactedRef = useRef(new Map());

  const [messages, setMessages] = useState([]);
  //: While Neo starts, the chat it is about to open may have messages in it already. Then the
  //: ways to begin are not shown first, only to jump away.
  const [opensBegun, setOpensBegun] = useState(opensABegunChat);
  // What is written ahead in the chat on screen. The server owns the list and answers every
  // change with all of it; the number keeps a slow answer from bringing back an older one.
  const [ahead, setAhead] = useState(NOTHING_AHEAD);
  const aheadSeqRef = useRef({ asked: 0, shown: 0 });
  // The one written last that is still on its way, so the next one goes behind it.
  const aheadLineRef = useRef(Promise.resolve());
  const startingRef = useRef(null);
  const showAhead = useCallback((chatId, list, asked = ++aheadSeqRef.current.asked) => {
    if (asked < aheadSeqRef.current.shown) return;
    aheadSeqRef.current.shown = asked;
    setAhead(list?.messages?.length || list?.used_up
      ? { chatId, messages: list.messages, held: list.held, usedUp: list.used_up } : NOTHING_AHEAD);
  }, []);
  // The whole loaded chat's token spend, for the Context Window popover -- every
  // message shows the same session-wide figure, regardless of which one you open
  // it from.
  const sessionTokensUsed = useMemo(() => sumTotalTokens(messages), [messages]);
  const [selectedProjectId, setSelectedProjectId] = useState(null);
  const [showNewProjectForm, setShowNewProjectForm] = useState(false);
  //: Which section of Settings is showing, or null while it is closed. One value
  //: rather than a flag per screen: every way in (the sidebar, the keyboard, the
  //: composer's set-up links, the return from a connected account's sign-in)
  //: opens the same window at the section it is about.
  const [settingsSection, setSettingsSection] = useState(null);
  const showSettings = settingsSection !== null;
  //: Where Settings opens when nothing asks for a particular section: wherever
  //: it was last left, for the life of the page.
  const lastSettingsSectionRef = useRef("general");
  useEffect(() => {
    if (settingsSection) lastSettingsSectionRef.current = settingsSection;
  }, [settingsSection]);
  //: How the last connected-account sign-in ended ("connected" or "failed"),
  //: read from the query the OAuth callback returns with. Shown once, in
  //: Settings > Connected accounts, and dropped when Settings closes.
  const [integrationReturn, setIntegrationReturn] = useState(null);

  /**
   * The two directions of a page under Settings > Advanced, minted together.
   *
   * Every one of them is entered by closing Settings and opening the page, and
   * left by the exact inverse. Writing that pair out at each call site is how
   * one of them ends up closing to nothing: the corner close and Escape leave
   * the dialog altogether, which is what they mean everywhere, and the labelled
   * exit goes back where you came from. Spreading this into a `<Modal>` gives it
   * both, so a new page arrives with a way back instead of it being something
   * to remember. Back lands on Advanced, which is where every one of them is
   * listed.
   */
  const fromSettings = useCallback(
    (setter) => ({
      backLabel: "Settings",
      onBack: () => {
        setter(false);
        setSettingsSection("advanced");
      },
      onClose: () => setter(false),
    }),
    [],
  );
  const [chatAttachments, setChatAttachments] = useState([]);
  //: Images travel separately from text attachments: they are enrolled in the
  //: gallery on the way in and then referred to by id, so the same screenshot is
  //: never uploaded twice and stays findable long after the thread scrolls away.
  const [chatImages, setChatImages] = useState([]);
  const [attachingFiles, setAttachingFiles] = useState(false);
  const [attachError, setAttachError] = useState("");
  const [compacting, setCompacting] = useState(false);
  const [showLlmSettings, setShowLlmSettings] = useState(false);
  const [showProviderRuntime, setShowProviderRuntime] = useState(false);
  const [showEvaluationHarness, setShowEvaluationHarness] = useState(false);
  const [showWorkspaceOrchestration, setShowWorkspaceOrchestration] = useState(false);
  const [showContinuity, setShowContinuity] = useState(false);
  // The footer avatar asks before it acts. It sits next to Settings and is the
  // easiest control in the sidebar to hit by accident, and for a guest what it
  // does cannot be undone.
  const [confirmingSignOut, setConfirmingSignOut] = useState(false);
  const [showRulesSettings, setShowRulesSettings] = useState(false);
  const [showAgentSettings, setShowAgentSettings] = useState(false);
  const [showBundles, setShowBundles] = useState(false);
  const [showGitHub, setShowGitHub] = useState(false);
  const [showContextMemory, setShowContextMemory] = useState(false);
  const [showMemoryRetrieval, setShowMemoryRetrieval] = useState(false);
  const [showCommandSandbox, setShowCommandSandbox] = useState(false);
  const [showEngine, setShowEngine] = useState(false);
  const [showLsp, setShowLsp] = useState(false);
  const [showReliableWebSearch, setShowReliableWebSearch] = useState(false);
  const [showMemory, setShowMemory] = useState(false);
  const [memoryEnabled, setMemoryEnabled] = useState(true);
  const [memoryIncognito, setMemoryIncognito] = useState(false);
  const [pendingDelete, setPendingDelete] = useState(null);
  const [composerValue, setComposerValue] = useState("");
  const [sharedChatMessage, setSharedChatMessage] = useState(null);
  const [showDisclosurePicker, setShowDisclosurePicker] = useState(false);
  const [disclosureNotes, setDisclosureNotes] = useState([]);
  const [disclosureGrants, setDisclosureGrants] = useState(null);
  const [scopedReview, setScopedReview] = useState(null);
  // One after the other: two chats may ask at once, and each waits for its own answer.
  const [pendingDisclosures, setPendingDisclosures] = useState([]);
  const pendingDisclosure = pendingDisclosures[0] ?? null;
  //: What the server says about speech recognition. Null until the first fetch, which
  //: is why the microphone renders disabled rather than absent while it is unknown.
  const [voiceStatus, setVoiceStatus] = useState(null);
  const [editingMessageId, setEditingMessageId] = useState(null);
  const editingNow = useRef(null);
  editingNow.current = editingMessageId;
  const [editingValue, setEditingValue] = useState("");
  const [openThinkingMessageId, setOpenThinkingMessageId] = useState(null);
  const [statusError, setStatusError] = useState("");
  const [llms, setLlms] = useState([]);
  const [selectedLlmId, setSelectedLlmId] = useState("");
  const [llmRegistryProviders, setLlmRegistryProviders] = useState([]);
  const [llmRegistryModels, setLlmRegistryModels] = useState([]);
  // Keyed by "<provider type>::<model name>" -- the same pair a chat message
  // stores as provider_name/model_name, so a response can be joined to the
  // context window the registry discovered for that model without a backend
  // change. A model the registry has never seen just resolves to nothing.
  const contextWindowIndex = useMemo(() => {
    const providerTypeById = new Map(llmRegistryProviders.map((provider) => [provider.id, provider.provider_type]));
    const map = new Map();
    for (const model of llmRegistryModels) {
      const providerType = providerTypeById.get(model.provider_id);
      if (!providerType || !model.context_window) {
        continue;
      }
      map.set(`${providerType}::${model.model_name}`, model.context_window);
    }
    return map;
  }, [llmRegistryProviders, llmRegistryModels]);
  const [showResearch, setShowResearch] = useState(false);
  //: false, "library" or "setup".
  const [showLocalModels, setShowLocalModels] = useState(false);
  const [showCompareModels, setShowCompareModels] = useState(false);
  const [showNotes, setShowNotes] = useState(false);
  const [showProjects, setShowProjects] = useState(false);
  const [showTasks, setShowTasks] = useState(false);
  const [showCalendar, setShowCalendar] = useState(false);
  const [showWorkflows, setShowWorkflows] = useState(false);
  const [showFiles, setShowFiles] = useState(false);
  const [showGallery, setShowGallery] = useState(false);
  const [initialGalleryItemId, setInitialGalleryItemId] = useState(null);
  const [showRepos, setShowRepos] = useState(false);
  /* Closing every workspace in one place. Written out at each call site, one
     of these lists always ends up missing a view -- the gallery was missing
     from four of them, so opening Notes or Research from the sidebar while the
     gallery was up silently did nothing. */
  const closeWorkspaces = useCallback(() => {
    setShowResearch(false);
    setShowNotes(false);
    setShowProjects(false);
    setShowTasks(false);
    setShowCalendar(false);
    setShowWorkflows(false);
    setShowFiles(false);
    setShowRepos(false);
    setShowGallery(false);
    setShowLocalModels(false);
    setShowCompareModels(false);
  }, []);
  const [initialFileId, setInitialFileId] = useState(null);
  const [initialProjectId, setInitialProjectId] = useState(null);
  const [initialNoteId, setInitialNoteId] = useState(null);
  const [initialTaskId, setInitialTaskId] = useState(null);
  const [initialTaskProjectId, setInitialTaskProjectId] = useState(null);
  const [initialCalendarEventId, setInitialCalendarEventId] = useState(null);
  /* Which screen is showing, as one word. Derived up here rather than in the
     render body because the keyboard scopes its bindings to it: a command that
     only applies in Notes names "notes", and this is where that token comes
     from. It depends on nothing but the flags above. */
  const underDialogs = showResearch ? "research"
    : showNotes ? "notes"
      : showProjects ? "projects"
        : showTasks ? "tasks"
          : showCalendar ? "calendar"
            : showFiles ? "files"
              : showGallery ? "gallery"
                : showWorkflows ? "workflows"
                  : showRepos ? "repos"
                    : showLocalModels ? "localModels"
                      : showCompareModels ? "compareModels"
                        : "chat";
  const activeView = showSettings ? "settings" : showMemory ? "memory" : underDialogs;
  //: A page that is open keeps the address bar, whatever chat is loaded or made under it.
  const pageOpenRef = useRef(false);
  pageOpenRef.current = pageAddress(underDialogs) !== null;
  /* The sidebar's destinations, named rather than written inline where they are
     passed. A command is registered by id against a function, and an inline
     lambda has no identity to register -- it is a different function every
     render. Each of these is the same two or three setState calls the prop used
     to hold, and each goes through closeWorkspaces rather than listing the views
     to shut, which is the mistake that comment further up was written about. */
  const openChatHome = useCallback(() => {
    closeWorkspaces();
    // Projects pushes its own permalink on the way in, and there is no back
    // button left to undo that -- so the way home has to put the address bar
    // back on the open thread, or a reload would land on /projects again.
    if (activeChat?.id) {
      updatePermalink(chatPermalink(activeChat.id, activeChat.project_id));
    } else if (!chatViewRef.current.target && !createChatPromiseRef.current) {
      updatePermalink("/"); // no chat yet: the first message makes one
    }
  }, [activeChat?.id, activeChat?.project_id, closeWorkspaces]);
  //: Opens Settings at `section`, or where it was last left. Also used directly
  //: as a click handler, so anything that is not a section id means "no
  //: preference" rather than being taken for one.
  const openSettings = useCallback((section) => {
    setSettingsSection(typeof section === "string" ? section : lastSettingsSectionRef.current);
  }, []);
  const closeSettings = useCallback(() => {
    setSettingsSection(null);
    setIntegrationReturn(null);
  }, []);
  const openMemory = useCallback((event) => setShowMemory({ only: event?.detail?.ids }), []);
  useEffect(() => {
    window.addEventListener(OPEN_MEMORY, openMemory);
    return () => window.removeEventListener(OPEN_MEMORY, openMemory);
  }, [openMemory]);
  //: The research to open there, { id }, or null for the page as it was.
  const [researchToOpen, setResearchToOpen] = useState(null);
  const openResearch = useCallback(() => {
    closeWorkspaces(); setResearchToOpen(null); setShowResearch(true);
  }, [closeWorkspaces]);
  const openNotes = useCallback(() => {
    closeWorkspaces(); setInitialNoteId(null); setShowNotes(true);
  }, [closeWorkspaces]);
  const openTasks = useCallback(() => {
    closeWorkspaces(); setInitialTaskId(null); setInitialTaskProjectId(null); setShowTasks(true);
  }, [closeWorkspaces]);
  const openCalendar = useCallback(() => {
    closeWorkspaces(); setInitialCalendarEventId(null); setShowCalendar(true);
  }, [closeWorkspaces]);
  const openWorkflows = useCallback(() => {
    closeWorkspaces(); setShowWorkflows(true);
  }, [closeWorkspaces]);
  const openGallery = useCallback(() => {
    closeWorkspaces(); setInitialGalleryItemId(null); setShowGallery(true);
  }, [closeWorkspaces]);
  const openLocalModels = useCallback(() => {
    closeWorkspaces(); setShowLocalModels("library");
  }, [closeWorkspaces]);
  const openLocalSetup = useCallback(() => {
    closeWorkspaces(); setShowLocalModels("setup");
  }, [closeWorkspaces]);
  const openCompareModels = useCallback(() => {
    closeWorkspaces(); setShowCompareModels(true);
  }, [closeWorkspaces]);
  /* Reachable from the settings list rather than the sidebar, so they have no
     prop to be hoisted out of -- but the keyboard needs somewhere to point. */
  const openProjects = useCallback(() => {
    closeWorkspaces(); setInitialProjectId(null); setShowProjects(true);
    updatePermalink(projectPermalink(null));
  }, [closeWorkspaces]);
  const openFiles = useCallback(() => {
    closeWorkspaces(); setInitialFileId(null); setShowFiles(true);
  }, [closeWorkspaces]);
  const openRepos = useCallback(() => {
    closeWorkspaces(); setShowRepos(true);
  }, [closeWorkspaces]);
  const openPageAt = useCallback((view) => {
    ({
      research: openResearch, notes: openNotes, tasks: openTasks, calendar: openCalendar,
      workflows: openWorkflows, files: openFiles, gallery: openGallery, repos: openRepos,
      localModels: openLocalModels, compareModels: openCompareModels,
    })[view]?.();
  }, [openResearch, openNotes, openTasks, openCalendar, openWorkflows, openFiles, openGallery, openRepos,
    openLocalModels, openCompareModels]);
  /* Where each entry under Settings > Advanced goes (ADVANCED_PAGES in
     SettingsDialog.jsx). The dialogs open with a way back to Advanced
     (`fromSettings`); Projects, Files and Repositories are views rather than
     dialogs, so opening one simply leaves Settings. */
  const openSettingsPage = useCallback((id) => {
    const dialog = {
      models: setShowLlmSettings,
      engine: setShowEngine,
      agents: setShowAgentSettings,
      rules: setShowRulesSettings,
      github: setShowGitHub,
      providerRuntime: setShowProviderRuntime,
      evaluationHarness: setShowEvaluationHarness,
      workspaceOrchestration: setShowWorkspaceOrchestration,
      continuity: setShowContinuity,
      bundles: setShowBundles,
      contextMemory: setShowContextMemory,
      memoryRetrieval: setShowMemoryRetrieval,
      reliableWebSearch: setShowReliableWebSearch,
      lsp: setShowLsp,
      commandSandbox: setShowCommandSandbox,
    }[id];
    setSettingsSection(null);
    if (dialog) dialog(true);
    else if (id === "projects") openProjects();
    else if (id === "files") openFiles();
    else if (id === "repos") openRepos();
    else if (id === "localModels") openLocalModels();
    else if (id === "memory") openMemory();
  }, [openProjects, openFiles, openRepos, openLocalModels, openMemory]);
  // What the next turn will be. A per-message choice, not a view: the thread
  // stays where it is either way.
  const [chatMode, setChatMode] = useState("chatbot");
  const [agentDefinitions, setAgentDefinitions] = useState([]);
  const [externalAgents, setExternalAgents] = useState([]);
  // The model catalogue for the engine this chat runs on, keyed by engine so
  // switching back and forth does not re-probe. Null while unknown, which the
  // chip renders as "Default" -- correct even before the answer arrives.
  const [engineModels, setEngineModels] = useState({});
  const [agentRepos, setAgentRepos] = useState([]);
  //: Questions where to work that wait for their answer, one for each message: { chatId, resolve }.
  const [folderChoices, setFolderChoices] = useState([]);
  const [copyShown, setCopyShown] = useState({});
  const chatCopy = copyShown.chatId === activeChat?.id ? copyShown.id : undefined;

  async function withFolderChoice(send, chat) {
    try {
      return await send();
    } catch (error) {
      if (error.detail?.code === "changed") window.dispatchEvent(new Event("neo-copy-changed"));
      if (!error.detail?.choices) throw error;
      const choice = await new Promise((resolve) => setFolderChoices((current) => [
        ...current, { resolve, chatId: chat.id, title: chat.title },
      ]));
      if (!choice) throw new Error("Choose where to work when you send this again");
      return send(choice);
    }
  }
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentPatch, setAgentPatch] = useState("");
  // Which run's diff is currently open, so "View diff" can toggle closed on a
  // second click instead of only ever opening, and so a patch fetched for one
  // run never renders under a different agent turn's DiffView.
  const [agentPatchSessionId, setAgentPatchSessionId] = useState(null);
  const [page, setPage] = useState(null);
  const closePage = useCallback(() => setPage(null), []);
  useEffect(closePage, [activeChatId, closePage]);
  const showingPage = page && page.chatId === activeChatId;
  // A device preference rather than profile state, so it is deliberately not in
  // PROFILE_SCOPED_STORAGE_KEYS and survives a profile switch.
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try {
      return window.localStorage.getItem("neo-sidebar-collapsed") === "1";
    } catch {
      return false;
    }
  });
  const [chatAgentMessage, setChatAgentMessage] = useState("");
  const [showOpenFolder, setShowOpenFolder] = useState(false);
  const [showChatTools, setShowChatTools] = useState(false);
  const [showUsage, setShowUsage] = useState(false);
  //: Usage windows of every connected engine, keyed by engine. Loaded beside the
  //: engine list rather than by the panel, because the composer needs it too --
  //: the warning above the box has to be there before the panel is opened.
  const [externalUsage, setExternalUsage] = useState({});
  const [showSkills, setShowSkills] = useState(false);
  //: The question on the side that is open: { chatId, first }, or null.
  const [aside, setAside] = useState(null);
  const closeAside = useCallback(() => {
    setAside(null);
    composerRef.current?.focus("end");
  }, []);
  //: Read when a "/" or the dialog first needs them. `showPrompts` holds a text to save, or "".
  const [prompts, setPrompts] = useState(null);
  const [showPrompts, setShowPrompts] = useState(null);
  const loadPrompts = useCallback(async () => setPrompts((await api.prompts()).prompts), []);
  const promptsWanted = showPrompts !== null || Boolean(composerValue?.startsWith("/"));
  useEffect(() => {
    if (promptsWanted && prompts === null) loadPrompts().catch(() => { /* a "/" is then just a "/" */ });
  }, [promptsWanted, prompts, loadPrompts]);
  const bootstrapped = useRef(false);
  const createChatPromiseRef = useRef(null);
  const visibleChatIdRef = useRef(null);
  // The chat the stream is attached to. Kept apart from `visibleChatIdRef`,
  // which goes null whenever another view is on screen: a turn that finishes
  // while the user is looking at Tasks still has to be written into the thread.
  const streamChatIdRef = useRef(null);
  streamChatIdRef.current = activeChat?.id ?? null;
  // What is new to the person looking (see `createArrivals`). One registry for
  // the life of this view, outliving the transcript's own remounts, so a chat
  // switch or a trip to a workspace and back can never replay an entrance.
  const arrivalsRef = useRef(null);
  if (arrivalsRef.current === null) arrivalsRef.current = createArrivals();
  // Which chat the view is meant to show, read and written by every load in the
  // tick it decides (see `shouldCommitLoad`): the newest navigation's load
  // number, the chat last asked for, the load that last went on screen, and the
  // controller that can cancel the navigation in flight.
  const chatViewRef = useRef({ seq: 0, navSeq: 0, target: null, committed: 0, controller: null });
  // The chat a click has asked for while its thread is still on the way, so
  // the sidebar marks it at once. Only the newest navigation sets or clears it.
  const [pendingChatId, setPendingChatId] = useState(null);
  const sendWhenOpen = useRef(null);
  // Counts the chats that were made: one that is empty is used again, and then nothing else changes.
  const [chatsMade, setChatsMade] = useState(0);
  const activePlaceRef = useRef(null);
  const leftPageRef = useRef(false);
  activePlaceRef.current = activeChat?.id ? { id: activeChat.id, path: chatPermalink(activeChat.id, activeChat.project_id) } : null;
  useEffect(() => {
    if (SMALL) return;
    const address = pageAddress(underDialogs);
    const chat = activePlaceRef.current;
    if (address) updatePermalink(address);
    // Closed without another chat on its way, which would bring its own address.
    else if (underDialogs === "chat" && pageAt(window.location.pathname) && chat
      && chatViewRef.current.target === chat.id && !createChatPromiseRef.current) {
      updatePermalink(chat.path);
    } else if (underDialogs === "chat" && leftPageRef.current && pageAt(window.location.pathname) && !chat
      && !chatViewRef.current.target && !createChatPromiseRef.current) {
      updatePermalink("/");
    }
    leftPageRef.current = address !== null;
  }, [underDialogs]);
  // One keyed writer per chat (see `createKeyedWriter`): a chat's PATCHes never
  // overlap, and a slow reply never repaints a newer choice.
  const chatWritersRef = useRef(new Map());
  // Sidebar reads in flight: the newest applied, and a counter every optimistic
  // sidebar edit bumps, so a read that left before an edit cannot paint over it.
  const sidebarReadsRef = useRef({ issued: 0, applied: 0, edits: 0 });

  const refreshSidebar = useCallback(async () => {
    const reads = sidebarReadsRef.current;
    const seq = ++reads.issued;
    const editsAtStart = reads.edits;
    const nextSidebar = await api.sidebar();
    // Applied only when nothing newer has been, no sidebar edit was painted
    // after this read left, and none is still being saved. In each of those
    // cases the payload predates what is already on screen, and the read that
    // follows the save brings the truth. The data is returned either way.
    const editInFlight = [...chatWritersRef.current.values()].some((writer) =>
      Object.keys(writer.pending()).some((field) => SIDEBAR_FIELDS.includes(field)));
    if (seq > reads.applied && editsAtStart === reads.edits && !editInFlight) {
      reads.applied = seq;
      setSidebar(nextSidebar);
    }
    return nextSidebar;
  }, []);

  // A chat's field values onto everything that shows them: the open chat and,
  // for title, pin and archive, its sidebar row.
  const applyChatValues = useCallback((chatId, values) => {
    setActiveChat((current) => (current?.id === chatId ? { ...current, ...values } : current));
    if (Object.keys(values).some((field) => SIDEBAR_FIELDS.includes(field))) {
      sidebarReadsRef.current.edits += 1;
      setSidebar((current) => patchSidebarChat(current, chatId, values));
    }
  }, []);

  // Where a failed save is reported: the sidebar's actions say so the way they
  // always have, the composer's chips in the composer -- whose note only shows
  // in agent mode, so in chat mode the transcript's error line carries it. A
  // chip now changes on the click, so a failure that put it back unexplained
  // would read as the control changing its own mind.
  const chatModeRef = useRef(chatMode);
  chatModeRef.current = chatMode;
  const reportChatWriteError = useCallback((error, fields) => {
    if (fields.some((field) => SIDEBAR_FIELDS.includes(field))) setStatusError(errorMessage(error));
    else if (chatModeRef.current === "agent") setChatAgentMessage(`Could not save that: ${errorMessage(error)}`);
    else setStatusError(`Could not save that: ${errorMessage(error)}`);
  }, []);

  const writerFor = useCallback((chatId) => {
    const writers = chatWritersRef.current;
    if (!writers.has(chatId)) {
      writers.set(chatId, createKeyedWriter({
        // The server sets each field it is sent and nothing else, so only those
        // fields of its reply are taken back; a field it did not echo keeps the
        // value that was sent.
        send: async (changes) => {
          const updated = await api.updateChat(chatId, changes);
          return Object.fromEntries(
            Object.keys(changes).filter((field) => updated && field in updated).map((field) => [field, updated[field]]),
          );
        },
        onState: (values) => applyChatValues(chatId, values),
        onError: reportChatWriteError,
        // Order, the archive heading and the archived list are the server's to
        // decide, so a settled sidebar edit is always followed by a read.
        onSettled: (fields) => {
          if (fields.some((field) => SIDEBAR_FIELDS.includes(field))) refreshSidebar().catch(() => {});
        },
      }));
    }
    return writers.get(chatId);
  }, [applyChatValues, refreshSidebar, reportChatWriteError]);

  // A chat as the server sent it, with whatever this browser has asked for and
  // the server has not yet acknowledged laid over it, so a read that lands mid
  // save never shows the old value.
  const mergeServerChat = useCallback(
    (chat) => (chat ? { ...chat, ...chatWritersRef.current.get(chat.id)?.pending() } : chat),
    [],
  );

  const loadAgentContext = useCallback(async () => {
    try {
      const [agentData, repoData, externalData, usageData] = await Promise.all([
        api.agentDefinitions(false),
        api.reposList({ limit: 100 }).catch(() => ({ repos: [] })),
        // External executors are optional and off by default, so a failure here
        // must leave Agent mode fully usable rather than taking it down.
        api.externalAgents().catch(() => ({ executors: [] })),
        // Same reasoning one line up, and more so: usage is an extra, and a
        // machine that cannot report it must still be able to run a turn.
        api.externalAgentUsage().catch(() => ({ executors: [] })),
      ]);
      setAgentDefinitions(agentData.definitions || []);
      setAgentRepos(repoData.repos || []);
      setExternalAgents(externalData.executors || []);
      setExternalUsage(
        Object.fromEntries((usageData.executors || []).map((row) => [row.id, row])),
      );
    } catch (error) {
      setStatusError(`Could not load Agent mode context: ${errorMessage(error)}`);
    }
  }, []);

  useEffect(() => {
    if (chatMode === "agent") loadAgentContext();
  }, [chatMode, loadAgentContext]);

  const chatExecutor = activeChat?.executor || "neo";

  // Fetched per engine, once, and only for the engine actually in use: the
  // probe reads the CLI's config and its help text, which is work worth doing
  // for the engine answering the next turn and not for the other one.
  useEffect(() => {
    if (chatMode !== "agent" || chatExecutor === "neo") return undefined;
    let cancelled = false;
    setEngineModels((current) => {
      if (current[chatExecutor] !== undefined) return current;
      api
        .externalAgentModels(chatExecutor)
        .then((catalogue) => {
          if (!cancelled) setEngineModels((next) => ({ ...next, [chatExecutor]: catalogue }));
        })
        .catch(() => {
          // A catalogue Neo could not read is not a broken chat: the chip falls
          // back to "Default", which sends no --model and always works.
          if (!cancelled) setEngineModels((next) => ({ ...next, [chatExecutor]: null }));
        });
      return current;
    });
    return () => {
      cancelled = true;
    };
  }, [chatMode, chatExecutor]);

  /**
   * Switch this chat to an engine, and say which one is running turns now.
   *
   * A straight write, because the picker only offers engines that are already
   * usable -- signing in happens in Settings > Engines, before an engine ever
   * reaches this menu. The confirmation stays: the only other visible change is
   * a collapsed box of caveats, and on its own that reads like a failure.
   */
  const handleEngineSelected = useCallback(
    (id) => {
      updateChatAgentSettings({ executor: id });
      if (id === "neo") {
        setChatAgentMessage("");
        return;
      }
      const name = externalAgents.find((agent) => agent.id === id)?.name || "That engine";
      setChatAgentMessage(`Agent turns in this chat run on ${name}.`);
      window.setTimeout(() => setChatAgentMessage(""), 6000);
    },
    [externalAgents, updateChatAgentSettings],
  );

  // There is deliberately no poll here. The badges once needed an 8-second one
  // because nothing else told the sidebar a run had ended; the profile-wide tail
  // now carries every chat's turn.queued, run.started and terminals, the badge
  // reads live stream state before the stored value, and `handleTurnEnd`
  // refreshes the sidebar when a turn finishes. A timer beside all of that would
  // be a second source of truth for the same thing, refetching for the whole
  // duration of every background turn to learn what the stream already said.

  // Setting up Neo's AI ended with another chat model.
  const reloadModels = useCallback(async () => {
    try {
      const [config, providers, models] = await Promise.all([api.llms(), api.llmProviders(), api.llmModels()]);
      setLlms(config.llms || []);
      setSelectedLlmId(config.active_id || "");
      setLlmRegistryProviders(providers.providers || []);
      setLlmRegistryModels(models.models || []);
    } catch (error) {
      setStatusError(`Could not load the models: ${errorMessage(error)}`);
    }
  }, []);
  const [localAi, refreshLocalAi] = useLocalAi(reloadModels);
  // A model set up in Ollama is the one Neo now uses; the message box must say and send that one.
  const handleModelReady = useCallback(() => {
    reloadModels();
    refreshLocalAi();
  }, [refreshLocalAi, reloadModels]);
  // A download goes on in Neo while this page is closed or shows something else.
  const arriving = useModelInstall();
  useEffect(() => modelInstall.whenReady(handleModelReady), [handleModelReady]);
  useEffect(() => { if (!SMALL) modelInstall.resume(); }, []);
  const handleLlmConfigChanged = useCallback((next) => {
    setLlms(next.llms || []);
    setSelectedLlmId(next.active_id || "");
    refreshLocalAi();
  }, [refreshLocalAi]);
  // Setup opens by itself only on a first run, and only while nothing else was begun.
  const firstRun = Boolean(localAi?.firstRun);
  const atRest = activeView === "chat" && !composerValue && !showLlmSettings;
  const atRestRef = useRef(atRest);
  useEffect(() => { atRestRef.current = atRest; }, [atRest]);
  useEffect(() => {
    if (firstRun && atRestRef.current) openLocalSetup();
  }, [firstRun, openLocalSetup]);
  // The card appears once its code is here, so the sidebar never shows a loading line.
  const [localCardLoaded, setLocalCardLoaded] = useState(LocalAiCard.isLoaded);
  useEffect(() => {
    if (localAi?.card) LocalAiCard.preload().then(() => setLocalCardLoaded(true), () => {});
  }, [localAi?.card]);
  //: The model being switched to, while Neo looks at what that changes or asks about it.
  const [switching, setSwitching] = useState(null);
  const [switchNote, setSwitchNote] = useState("");
  const switchNoteTimer = useRef(0);
  const arrivingNow = arriving?.status === "working" ? arriving.message : "";
  const modelNotice = useMemo(() => {
    if (switchNote) return { text: switchNote };
    if (!localAi?.enabled) {
      if (localAi?.why && arrivingNow) {
        return { text: `Neo cannot answer yet. ${arrivingNow}.`, action: "See progress", open: openLocalModels };
      }
      return localAi?.why
        ? { text: `Neo cannot answer yet. ${localAi.why}`, action: "Set up", open: openLocalModels }
        : null;
    }
    if (localAi.chatReady) return null;
    return localAi.busy
      ? { text: "Neo can answer once its AI is set up.", action: "See progress" }
      : { text: localAi.why || "Neo needs a model before it can answer.", action: "Set up" };
  }, [arrivingNow, localAi, openLocalModels, switchNote]);

  // Ask the backend to read ahead what the next message will send: the open
  // chat's prompt and history, then the router's. Event driven only -- Neo
  // opening, a chat opening, a model/mode change, the tab coming back, the
  // composer being focused -- never on a timer. The backend skips work already
  // done and never puts it in front of an answer, so repeats are cheap; the
  // short client-side gap only avoids a request per focus flicker.
  const lastPrepareRef = useRef({ key: "", at: 0 });
  // Only a saved chat (an integer id) has history the server can prepare.
  const preparedChatId = Number.isInteger(activeChat?.id) ? activeChat.id : null;
  const activeChatEffort = activeChat?.effort || "low";
  const prepareNextMessage = useCallback((force = false) => {
    if (!selectedLlmId) return;
    const key = `${selectedLlmId}|${preparedChatId}|${activeChatEffort}|${memoryEnabled}|${memoryIncognito}`;
    const now = Date.now();
    if (!force && lastPrepareRef.current.key === key && now - lastPrepareRef.current.at < 5000) return;
    lastPrepareRef.current = { key, at: now };
    api.warmChatModel({
      effort: activeChatEffort,
      timezone: browserChatContext().timezone,
      chat_id: preparedChatId,
      memory_enabled: memoryEnabled,
      memory_incognito: memoryIncognito,
    }).catch(() => {});
  }, [selectedLlmId, preparedChatId, activeChatEffort, memoryEnabled, memoryIncognito]);

  useEffect(() => { prepareNextMessage(true); }, [prepareNextMessage]);
  const handleComposerFocus = useCallback(() => prepareNextMessage(), [prepareNextMessage]);

  useEffect(() => {
    const onVisible = () => { if (document.visibilityState === "visible") prepareNextMessage(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [prepareNextMessage]);

  /**
   * Put a chat's thread on screen, or refresh the one that is there.
   *
   * Every load that can change what the view shows comes through here, so this
   * is where the order is kept. A navigation (`intent` other than "refresh":
   * a click, a link, Back, bootstrap) becomes the chat the view wants, marks it
   * in the sidebar at once and cancels the navigation before it. A refresh (a
   * turn ending, an agent starting, a compaction) never moves the view: if the
   * person has asked for another chat meanwhile, its thread is returned for the
   * caller's own use and nothing goes on screen. Only the load
   * `shouldCommitLoad` accepts commits the transcript, the active chat, the
   * highlight and the address; a superseded one resolves to its thread (or to
   * `null` when cancelled) without an error, so a caller's fallback -- such as
   * bootstrap opening a new chat -- runs only for a real failure.
   */
  const loadChat = useCallback(async (chatId, options = {}) => {
    const view = chatViewRef.current;
    const navigate = options.intent !== "refresh";
    const seq = ++view.seq;
    let signal;
    if (navigate) {
      view.navSeq = seq;
      view.target = chatId;
      view.controller?.abort();
      view.controller = typeof AbortController === "function" ? new AbortController() : null;
      signal = view.controller?.signal;
      setPendingChatId(chatId);
    }
    let thread;
    try {
      thread = await api.getChat(chatId, { signal });
    } catch (error) {
      // Superseded: the navigation that replaced this one owns the highlight
      // and any error; a refresh of a chat no longer wanted is nobody's news.
      const superseded = navigate ? view.navSeq !== seq : view.target !== null && view.target !== chatId;
      if (error?.name === "AbortError" || superseded) return null;
      if (navigate) {
        view.controller = null;
        setPendingChatId(null);
      }
      throw error;
    }
    if (!shouldCommitLoad(view, { seq, navigate, chatId })) return thread;
    view.committed = seq;
    view.target = chatId;
    if (navigate) {
      view.controller = null;
      setPendingChatId(null);
    }
    setActiveChat(mergeServerChat(thread.chat));
    setMessages(thread.messages);
    showAhead(thread.chat.id, thread.waiting);
    // Same tick as the messages, so anything it clears goes in the same render.
    options.onApplied?.(thread);
    setSelectedProjectId(thread.chat.project_id);
    localStorage.setItem("neo-active-chat-id", String(thread.chat.id));
    if (options.history !== "none" && !pageOpenRef.current) {
      updatePermalink(chatPermalink(thread.chat.id, thread.chat.project_id), { replace: options.history === "replace" });
    }
    // The transcript already carries any finished agent turn, so the only thing
    // left to establish is where to start watching -- and whether something is
    // still going, which is what a reload has to rejoin rather than orphan.
    const runningTurn = thread.messages.find(
      (message) => message.agent && ACTIVE_RUN_STATUSES.has(message.agent.session?.status),
    );
    // Re-attaching is only for a turn this browser is not already watching. The
    // live stream is the fresher source, and it has been running the whole time
    // -- overwriting its entry with a REST snapshot would rewind the timer on a
    // chat that never stopped.
    // A message written ahead starts right behind the turn before it, so the one that is
    // known here may already be over: Stop has to reach the one that runs.
    const known = turnsRef.current.get(thread.chat.id);
    const another = (id) => !known || !isTurn(known, { generation_id: id });
    if (runningTurn) {
      if (another(runningTurn.agent.session.id)) {
        setTurnFor(thread.chat.id, {
          kind: "agent",
          generationId: null,
          stopping: false,
          sessionId: runningTurn.agent.session.id,
          startedAt: parseNeoTimestamp(runningTurn.agent.session.started_at) || Date.now(),
        });
      }
      return thread;
    }
    const generation = await api.activeChatGeneration(thread.chat.id).catch(() => null);
    if (generation) {
      if (another(generation.id)) {
        setTurnFor(thread.chat.id, {
          kind: "chat",
          sessionId: null,
          stopping: false,
          generationId: generation.id,
          startedAt:
            parseNeoTimestamp(generation.started_at || generation.created_at) || Date.now(),
        });
      }
    } else if (known) {
      setTurnFor(thread.chat.id, null);
    }
    return thread;
  }, [mergeServerChat, setTurnFor, showAhead]);

  // A proposal's resolution is server state now, so the transcript only needs
  // the stamped metadata swapped in. Patching the one message keeps the scroll
  // position where a reload of the whole thread would not, and the next
  // loadChat reads back exactly the same thing from the database.
  const handleProposalResolved = useCallback((messageId, proposal) => {
    setMessages((current) =>
      current.map((message) =>
        message.id === messageId
          ? { ...message, metadata: { ...message.metadata, calendar_proposal: proposal } }
          : message,
      ),
    );
  }, []);

  const createActiveChat = useCallback(
    async (projectId = null, options = {}) => {
      if (createChatPromiseRef.current) {
        return createChatPromiseRef.current;
      }
      const creation = (async () => {
        const view = chatViewRef.current;
        const asked = view.seq;
        const chat = await api.createChat(projectId);
        // Left for another chat meanwhile, unless a new one is wanted again.
        if (options.yields && view.seq !== asked && view.target !== NEW_CHAT_TARGET) return chat;
        // A new chat is a view change like any navigation: it becomes the chat
        // the view wants, so no load still in flight can replace it.
        view.committed = ++view.seq;
        if (view.target === NEW_CHAT_TARGET && sendWhenOpen.current?.chatId === NEW_CHAT_TARGET) {
          sendWhenOpen.current.chatId = chat.id;
        }
        view.target = chat.id;
        setChatsMade((count) => count + 1);
        setPendingChatId(null);
        setActiveChat(chat);
        if (options.resetMessages !== false) {
          setMessages([]);
        }
        setSelectedProjectId(chat.project_id);
        localStorage.setItem("neo-active-chat-id", String(chat.id));
        // An empty chat is reused rather than replaced, so asking for a new one
        // twice can land on the thread already in the address bar. Pushing there
        // would stack identical entries and turn one Back press into several.
        const current = parsePermalink();
        const samePlace =
          (current?.type === "chat" || current?.type === "projectChat") && current.id === chat.id;
        if (!pageOpenRef.current) {
          updatePermalink(chatPermalink(chat.id, chat.project_id), {
            replace: options.history === "replace" || samePlace,
          });
        }
        await refreshSidebar();
        return chat;
      })();
      createChatPromiseRef.current = creation;
      try {
        return await creation;
      } finally {
        if (createChatPromiseRef.current === creation) {
          createChatPromiseRef.current = null;
        }
      }
    },
    [refreshSidebar],
  );

  // Finished background turns waiting to be acknowledged. Keyed by the event's
  // sequence number, which is unique across the whole profile.
  const [turnNotices, setTurnNotices] = useState([]);
  const pushTurnNotice = useCallback((chatId, event) => {
    setTurnNotices((current) => {
      if (current.some((notice) => notice.id === event?.seq)) return current;
      // One per conversation: the newest thing to know about it replaces the last.
      return [
        ...current.filter((notice) => notice.chatId !== chatId),
        {
          id: event?.seq ?? `${chatId}-${Date.now()}`,
          chatId,
          outcome: event?.type ?? "run.completed",
        },
      ];
    });
  }, []);
  const pushNews = useCallback((event) => {
    setTurnNotices((current) => (current.some((notice) => notice.id === event.id) ? current : [
      ...current,
      { id: event.id, chatId: null, outcome: event.type, title: event.title },
    ]));
  }, []);
  const dismissTurnNotice = useCallback(
    (id) => setTurnNotices((current) => current.filter((notice) => notice.id !== id)),
    [],
  );

  // The stream is opened before the handler exists, and reaches it through a ref.
  // The two genuinely are circular -- the handler clears stream state, the stream
  // calls the handler -- and naming `clearStream` in the handler's dependency
  // array before this line has run is a crash on the first render, not a warning.
  const turnEndRef = useRef(null);
  const { streams, clear: clearStream } = useChatStreams({
    onTurnEnd: (chatId, event) => turnEndRef.current?.(chatId, event),
    onWaiting: (chatId, event) => {
      if (event.sent) refreshSidebar().catch(() => {});
      if (chatId !== streamChatIdRef.current) return;
      // One that went out is a message of the conversation now, and a turn of its own.
      if (event.sent) loadChat(chatId, { history: "none", intent: "refresh" }).catch(() => {});
      else {
        const asked = ++aheadSeqRef.current.asked;
        api.waitingMessages(chatId).then((list) => {
          if (streamChatIdRef.current === chatId) showAhead(chatId, list, asked);
        }).catch(() => {});
      }
    },
    onWorkflow: (chatId, event) => {
      // The workflow page shows this itself.
      if (activeView === "workflows" && !document.hidden) return;
      pushTurnNotice(chatId, event);
      refreshSidebar().catch(() => {});
    },
    onAsk: (chatId, event) => {
      if (isFresh(event) && shouldNotify({
        chatId, visibleChatId: visibleChatIdRef.current, hidden: document.hidden,
      })) pushTurnNotice(chatId, event);
    },
    // The research page shows this itself.
    onNews: (event) => { if (activeView !== "research" || document.hidden) pushNews(event); },
  });
  // A question that was answered, or is being looked at, needs no notice any more.
  useEffect(() => {
    setTurnNotices((current) => {
      const kept = current.filter((notice) => notice.outcome !== "approval.required"
        || (streams.get(notice.chatId)?.approval && notice.chatId !== activeChatId));
      return kept.length === current.length ? current : kept;
    });
  }, [streams, activeChatId]);
  const live = (activeChatId && streams.get(activeChatId)) || IDLE;
  // Optional downloads (panel code) wait while any reply is being written, so a
  // model running on this machine is not competing with them (performance.js).
  useEffect(() => { setGenerating(streams.size > 0 || agentBusy); }, [streams, agentBusy]);

  /**
   * Fold a finished turn into the transcript, whichever chat it belonged to.
   *
   * A turn ends by writing a message row, so the thread is reloaded and the live
   * state stands down rather than lingering as a second copy of what is now on
   * the page. The chat comes from the event rather than from what is on screen,
   * because the whole point is that the turn may have finished somewhere the
   * user is not looking -- reading the visible chat here would have cleared the
   * spinner on whatever they had switched to instead.
   */
  const maybeAutoCompact = useCallback(
    async (chatId, chatMessages) => {
      // Same math ContextWindowIndicator uses, so "100%" here matches what the
      // ring shows -- checked once the turn has actually finished, never mid-stream.
      const latest = [...chatMessages]
        .reverse()
        .find((message) => Number.isFinite(message.total_tokens));
      if (!latest || lastAutoCompactedRef.current.get(chatId) === latest.id) return;
      const used = sumTotalTokens(chatMessages);
      const windowSize = resolveContextWindow(latest, contextWindowIndex);
      const pct = windowSize ? (used / windowSize) * 100 : null;
      if (pct === null || pct < 100) return;
      lastAutoCompactedRef.current.set(chatId, latest.id);
      try {
        const result = await api.compactChat(chatId);
        if (result.compacted_message_count > 0 && streamChatIdRef.current === chatId) {
          await loadChat(chatId, { history: "none", intent: "refresh" });
        }
      } catch {
        // Silent: a background convenience, not a user-initiated action --
        // the percentage simply stays elevated and the manual button remains.
      }
    },
    [contextWindowIndex, loadChat],
  );

  const handleTurnEnd = useCallback(
    async (chatId, event) => {
      if (!chatId) return;
      const visible = chatId === streamChatIdRef.current;
      if (event?.goes_on) {
        // The agent took this message over and is starting on it. Its place in the thread is
        // fetched; the live state stays, because its first steps may already be in it.
        if (visible) await loadChat(chatId, { history: "none", intent: "refresh" }).catch(() => {});
        refreshSidebar().catch(() => {});
        return;
      }
      let why = event?.type === "run.failed" && visible ? event.error : "";
      try {
        // `loadChat` switches what is on screen, so it is only right for the chat
        // already there. A background chat is fetched instead -- which costs one
        // request per finished background turn, and buys a chat that crosses its
        // context limit while you are elsewhere still being compacted rather than
        // waiting until you next open it.
        const thread = visible
          ? await loadChat(chatId, {
            history: "none",
            intent: "refresh",
            // The saved reply and the live one would otherwise share the screen
            // for the round trip `loadChat` still has to make. Cleared only once
            // the reply is actually in the thread, so the pane never blanks.
            onApplied: (applied) => {
              const last = applied.messages?.[applied.messages.length - 1];
              const there = last?.role === "assistant" || last?.unanswered || (event?.message_id
                && applied.messages?.some((message) => message.id === event.message_id));
              if (there) clearStream(chatId, event);
            },
          })
          : await api.getChat(chatId);
        // It stands under the question, where it also is after a reload.
        if (!thread || thread.messages?.at(-1)?.unanswered) why = "";
        // `null` only when the person moved on mid-read; there is no thread to check.
        if (thread) await maybeAutoCompact(chatId, thread.messages || []);
      } catch (error) {
        if (visible) why = why || `Could not reload the chat: ${errorMessage(error)}`;
      }
      if (why) setStatusError(why);
      endTurnFor(chatId, event);
      guardFor(chatId).release();
      // Dropped here at the latest: until the transcript above holds the turn,
      // this buffer is the only copy of what it said, and clearing it earlier
      // would blank the pane for the moment in between. A visible chat whose
      // reply landed was already cleared with it (`onApplied`); this covers the
      // rest, and clearing twice is a no-op.
      clearStream(chatId, event);
      if (
        !event?.workflow
        && shouldNotify({
          chatId,
          visibleChatId: visibleChatIdRef.current,
          hidden: document.hidden,
        })
      ) {
        pushTurnNotice(chatId, event);
      }
      refreshSidebar().catch(() => {});
    },
    [
      loadChat,
      refreshSidebar,
      maybeAutoCompact,
      endTurnFor,
      guardFor,
      clearStream,
      pushTurnNotice,
    ],
  );
  turnEndRef.current = handleTurnEnd;

  // Chats that finished while the user was elsewhere, so the badge can say so
  // until they look. Cleared when the chat is opened -- "done" is news, and news
  // that has been read stops being a badge.
  const [finishedChatIds, setFinishedChatIds] = useState(() => new Set());
  useEffect(() => {
    if (!turnNotices.length) return;
    setFinishedChatIds((current) => {
      const next = new Set(current);
      for (const notice of turnNotices) {
        if (notice.chatId && !["run.cancelled", "approval.required"].includes(notice.outcome)) next.add(notice.chatId);
      }
      return next;
    });
  }, [turnNotices]);
  useEffect(() => {
    if (activeChatId === null) return;
    setFinishedChatIds((current) => {
      if (!current.has(activeChatId)) return current;
      const next = new Set(current);
      next.delete(activeChatId);
      return next;
    });
  }, [activeChatId]);

  // The badge reads from the live stream first and the sidebar payload second.
  // The stream is up to eight seconds fresher than a refetch, which is the
  // difference between a badge that tracks the work and one that lags it.
  const chatTitlesById = useMemo(() => {
    const titles = new Map();
    for (const chat of sidebar.chats || []) titles.set(chat.id, chat.title);
    for (const project of sidebar.projects || []) {
      for (const chat of project.chats || []) titles.set(chat.id, chat.title);
    }
    return titles;
  }, [sidebar]);

  // Rebuilt only when some chat's status changes (see `chatStatus.js`), so a
  // streamed token that changes no badge hands the sidebar the same function.
  const statusKey = chatStatusKey(streams, turns, finishedChatIds);
  const statusFor = useMemo(
    () => createStatusFor(streams, turns, finishedChatIds),
    // The key is the complete input; the maps themselves change every frame.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [statusKey],
  );

  const [showRunning, setShowRunning] = useState(false);
  const [running, lookAtRunning] = useRunning(`${statusKey} ${ahead.messages.length}`, !SMALL);
  const runningWords = runningSummary(running.going, {
    chatId: activeView === "chat" ? activeChat?.id ?? null : null, view: activeView,
  });
  function openRunningItem(item) {
    setShowRunning(false);
    if (item.kind === "research") {
      openResearch();
      setResearchToOpen({ id: item.id });
    } else if (item.kind === "workflow") openWorkflows();
    else if (item.chat_id !== null) handleOpenChat(item.chat_id);
  }

  // How many threads are mid-turn, for the sign-out confirmation. Counted off
  // the same `statusFor` the sidebar badges with, so the dialog and the dots
  // beside the chat titles can never disagree about what is still working.
  const workingChatCount = useMemo(() => {
    const everyChat = [...sidebar.chats, ...sidebar.projects.flatMap((project) => project.chats)];
    const working = new Set();
    for (const chat of everyChat) {
      if (ACTIVE_RUN_STATUSES.has(statusFor(chat))) working.add(chat.id);
    }
    return working.size;
  }, [sidebar, statusFor]);

  useEffect(() => {
    if (bootstrapped.current) {
      return;
    }
    bootstrapped.current = true;

    // The sidebar is up long before the last of this is, on a slow computer by
    // seconds. A chat opened from it meanwhile is where the person wants to be.
    const view = chatViewRef.current;
    const asked = view.seq;

    async function bootstrap() {
      setStatusError("");
      try {
        const nextSidebar = await refreshSidebar();
        try {
          const llmConfig = await api.llms();
          setLlms(llmConfig.llms || []);
          setSelectedLlmId(llmConfig.active_id || "");
        } catch (error) {
          setStatusError(`Could not load LLM configurations: ${errorMessage(error)}`);
        }
        try {
          const [providers, models] = await Promise.all([api.llmProviders(), api.llmModels()]);
          setLlmRegistryProviders(providers.providers || []);
          setLlmRegistryModels(models.models || []);
        } catch {
          // Context-window lookups just degrade to "unknown" per message -- never
          // worth surfacing an error over, let alone blocking the rest of bootstrap.
        }
        const params = new URLSearchParams(window.location.search);
        const permalink = parsePermalink();
        const openChatId = parseQueryId(params, "open_chat");
        const deleteChatId = parseQueryId(params, "request_delete_chat");
        const deleteProjectId = parseQueryId(params, "request_delete_project");
        const newProjectChatId = parseQueryId(params, "new_project_chat");
        const selectedProjectIdFromQuery = parseQueryId(params, "select_project");
        // Back from a connected account's sign-in: the OAuth callback returns to
        // `/?integration=connected` (or `failed`). Nothing read that, so the
        // person landed on a chat with no word about whether it worked. The chat
        // still loads underneath; Settings opens on the section that says.
        const integrationOutcome = params.get("integration");
        if (integrationOutcome === "connected" || integrationOutcome === "failed") {
          setIntegrationReturn(integrationOutcome);
          setSettingsSection("accounts");
        }
        if (view.seq !== asked) return;

        if (permalink?.type === "project" || permalink?.type === "projects") {
          setInitialProjectId(permalink.id);
          setShowProjects(true);
          clearSidebarQueryActions();
          return;
        }

        if (permalink?.type === "chat" || permalink?.type === "projectChat") {
          try {
            await loadChat(permalink.id, { history: "replace" });
          } catch {
            await createActiveChat(null, { history: "replace", yields: true });
          }
          clearSidebarQueryActions();
          return;
        }

        // The chat still loads, under the page.
        if (permalink?.type === "page") openPageAt(permalink.id);

        if (selectedProjectIdFromQuery) {
          setSelectedProjectId(selectedProjectIdFromQuery);
        }

        if (deleteChatId) {
          const chat =
            findChatInSidebar(nextSidebar, deleteChatId) ??
            (await api.getChat(deleteChatId).then((thread) => thread.chat).catch(() => null));
          if (chat) {
            setPendingDelete({
              type: "chat",
              id: chat.id,
              label: chat.title,
            });
          }
        }

        if (deleteProjectId) {
          const project = findProjectInSidebar(nextSidebar, deleteProjectId);
          if (project) {
            setPendingDelete({
              type: "project",
              id: project.id,
              label: project.name,
              chatCount: project.chats.length,
            });
          }
        }

        if (newProjectChatId) {
          await createActiveChat(newProjectChatId, { history: "replace", yields: true });
          clearSidebarQueryActions();
          return;
        }

        if (openChatId) {
          try {
            await loadChat(openChatId, { history: "replace" });
          } finally {
            clearSidebarQueryActions();
          }
          return;
        }

        const storedChatId = Number(localStorage.getItem("neo-active-chat-id"));
        if (storedChatId && !SMALL) {
          try {
            await loadChat(storedChatId, { history: "replace" });
            clearSidebarQueryActions();
            return;
          } catch {
            localStorage.removeItem("neo-active-chat-id");
          }
        }
        await createActiveChat(selectedProjectIdFromQuery, { history: "replace", yields: true });
        clearSidebarQueryActions();
      } catch (error) {
        setStatusError(errorMessage(error));
      }
    }

    bootstrap().finally(() => setOpensBegun(false));
  }, [createActiveChat, loadChat, openPageAt, refreshSidebar]);

  useEffect(() => {
    async function restorePermalink() {
      sendWhenOpen.current = null; // gone back from where it would have been sent
      const permalink = parsePermalink();
      if (permalink?.type === "chat" || permalink?.type === "projectChat") {
        closeWorkspaces();
        await loadChat(permalink.id, { history: "none" }).catch((error) => setStatusError(errorMessage(error)));
      } else if (permalink?.type === "project" || permalink?.type === "projects") {
        closeWorkspaces();
        setInitialProjectId(permalink.id);
        setShowProjects(true);
      } else if (permalink?.type === "page") {
        openPageAt(permalink.id);
      } else {
        closeWorkspaces();
      }
    }
    window.addEventListener("popstate", restorePermalink);
    return () => window.removeEventListener("popstate", restorePermalink);
  }, [closeWorkspaces, loadChat, openPageAt]);

  useEffect(() => {
    visibleChatIdRef.current = underDialogs === "chat" ? activeChat?.id ?? null : null;
  }, [activeChat?.id, underDialogs]);

  async function handleCreateProject(name) {
    setStatusError("");
    try {
      const project = await api.createProject(name);
      setSelectedProjectId(project.id);
      setShowNewProjectForm(false);
      await refreshSidebar();
    } catch (error) {
      setStatusError(errorMessage(error));
    }
  }

  async function handleNewChat(projectId = null) {
    setStatusError("");
    const previousChatId = activeChat?.id ?? null;
    visibleChatIdRef.current = null;
    // A new chat outranks any chat-open still on the way: cancel it, and hold the
    // view on "the new chat" so nothing lands in the gap before it exists.
    const view = chatViewRef.current;
    view.controller?.abort();
    view.controller = null;
    view.navSeq = ++view.seq;
    view.target = NEW_CHAT_TARGET;
    setPendingChatId(null);
    try {
      // Every workspace, not the four this used to name. The panels have no back
      // button any more -- the sidebar is the way out of them -- so a half-closed
      // set here reads as "New chat does nothing": the chat is made, and Compare
      // Models or the Gallery is still the thing on screen.
      closeWorkspaces();
      setInitialProjectId(null);
      const chat = await createActiveChat(projectId, { yields: true });
      if (view.target === chat.id) visibleChatIdRef.current = chat.id;
    } catch (error) {
      visibleChatIdRef.current = previousChatId;
      sendWhenOpen.current = null;
      // No new chat after all: the one still on screen is what the view wants.
      if (view.target === NEW_CHAT_TARGET) view.target = previousChatId;
      setStatusError(errorMessage(error));
    }
  }

  async function handleOpenChat(chatId) {
    setStatusError("");
    const previousChatId = activeChat?.id ?? null;
    visibleChatIdRef.current = null;
    try {
      closeWorkspaces();
      setInitialProjectId(null);
      // The row is marked at once by `loadChat`; the thread follows. A later
      // click supersedes this one quietly, so only an applied load is "visible".
      let applied = false;
      await loadChat(chatId, { onApplied: () => { applied = true; } });
      if (applied) visibleChatIdRef.current = chatId;
    } catch (error) {
      visibleChatIdRef.current = previousChatId;
      setStatusError(errorMessage(error));
    }
  }

  // Pin, archive and rename go through the chat's writer: the row changes on
  // the click, at most one save per chat is in flight, a failure puts back only
  // what it asked for, and the sidebar is re-read once each settles.
  function handlePinChat(chat, pinned) {
    setStatusError("");
    writerFor(chat.id).set({ pinned }, chat);
  }

  function handleArchiveChat(chat, archived) {
    setStatusError("");
    // Both lists change at once -- the row leaves one and joins the other, and
    // the Archived heading's count moves with it. The row is hidden from the
    // live list at once, but the sidebar is still re-read after the save, which
    // is what settles where everything really is.
    writerFor(chat.id).set({ archived }, chat);
  }

  function handleRenameChat(chat, title) {
    setStatusError("");
    // The header reads from activeChat, so the open conversation retitles with
    // the row, before the server has answered.
    writerFor(chat.id).set({ title }, chat);
  }

  function handleDeleteChat(chat) {
    setPendingDelete({
      type: "chat",
      id: chat.id,
      label: chat.title,
    });
  }

  function handleDeleteProject(project) {
    setPendingDelete({
      type: "project",
      id: project.id,
      label: project.name,
      chatCount: project.chats.length,
    });
  }

  async function confirmDeletion() {
    if (!pendingDelete) {
      return;
    }
    const target = pendingDelete;
    setStatusError("");
    if (target.type === "edit") {
      setPendingDelete(null);
      await handleSaveEditedMessage(target.message, target);
      return;
    }

    try {
      const context = { memoryEnabled, memoryIncognito, discard: target.work?.digest };
      if (target.type === "chat") {
        await api.deleteChat(target.id, context);
      } else {
        await api.deleteProject(target.id, context.discard);
      }
    } catch (error) {
      setPendingDelete(error.detail?.code === "copy_work"
        ? { ...target, work: error.detail, error: "" }
        : { ...target, error: errorMessage(error) });
      return;
    }

    // The row is gone, so the dialog has done its job. Closing it here rather than
    // after the follow-up below is what stops a failure in that follow-up from leaving
    // a confirmed deletion on screen, which read as "delete did nothing" and invited
    // repeated DELETEs for a row that no longer existed.
    setPendingDelete(null);

    try {
      if (target.type === "chat") {
        if (activeChat?.id === target.id) {
          await createActiveChat(selectedProjectId);
        }
      } else {
        if (selectedProjectId === target.id || activeChat?.project_id === target.id) {
          await createActiveChat(null);
        }
        setSelectedProjectId(null);
      }
    } catch (error) {
      setStatusError(errorMessage(error));
    } finally {
      // Opening a replacement chat is a convenience; the sidebar still has to lose the
      // deleted row even when that convenience fails.
      try {
        await refreshSidebar();
      } catch (error) {
        setStatusError(errorMessage(error));
      }
    }
  }

  async function copyText(text) {
    const copied = await copyToClipboard(text);
    if (!copied) setStatusError(COPY_FAILED_MESSAGE);
    return copied;
  }

  function handleEditMessage(message) {
    setEditingMessageId(message.id);
    setEditingValue(message.content);
  }

  /** ``asked``: the edit as it was when its warning came up. The editor may hold another by now. */
  async function handleSaveEditedMessage(message, asked = null) {
    const cleaned = asked?.content ?? editingValue.trim();
    const chatId = asked?.chatId ?? activeChat?.id;
    if (!cleaned) {
      return;
    }
    if (typeof message.id !== "number") {
      setMessages((current) =>
        current.map((item) => (item.id === message.id ? { ...item, content: cleaned } : item)),
      );
      setComposerValue(cleaned);
      setEditingMessageId(null);
      setEditingValue("");
      return;
    }
    if (!chatId) {
      return;
    }
    setStatusError("");
    try {
      await answerMessage(message, cleaned, { chatId, discard: asked?.work.digest });
      if (editingNow.current === message.id) {
        setEditingMessageId(null);
        setEditingValue("");
      }
    } catch (error) {
      if (error.detail?.code === "copy_work") setPendingDelete({ type: "edit", message, chatId, content: cleaned, work: error.detail });
      else setStatusError(errorMessage(error));
    }
  }

  /** Answer a message that is in the chat already; what came after it goes. */
  async function answerMessage(message, content, { chatId = activeChat.id, discard = null, onlyLast = false } = {}) {
    const result = await api.rerunChatMessage(
      chatId,
      message.id,
      content,
      selectedLlmId || null,
      createRequestId(),
      { ...browserChatContext(), memoryEnabled, memoryIncognito, discard, onlyLast },
    );
    setMessages((current) => {
      const index = current.findIndex((item) => item.id === message.id);
      if (index === -1) return current;
      return current.slice(0, index + 1).map((item) =>
        item.id === message.id ? { ...item, content, unanswered: null, arrived: null } : item,
      );
    });
    setTurnFor(chatId, {
      kind: "chat",
      generationId: result.generation.id,
      startedAt: parseNeoTimestamp(result.generation.created_at) || Date.now(),
      stopping: false,
    });
  }

  /** The last question again, after a try that brought no answer. */
  async function answerAgain(message) {
    if (!activeChat?.id || sending) return;
    const guard = guardFor(activeChat.id);
    if (guard.begin() === null) return;
    setStatusError("");
    try {
      await answerMessage(message, message.content, { onlyLast: true });
    } catch (error) {
      if (error.detail?.code === "went_on" && streamChatIdRef.current === activeChat.id) {
        await loadChat(activeChat.id, { history: "none", intent: "refresh" }).catch(() => {});
      }
      setStatusError(error.detail?.code === "went_on" ? "This chat went on in another window, so nothing was asked again." : errorMessage(error));
    } finally {
      guard.release();
    }
  }

  /**
   * Start the next turn, of whichever kind the composer asked for.
   *
   * One path for both: the send, the guard against a double click, the optimistic
   * user bubble and the failure handling are the same work either way. Only the
   * `mode` differs, and what the server does with it.
   */
  function finishDisclosureDecision(shown, approved) {
    setPendingDisclosures((current) => current.filter((one) => one !== shown));
    shown?.resolve(approved);
  }

  async function approvePendingDisclosure() {
    const shown = pendingDisclosure;
    if (!shown) return;
    try {
      const { token } = await api.disclosureCsrf();
      await api.approveDisclosure(shown.id, token);
      finishDisclosureDecision(shown, true);
    } catch (error) {
      setStatusError(`Could not approve that context: ${errorMessage(error)}`);
    }
  }

  async function openDisclosureGrants() {
    if (!activeChat?.id) return;
    try {
      const grants = await api.listDisclosures(activeChat.id);
      setDisclosureGrants({ chatId: activeChat.id, grants });
    } catch (error) {
      setStatusError(`Could not load shared context: ${errorMessage(error)}`);
    }
  }

  async function openDisclosurePicker() {
    setShowDisclosurePicker(true);
    try {
      const result = await api.notesList({ limit: 50, includeBody: false });
      setDisclosureNotes((result.notes || []).filter((note) =>
        note.content_format === "markdown" && !note.deleted));
    } catch (error) {
      setDisclosureNotes([]);
      setStatusError(`Could not load notes for sharing: ${errorMessage(error)}`);
    }
  }

  async function revokeDisclosureGrant(id) {
    try {
      const { token } = await api.disclosureCsrf();
      await api.revokeDisclosure(id, token);
      setDisclosureGrants((current) => current && {
        ...current,
        grants: current.grants.map((grant) => grant.id === id
          ? { ...grant, status: "revoked" } : grant),
      });
    } catch (error) {
      setStatusError(`Could not revoke shared context: ${errorMessage(error)}`);
    }
  }

  /** What goes with a message besides its words, as the chat is set right now. */
  function sendContext(chat, mode, imageIds, files = []) {
    return {
      ...browserChatContext(),
      memoryEnabled,
      memoryIncognito,
      mode,
      repoId: chat.repo_id ?? null,
      chatCopy: mode === "agent" && chat.id === activeChat?.id ? chatCopy : undefined,
      agentMode: chat.agent_mode ?? null,
      agentDefinitionId: chat.agent_definition_id ?? null,
      executor: chat.executor ?? null,
      effort: chat.effort ?? null,
      imageIds,
      fileIds: files.map((file) => file.id),
    };
  }

  /**
   * A message that did not go out stands in the box again, with what was attached. In a chat
   * that is not on the screen it waits until the person is back there.
   */
  function putBack(message, chatId, why = "") {
    // While another chat opens, the box holds what is for that one.
    if (streamChatIdRef.current !== chatId || openingRef.current != null) {
      unsentRef.current.set(chatId, [...(unsentRef.current.get(chatId) ?? []), { message, why }]);
      return;
    }
    const { prompt, files = [], images = [] } = message;
    setComposerValue((current) => [prompt, current].filter(Boolean).join("\n"));
    if (files.length) setChatAttachments((current) => [...files, ...current]);
    if (images.length) setChatImages((current) => [...images, ...current]);
    if (why) setStatusError(why);
  }
  const unsentRef = useRef(new Map());
  const openingRef = useRef(null);
  openingRef.current = pendingChatId;

  /** Resolves to false when it was not taken at all, because something else is being sent. */
  async function sendPrompt(prompt, turnMode = "chat", imageIds = [], onUnsent = null, files = []) {
    // `sending` catches a send started by another flow (a rerun, or a generation resumed
    // after reload). It cannot catch a second click in the same tick, because it only
    // becomes true on the next render -- that window is what the guard closes.
    if (!prompt || sending) {
      return false;
    }
    // A chat that does not exist yet cannot have a guard of its own, and two
    // clicks in that state must still collapse into one chat -- which is what
    // `createActiveChat`'s in-flight promise already guarantees. For an existing
    // chat the guard is per chat, so a send here never refuses a send elsewhere.
    const guard = guardFor(activeChat?.id ?? NEW_CHAT_GUARD_KEY);
    const requestId = guard.begin();
    if (requestId === null) {
      return false;
    }
    pulseField();

    function restoreUnsent(chatId = activeChat?.id ?? null, why = "") {
      if (onUnsent) onUnsent(chatId, why);
      else putBack({ prompt }, chatId, why);
    }

    const selectedSource = sharedChatMessage?.chatId === activeChat?.id
      ? sharedChatMessage : null;
    let preparedChoice;
    if (selectedSource && turnMode === "agent" && activeChat?.executor !== "neo") {
      try {
        const prepared = await withFolderChoice((choice) =>
          api.changeCopy(activeChat.id, "prepare", { folder_choice: choice, chat_copy: chatCopy }), activeChat);
        preparedChoice = prepared.folder_choice;
        const { token } = await api.disclosureCsrf();
        const draft = await api.previewDisclosure({
          chat_id: activeChat.id,
          request_id: requestId,
          engine: activeChat.executor,
          objective: prompt,
          ...(selectedSource.kind === "note"
            ? { source_note_id: selectedSource.id }
            : { source_message_id: selectedSource.id }),
        }, token);
        const approved = await new Promise((resolve) => setPendingDisclosures((current) => [
          ...current, { ...draft, resolve, chatId: activeChat.id, title: activeChat.title },
        ]));
        if (!approved) {
          restoreUnsent();
          guard.release();
          return;
        }
      } catch (error) {
        restoreUnsent();
        setStatusError(`Could not preview that context: ${errorMessage(error)}`);
        guard.release();
        return;
      }
    }

    setStatusError("");
    setChatAgentMessage("");
    const pendingId = `pending-${Date.now()}`;
    const optimisticMessage = {
      id: pendingId,
      chat_id: activeChat?.id ?? null,
      role: "user",
      content: prompt,
      created_at: new Date().toISOString(),
      metadata: imageIds.length || files.length ? { image_ids: imageIds, files: sentFiles(files) } : undefined,
    };
    // The one place a sent bubble is created, so the one place it is news.
    arrivalsRef.current.mark(arrivalKeyFor(optimisticMessage));
    followRef.current?.toEnd();
    setMessages((current) => [...current, optimisticMessage]);

    let chatId = activeChat?.id ?? null;
    let startedAt = null;
    let started = () => {};
    startingRef.current = new Promise((resolve) => { started = resolve; });
    try {
      const chat = activeChat ?? (await createActiveChat(selectedProjectId, { resetMessages: false }));
      chatId = chat.id;
      // The turn is recorded against the chat before the request is even sent, so
      // Stop has something to stop during the gap between the POST and the first
      // event -- which is exactly when a user reaches for it. Its reply is marked
      // first, so the pending bubble mounts already knowing it is new.
      startedAt = Date.now();
      arrivalsRef.current.mark(replyArrivalKey(chatId, startedAt));
      setTurnFor(chatId, { kind: "chat", startedAt, stopping: false });
      const result = await withFolderChoice((folderChoice) => api.startChatGeneration(
        chat.id,
        prompt,
        selectedLlmId || null,
        requestId,
        { ...sendContext(chat, turnMode, imageIds, files), folderChoice: folderChoice ?? preparedChoice },
      ), chat);
      if (result.agent_session_id) {
        if (selectedSource) setSharedChatMessage(null);
        // An agent turn draws into a row of its own, not a pending reply, so the
        // news moves from the reply's key to the run's row before it loads.
        arrivalsRef.current.consume(replyArrivalKey(chatId, startedAt));
        arrivalsRef.current.mark(agentArrivalKey(result.agent_session_id));
        setTurnFor(chatId, { kind: "agent", sessionId: result.agent_session_id });
        // The run wrote a row to hold its place in the transcript, and the trace
        // draws into that row -- so the thread is reloaded rather than waiting
        // for the first event to imply a turn that is already there.
        if (streamChatIdRef.current === chatId) await loadChat(chatId, { history: "none", intent: "refresh" });
        refreshSidebar().catch(() => {});
      } else {
        setTurnFor(chatId, { kind: "chat", generationId: result.generation.id });
        // A new chat is in the side list from its first message on, not from its first answer.
        if (!activeChat) refreshSidebar().catch(() => {});
      }
    } catch (error) {
      // The user may have switched chats during the round trip, and marking the
      // bubble failed reaches into whatever transcript is loaded now -- so the
      // transcript edits only apply if this is still the chat on screen. The turn
      // state is keyed by chat and is always safe to clear.
      if (streamChatIdRef.current === chatId) {
        setMessages((current) =>
          current.map((message) =>
            message.id === pendingId ? { ...message, failed: true } : message,
          ),
        );
      }
      restoreUnsent(chatId, `${errorMessage(error).replace(/[.\s]*$/, ".")} Your message was not sent, but it was kept.`);
      setTurnFor(chatId, null);
      // No reply is coming, so its mark would only wait out the registry's bound.
      if (startedAt !== null) arrivalsRef.current.consume(replyArrivalKey(chatId, startedAt));
    } finally {
      // A send that failed has no turn to end, so nothing else will release this.
      // A send that succeeded is released again by `handleTurnEnd`; releasing a
      // guard twice is harmless, leaving one held forever is not.
      guard.release();
      started();
    }
  }

  async function handleAttachFiles(files) {
    setAttachingFiles(true);
    setAttachError("");
    try {
      const uploaded = [];
      const enrolled = [];
      const refused = [];
      for (const file of files) {
        // An image goes to the gallery, where it is described, embedded and
        // remembered. Everything else stays a plain workspace file.
        try {
          if (isPicture(file)) {
            const data = await api.uploadGalleryImage(file, {
              origin: "paste",
              chatId: activeChat?.id ?? null,
            });
            enrolled.push(data.item);
          } else {
            const data = await api.uploadFile(file);
            uploaded.push(data.file);
          }
        } catch (error) {
          refused.push(files.length > 1 ? `${file.name}: ${errorMessage(error)}` : errorMessage(error));
        }
      }
      if (refused.length) setAttachError(refused.join(" "));
      if (uploaded.length) setChatAttachments((current) => [...current, ...uploaded]);
      if (enrolled.length) {
        setChatImages((current) => {
          const seen = new Set(current.map((item) => item.id));
          return [...current, ...enrolled.filter((item) => !seen.has(item.id))];
        });
      }
    } catch (error) {
      setAttachError(errorMessage(error));
    } finally {
      setAttachingFiles(false);
    }
  }

  const dropping = useFileDrop(activeView === "chat" && !attachingFiles ? ({ files, folder }) => {
    if (files.length) handleAttachFiles(files);
    if (folder) setAttachError("A folder cannot be attached. Open it with the + button to work in it.");
    composerRef.current?.focus();
  } : null);

  function handleRemoveAttachment(fileId) {
    setChatAttachments((current) => current.filter((file) => file.id !== fileId));
    setChatImages((current) => current.filter((item) => item.id !== fileId));
  }

  // A document is read in the background after it is attached, and its chip says how far.
  const readingNow = chatAttachments.filter((file) => file.metadata?.reading === "waiting").map((file) => file.id).join(" ");
  useEffect(() => {
    if (!readingNow) return undefined;
    let over = false;
    const timer = setInterval(async () => {
      const found = await Promise.all(readingNow.split(" ").map((id) => api.file(id).catch(() => null)));
      if (over) return;
      const changed = new Map(found.filter(Boolean).map(({ file, progress }) => [file.id, { ...file, progress }]));
      setChatAttachments((current) => current.map((file) => changed.get(file.id) ?? file));
    }, 1000);
    return () => { over = true; clearInterval(timer); };
  }, [readingNow]);

  const stoppedByHand = useRef(false);
  /** Stop whatever is running, whichever kind it is. */
  async function handleStopGeneration() {
    if (!activeTurn || !activeChat?.id || stopping) return;
    stoppedByHand.current = true;
    if (talk.on) stopReading();
    setTurnFor(activeChat.id, { stopping: true });
    try {
      if (activeTurn.kind === "agent") await api.cancelAgentSession(activeTurn.sessionId);
      else await api.cancelChatGeneration(activeChat.id, activeTurn.generationId);
      // The tail sees the cancellation and tears the live state down.
    } catch (error) {
      setTurnFor(activeChat.id, { stopping: false });
      setStatusError(`Could not stop the response: ${errorMessage(error)}`);
    }
  }

  /** Keep a message for after what is running, or with ``now`` bring it into that. */
  async function writeAhead(prompt, imageIds, now, onUnsent, files = []) {
    const chat = activeChat;
    if (sharedChatMessage?.chatId === chat.id) {
      onUnsent(chat.id, "What you share with a message needs your OK first, so send it once Neo is done.");
      return;
    }
    const key = createRequestId();
    const mode = chatMode === "agent" ? "agent" : "chat";
    const asked = ++aheadSeqRef.current.asked;
    setStatusError("");
    setAhead((current) => ({
      chatId: chat.id,
      held: current.chatId === chat.id ? current.held : null,
      messages: [...(current.chatId === chat.id ? current.messages : []), { id: key, prompt, mode, image_ids: imageIds, file_ids: files.map((file) => file.id), sending: true }],
    }));
    const show = (list) => {
      if (streamChatIdRef.current === chat.id) showAhead(chat.id, list, asked);
      return list;
    };
    try {
      // Behind the ones before it, also when those are still on their way to Neo.
      const added = aheadLineRef.current.then(() => startingRef.current)
        .then(() => withFolderChoice((folderChoice) => api.addWaiting(
          chat.id, prompt, selectedLlmId || null, key,
          { ...sendContext(chat, mode, imageIds, files), chatCopy, folderChoice },
        ), chat));
      aheadLineRef.current = added.catch(() => {});
      const list = show(await added);
      if (now && list.messages.some((message) => message.id === key)) await changeAhead((id) => api.waitingNow(id, key));
    } catch (error) {
      setAhead((current) => ({ ...current, messages: current.messages.filter((message) => message.id !== key) }));
      onUnsent(chat.id, `${errorMessage(error).replace(/[.\s]*$/, ".")} Your message was not sent, but it was kept.`);
    }
  }

  /** Change the list of the chat on screen, and show what the server made of it. */
  async function changeAhead(change) {
    const chatId = activeChat?.id;
    if (!chatId) return;
    const asked = ++aheadSeqRef.current.asked;
    try {
      const list = await change(chatId);
      if (streamChatIdRef.current === chatId) showAhead(chatId, list, asked);
    } catch (error) {
      setStatusError(errorMessage(error));
      api.waitingMessages(chatId).then((list) => {
        if (streamChatIdRef.current === chatId) showAhead(chatId, list);
      }).catch(() => {});
    }
  }

  async function changeAheadWords(id, prompt) {
    await changeAhead(async (chatId) => {
      try {
        return await api.changeWaiting(chatId, id, prompt);
      } catch (error) {
        // It went out while it was being changed: the new words are not thrown away.
        if (error.status === 404 && streamChatIdRef.current === chatId) {
          setComposerValue((current) => [prompt, current].filter(Boolean).join("\n"));
        }
        throw error;
      }
    });
  }

  const preparingRef = useRef(false);
  const takenRef = useRef(null); // the attachments of the last message: every message leaves new ones
  const sendingRef = useRef(false);
  sendingRef.current = sending;
  async function handleSendMessage(event, now = false) {
    event.preventDefault();
    const prompt = composerValue.trim();
    if (!prompt) {
      return;
    }
    // The chat just clicked is still opening, and what is on screen is the one before it.
    // The words stay in the box and go once the right chat is there.
    if (pendingChatId != null) {
      sendWhenOpen.current = { chatId: pendingChatId, now };
      return;
    }
    // The same for a new chat that is only being made. The one on screen may be empty and still
    // be another one, of another project.
    if (chatViewRef.current.target === NEW_CHAT_TARGET) {
      sendWhenOpen.current = { chatId: NEW_CHAT_TARGET, now };
      return;
    }
    if (sending && !activeChat?.id) {
      return;
    }
    // The one before is still getting its selected text ready. This one stays in the box.
    if (preparingRef.current) return;
    // A second click of the same moment: this very message is on its way.
    if (takenRef.current === chatAttachments) return;
    takenRef.current = chatAttachments;
    const imageIds = chatImages.map((item) => item.id);
    const attachmentsBeforeSend = chatAttachments;
    const imagesBeforeSend = chatImages;
    setComposerValue("");
    setChatAttachments([]);
    setChatImages([]);
    setAttachError("");
    let files = attachmentsBeforeSend;
    let from = activeChat?.id ?? null;
    const back = (chatId = from, why = "") =>
      putBack({ prompt, files: attachmentsBeforeSend, images: imagesBeforeSend }, chatId, why);
    const prepared = files.some((file) => file.selected);
    if (prepared) {
      preparingRef.current = true;
      try {
        // Neo may still be opening its first chat.
        from ??= (await createActiveChat(selectedProjectId, { resetMessages: false })).id;
        files = await Promise.all(files.map(async (file) =>
          (file.selected ? (await api.uploadFile(selectionFile(file.selected))).file : file)));
      } catch (error) {
        back(from, errorMessage(error));
        return;
      } finally {
        preparingRef.current = false;
      }
      if (streamChatIdRef.current !== from) {
        back(from, "You left this chat before your message went out, so it was kept.");
        return;
      }
    }
    // Something is running here: this one waits for it, or steers it.
    if (sendingRef.current) await writeAhead(prompt, imageIds, now, back, files);
    else if (await sendPrompt(prompt, chatMode === "agent" ? "agent" : "chat", imageIds, back, files) === false) back();
  }

  useEffect(() => {
    const waiting = sendWhenOpen.current;
    if (!waiting || pendingChatId != null) return;
    sendWhenOpen.current = null;
    // It did not open, or another one did: nothing is sent, and the words are still there.
    if (activeChat?.id === waiting.chatId) handleSendMessage({ preventDefault() {} }, waiting.now);
  }, [pendingChatId, activeChatId, chatsMade]);

  // After that, or what waited to go out would be taken together with it.
  useEffect(() => {
    const here = activeChatId ?? null;
    const kept = pendingChatId == null && unsentRef.current.get(here);
    if (!kept) return;
    unsentRef.current.delete(here);
    openingRef.current = null;
    for (const { message, why } of kept.reverse()) putBack(message, here, why);
  }, [activeChatId, pendingChatId]);

  /** Persist a composer chip onto the chat it belongs to. */
  async function updateChatAgentSettings(changes) {
    setChatAgentMessage("");
    try {
      // With no chat yet there is nothing to paint onto, so it is made first, as
      // before. From then on the chip shows the choice on the click and the
      // chat's writer saves it (see `writerFor`).
      const chat = pendingChatId != null
        ? (await api.getChat(pendingChatId)).chat
        : activeChat ?? (await createActiveChat(selectedProjectId, { resetMessages: false }));
      writerFor(chat.id).set(changes, chat);
    } catch (error) {
      setChatAgentMessage(`Could not save that: ${errorMessage(error)}`);
    }
  }

  async function handleAgentDecide(run, decision, predicate) {
    if (!run?.pending_approval) return;
    setAgentBusy(true);
    setStatusError("");
    try {
      await api.decideAgentApproval(run.session.id, run.pending_approval.id, decision, predicate);
      await loadChat(activeChat.id, { history: "none", intent: "refresh" });
    } catch (error) {
      setStatusError(errorMessage(error));
    } finally {
      setAgentBusy(false);
    }
  }

  async function handleAgentDeliver(run, deliverMode) {
    if (!run?.session?.id) return;
    if (deliverMode === "patch" && agentPatchSessionId === run.session.id) {
      // The diff for this run is already open -- this click is "Hide diff".
      setAgentPatch("");
      setAgentPatchSessionId(null);
      return;
    }
    setAgentBusy(true);
    try {
      const result = await api.deliverAgentChanges(run.session.id, { mode: deliverMode });
      if (deliverMode === "patch") {
        setAgentPatch(result.patch || "(no changes)");
        setAgentPatchSessionId(run.session.id);
      } else {
        setChatAgentMessage(`Wrote ${result.written?.length ?? 0} file(s) into your repository.`);
      }
    } catch (error) {
      setChatAgentMessage(errorMessage(error));
    } finally {
      setAgentBusy(false);
    }
  }

  async function handleAgentReviewScoped(run) {
    if (!run?.session?.id) return;
    setAgentBusy(true);
    try {
      const { token } = await api.disclosureCsrf();
      const review = await api.previewScopedDelivery(run.session.id, token);
      setScopedReview({ ...review, sessionId: run.session.id });
    } catch (error) {
      setChatAgentMessage(`Could not review changes: ${errorMessage(error)}`);
    } finally {
      setAgentBusy(false);
    }
  }

  async function applyScopedReview() {
    if (!scopedReview) return;
    setAgentBusy(true);
    try {
      const { token } = await api.disclosureCsrf();
      const result = await api.applyScopedDelivery(scopedReview.sessionId, scopedReview.id, token);
      setScopedReview(null);
      if (scopedReview.into_copy) window.dispatchEvent(new Event("neo-copy-changed"));
      const count = result.written?.length || 0;
      const where = scopedReview.into_copy ? "this chat’s copy" : "your folder";
      setChatAgentMessage(`Updated ${count} ${count === 1 ? "file" : "files"} in ${where}.`);
      await loadChat(activeChat.id, { history: "none", intent: "refresh" });
    } catch (error) {
      setChatAgentMessage(`Could not apply reviewed changes: ${errorMessage(error)}`);
    } finally {
      setAgentBusy(false);
    }
  }

  async function handleAgentUndo(run) {
    if (!run?.session?.id) return;
    if (!window.confirm("Undo every change this run made to your folder?")) return;
    setAgentBusy(true);
    try {
      const result = await api.undoAgentRun(run.session.id);
      const reversed = (result.restored?.length ?? 0) + (result.removed?.length ?? 0);
      const skipped = result.skipped || [];
      setAgentPatch("");
      setAgentPatchSessionId(null);
      setChatAgentMessage(
        skipped.length
          ? `Undid ${reversed} file(s). Left alone: ${skipped
            .map((item) => item.path)
            .join(", ")}, changed after the run finished.`
          : `Undid ${reversed} file(s).`,
      );
      await loadChat(activeChat.id, { history: "none", intent: "refresh" });
    } catch (error) {
      setChatAgentMessage(errorMessage(error));
    } finally {
      setAgentBusy(false);
    }
  }

  async function handleAgentFork(message) {
    if (!message?.id || !activeChat?.id) return;
    setAgentBusy(true);
    try {
      const forked = await api.forkChat(activeChat.id, message.id);
      await refreshSidebar();
      await loadChat(forked.id);
    } catch (error) {
      setChatAgentMessage(errorMessage(error));
    } finally {
      setAgentBusy(false);
    }
  }

  /**
   * Open the run a task links to, by opening the conversation it happened in.
   *
   * A run has no view of its own any more, so "open this run" means "go to that
   * turn of that chat" -- which is also why it is now a normal permalink.
   */
  async function handleOpenAgentSession(sessionId) {
    setStatusError("");
    try {
      const detail = await api.agentSession(sessionId);
      const chatId = detail.session?.chat_id;
      if (!chatId) {
        setStatusError("That run is not part of a conversation, so there is nothing to open.");
        return;
      }
      setShowTasks(false);
      await handleOpenChat(chatId);
    } catch (error) {
      setStatusError(`Could not open that run: ${errorMessage(error)}`);
    }
  }

  function handleOpenFolder() {
    setChatAgentMessage("");
    setShowOpenFolder(true);
  }

  async function handleOpenToolsPanel() {
    try {
      if (!activeChat) await createActiveChat(selectedProjectId, { resetMessages: false });
      setShowChatTools(true);
    } catch (error) {
      setStatusError(`Could not open Tools: ${errorMessage(error)}`);
    }
  }

  async function handleCompactConversation() {
    if (!activeChat?.id || compacting) return;
    setStatusError("");
    setCompacting(true);
    try {
      const result = await api.compactChat(activeChat.id);
      await loadChat(activeChat.id, { history: "none", intent: "refresh" });
      if (result.compacted_message_count === 0) {
        setChatAgentMessage("Nothing to compact yet.");
        window.setTimeout(() => setChatAgentMessage(""), 3000);
      }
    } catch (error) {
      setStatusError(`Could not compact this conversation: ${errorMessage(error)}`);
    } finally {
      setCompacting(false);
    }
  }

  // The repo chip shows what was opened, so the attach says nothing further;
  // the composer's message line is left for failures. The folder is saved onto
  // the chat, so every agent turn in this conversation works on it.
  async function handleFolderAttached(repo) {
    await loadAgentContext();
    if (repo?.id) await updateChatAgentSettings({ repo_id: repo.id });
  }

  function openWorkspaceFile(fileId) {
    setInitialFileId(fileId);
    setShowResearch(false); setShowNotes(false); setShowProjects(false); setShowTasks(false); setShowRepos(false); setShowFiles(true);
  }

  // The newest choice wins: an older one that ends late never closes a newer question.
  const endSwitch = (id) => setSwitching((current) => (current?.id === id ? null : current));
  function handleLlmSwitched(id, config, text) {
    endSwitch(id);
    handleLlmConfigChanged(config);
    setSwitchNote(text);
    window.clearTimeout(switchNoteTimer.current);
    switchNoteTimer.current = window.setTimeout(() => setSwitchNote(""), 8000);
  }

  const toggleSidebar = useCallback(() => {
    setSidebarCollapsed((current) => {
      const next = !current;
      try {
        window.localStorage.setItem("neo-sidebar-collapsed", next ? "1" : "0");
      } catch {
        /* storage is unavailable in private mode; the choice just does not persist */
      }
      return next;
    });
  }, []);

  const begun = messages.length > 0;
  const showEmptyState = !begun && !sending && !(opensBegun && activeChatId == null);
  useEffect(() => {
    if (activeChatId == null) return;
    setOpensBegun(false);
    if (begun) window.localStorage.setItem(BEGUN_KEY, String(activeChatId));
    else window.localStorage.removeItem(BEGUN_KEY);
  }, [activeChatId, begun]);

  // The small window was called for, with what is selected in the app behind it.
  const [askNote, setAskNote] = useState("");
  useSmallWindow({
    on: SMALL,
    tall: !showEmptyState || activeView !== "chat",
    brings: Boolean(askNote || chatAttachments.length),
    onAsked: async (call) => {
      // Before the new chat is waited for: what is selected now may be here sooner.
      setAskNote(call.why || "");
      setChatAttachments((current) => chipsAfterCall(current, { ...call, words: composerValue }));
      if (call.stale && !sending && messages.length) await handleNewChat();
      composerRef.current?.focus();
    },
  });
  useEffect(() => {
    if (!SMALL) api.deskHere().catch(() => { /* Neo without its icon */ });
  }, [profile?.id]);

  // The run each agent turn is, keyed by the row that holds its place, with
  // whatever is currently streaming laid over the top: the thread payload is a
  // snapshot from when the chat was loaded, and a run moves on from there.
  const agentLive = live.kind === "agent" ? live : IDLE;
  const agentRuns = useMemo(() => {
    const byMessage = {};
    for (const message of messages) {
      if (!message.agent) continue;
      byMessage[message.id] = mergeLiveRun(message.agent, agentLive, message.id);
    }
    return byMessage;
  }, [messages, agentLive]);
  // What "send now" does to what is running: only Neo's own agent can take words in between.
  const canAside = Boolean(activeChat?.id) && messages.length > 0 && !SMALL;
  function openAside(first) {
    setAside({ chatId: activeChat.id, first });
  }
  useEffect(() => { setAside(null); stopReading(); }, [activeChatId]);
  // What it may have to wait for: the AI on this computer, busy with this chat's own answer.
  const asideMayWait = sending && Boolean(activeTurn)
    && llms.find((llm) => llm.id === selectedLlmId)?.on_this_computer !== false
    && (activeTurn.kind !== "agent" || (activeChat?.executor || "neo") === "neo");
  const nowMeans = activeTurn?.kind !== "agent"
    ? "Stops this answer, keeps what is written, and sends this right away"
    : (live.executor || chatExecutor) === "neo"
      ? "Neo reads this at its next step"
      : `Stops ${senderName(live.executor || chatExecutor)}, which then goes on with this`;
  // Only a plain reply gets the pending bubble; an agent turn has a row of its
  // own to draw into, so a second placeholder would be the same turn twice.
  // One object per change of what it shows, and the text split once rather
  // than twice, so the memoized pending bubble re-renders only for new text.
  const streamingAssistant = useMemo(() => {
    if (live.kind !== "chat") return null;
    const split = splitGeneratedText(live.text);
    return {
      rawContent: live.text,
      ...split,
      thinking: live.thinking || split.thinking,
      statusDetail: live.statusText,
    };
  }, [live.kind, live.text, live.thinking, live.statusText]);
  /* The keyboard. Registered here, at the bottom of the component, because the
     map is evaluated during render and every handler in it has to already exist. */
  /* The transcript's scroll container, and the composer's own small API. Both
     are things the keyboard reaches for and nothing else does -- before this
     there was no ref on the transcript at all, and the composer's textarea was
     private to the component. */
  const transcriptRef = useRef(null);
  const followRef = useRef(null);
  const composerRef = useRef(null);
  const [showCommandPalette, setShowCommandPalette] = useState(false);
  /* The profile's own bindings, which arrive after the first paint. Until they
     do -- and if the request fails outright -- the engine runs on the shipped
     defaults, which is a working keyboard rather than a dead one. The keymap is
     rebuilt when they land; the listener is not reattached, because reattaching
     mid-keystroke is how you lose one. */
  const [keyboardConfig, setKeyboardConfig] = useState(null);
  useEffect(() => {
    let cancelled = false;
    api.keyboardConfig()
      .then((data) => { if (!cancelled) setKeyboardConfig(data); })
      .catch(() => { /* defaults are already live; nothing to fall back to */ });
    return () => { cancelled = true; };
  }, []);
  const keyboardKeymap = useMemo(
    () => buildKeymap(COMMANDS, keyboardConfig?.overrides ?? [], { platform: detectPlatform() }),
    [keyboardConfig],
  );
  /* Held in a ref rather than passed as a prop so the composer registers once,
     on mount, instead of on every render of a component this size. */
  const handleComposerReady = useCallback((composer) => {
    composerRef.current = composer;
  }, []);

  /* Whether speech recognition can run, fetched once. A failure leaves the status
     null, which renders the microphone disabled rather than absent -- the same
     conservative default the keyboard config takes. */
  useEffect(() => {
    let cancelled = false;
    api.voiceStatus()
      .then((data) => { if (!cancelled) setVoiceStatus(data); })
      .catch(() => { /* the microphone stays disabled; nothing else is affected */ });
    return () => { cancelled = true; };
  }, []);

  /* Dictation puts words where the caret is and stops there. It never submits:
     the whole point is that speech becomes text the user reads before sending. */
  const dictation = useDictation({
    onText: (text) => {
      const composer = composerRef.current;
      if (!composer) { // somewhere else by now, and it waits in the box
        setComposerValue((current) => [current, text].filter(Boolean).join(" "));
        return;
      }
      composer.insert(text);
      composer.focus("end");
    },
  });
  const reading = useReading() !== null;
  const waitsForYes = agentLive.approval ?? null;
  const talk = useTalk({
    dictation,
    working: sending,
    asking: Boolean(waitsForYes),
    onStop: handleStopGeneration,
    onYes: () => readLines(BETWEEN, ["Thank you. For your safety I only take a yes from the button."]),
    onSay: (text) => {
      // Not lost when it cannot go: it stands in the box, before what may be there already.
      const back = (chatId = activeChat?.id ?? null, why = "") => putBack({ prompt: text }, chatId, why);
      stopReading(); // whatever it was saying, this is about something else now
      if (sending) writeAhead(text, [], true, back);
      else {
        sendPrompt(text, chatMode === "agent" ? "agent" : "chat", [], back)
          .then((taken) => { if (taken === false) back(); });
      }
    },
  });

  // Somebody who talks wants to hear the answer. It may arrive a moment after the work is over.
  // One that was stopped is not wanted, half of it least of all.
  // It is read along while it is written: waiting for the end of a long one is no conversation.
  const answerKey = live.generationId || live.sessionId || null;
  useEffect(() => { if (answerKey) expectAnswer(answerKey); }, [answerKey]);
  const written = talk.on && live.kind === "chat" && canReadAloud() ? streamingAssistant?.content ?? "" : "";
  const readAt = useRef(0);
  useEffect(() => {
    // Putting a long answer into words again for every new word would be work for nothing.
    if (!written.trim() || stoppedByHand.current) return undefined;
    const wait = setTimeout(() => {
      readAt.current = Date.now();
      readAlong(renderMessageHtml(written));
    }, Math.max(0, readAt.current + 250 - Date.now()));
    return () => clearTimeout(wait);
  }, [written]);
  useEffect(() => {
    if (!talk.on || !waitsForYes?.id || !canReadAloud()) return;
    readLines(BETWEEN, tidy(`I need your yes. ${waitsForYes.summary || ""}`));
  }, [talk.on, waitsForYes?.id]);

  const answerDue = useRef(false);
  if (sending) answerDue.current = true;
  const lastMessage = messages.at(-1);
  useEffect(() => {
    if (sending || !answerDue.current || lastMessage?.role !== "assistant" || !lastMessage.content?.trim()) return;
    answerDue.current = false;
    const stopped = stoppedByHand.current;
    stoppedByHand.current = false;
    if (talk.on && !stopped && canReadAloud()) readAlong(renderMessageHtml(lastMessage.content), lastMessage.id);
  }, [sending, lastMessage, talk.on]);

  // Opened from the small window to talk. The address alone is not enough, see `wants_to_talk`.
  // It is for one chat, so it waits until that one is open, and no other gets it.
  const talkTicket = useRef(SMALL ? null : new URLSearchParams(window.location.search).get("talk"));
  const talkChat = useRef(Number(/^\/chats\/(\d+)/.exec(window.location.pathname)?.[1]));
  // A page a task made covers the chat where there is no room beside it.
  const beside = usePageBeside();
  const covered = Boolean(showingPage) && !beside;
  const inSight = useRef(null);
  inSight.current = activeView === "chat" && !covered ? activeChatId : null;
  useEffect(() => {
    const ticket = talkTicket.current;
    if (!ticket || !activeChatId || !voiceStatus) return;
    talkTicket.current = null;
    if (talkChat.current && activeChatId !== talkChat.current) return;
    api.deskMayTalk(ticket).then(({ may }) => {
      if (may && voiceStatus.available && inSight.current === activeChatId) talk.begin();
    }).catch(() => {});
  }, [activeChatId, voiceStatus, talk.begin]);

  // What is said belongs to the chat on screen when the talk began.
  const talkedIn = useRef(null);
  useEffect(() => {
    const before = talkedIn.current;
    talkedIn.current = activeChatId;
    if (before == null || before === activeChatId) return;
    talk.end();
    // What was dictated so far goes into the box, to be read, and not into a talk in this chat.
    dictation.leave();
  }, [activeChatId, talk.end, dictation.leave]);
  // Nobody sees what goes out or comes back once the chat is off the screen.
  useEffect(() => {
    if (activeView === "chat" && !covered) return;
    talk.end();
    dictation.leave();
    stopReading();
    if (activeView !== "chat") setAside(null);
  }, [activeView, covered, talk.end, dictation.leave]);

  /* Scrolling declines when there is nothing to scroll, which leaves the
     browser's own behaviour in place rather than replacing it with a worse one. */
  const scrollTranscript = useCallback((amount) => {
    const node = transcriptRef.current;
    if (!node) return false;
    node.scrollBy({ top: amount, behavior: "auto" });
    return true;
  }, []);
  const scrollTranscriptTo = useCallback((top) => {
    const node = transcriptRef.current;
    if (!node) return false;
    node.scrollTo({ top, behavior: "auto" });
    return true;
  }, []);
  const focusComposer = useCallback(
    (where) => composerRef.current?.focus(where) ?? false,
    [],
  );
  //: One notch of j or k. A line-and-a-bit, so a held key reads as scrolling
  //: rather than as jumping.
  const SCROLL_STEP = 60;

  /* Next and previous walk the sidebar in the order it is drawn -- loose chats
     then each project's -- so the keyboard moves through the list the user can
     see rather than through some other ordering of the same rows. Stops at the
     ends rather than wrapping: wrapping from the oldest chat to the newest is
     disorienting when you cannot see the whole list. */
  const stepThroughChats = useCallback((delta) => {
    const everyChat = [...sidebar.chats, ...sidebar.projects.flatMap((project) => project.chats)];
    if (everyChat.length === 0) return false;
    // From the marked row, so holding the key keeps moving while threads load.
    const current = pendingChatId ?? activeChat?.id;
    const at = everyChat.findIndex((chat) => chat.id === current);
    const next = everyChat[at < 0 ? 0 : at + delta];
    if (!next || next.id === current) return false;
    handleOpenChat(next.id);
    return true;
  }, [sidebar, activeChat?.id, pendingChatId]);

  const keyboardScopes = useScopes(activeView, activeChat?.id ? ["hasChat"] : []);
  useKeyboardEngine(keyboardKeymap, keyboardScopes);
  useCommandHandlers({
    "palette.open": () => setShowCommandPalette(true),
    "app.showKeyboardHelp": () => openSettings("keyboard"),
    "app.toggleSidebar": toggleSidebar,
    "app.openSettings": () => openSettings(),
    "app.openAppearance": () => openSettings("appearance"),
    "app.oldChats": () => openSettings("general"),
    "app.running": () => setShowRunning(true),
    "chat.prompts": () => setShowPrompts(""),
    "chat.aside": () => {
      if (!canAside) return false;
      openAside("");
      return true;
    },
    "chat.new": () => handleNewChat(),
    // Declines rather than swallowing the key when there is nothing to stop.
    "chat.stop": () => {
      if (!activeTurn || !activeChat?.id || stopping) return false;
      handleStopGeneration();
      return true;
    },
    "nav.chat": openChatHome,
    "nav.notes": openNotes,
    "nav.tasks": openTasks,
    "nav.projects": openProjects,
    "nav.research": openResearch,
    "nav.gallery": openGallery,
    "nav.files": openFiles,
    "nav.calendar": openCalendar,
    "nav.workflows": openWorkflows,
    "nav.memory": openMemory,
    "nav.repos": openRepos,
    "nav.localModels": openLocalModels,
    "nav.compareModels": openCompareModels,

    // Declines when there is no composer on screen, so the key falls through to
    // the browser instead of vanishing.
    "chat.focusComposer": () => focusComposer("caret"),

    // Declines rather than swallowing the key when speech recognition cannot run,
    // so the shortcut is inert on a machine without it instead of silently doing
    // nothing and looking broken.
    "chat.dictate": () => {
      if (!voiceStatus?.available && !dictation.recording) return false;
      if (talk.on) talk.end(); // one microphone at a time
      else dictation.toggle();
      return true;
    },

    "chat.talk": () => {
      if (activeView !== "chat") return false;
      if (talk.on) talk.end();
      else if (voiceStatus?.available) talk.begin();
      else openSettings("voice");
      return true;
    },

    "chat.scrollDown": ({ count = 1 }) => scrollTranscript(SCROLL_STEP * count),
    "chat.scrollUp": ({ count = 1 }) => scrollTranscript(-SCROLL_STEP * count),
    "chat.pageDown": ({ count = 1 }) =>
      scrollTranscript((transcriptRef.current?.clientHeight ?? 0) * 0.9 * count),
    "chat.pageUp": ({ count = 1 }) =>
      scrollTranscript(-(transcriptRef.current?.clientHeight ?? 0) * 0.9 * count),
    "chat.scrollTop": () => scrollTranscriptTo(0),
    "chat.scrollBottom": () => scrollTranscriptTo(transcriptRef.current?.scrollHeight ?? 0),

    // The rest of the chat surface. Every one of these declines rather than
    // acting on nothing -- there is no last reply to copy in an empty thread,
    // and no next chat when this is the only one.
    "chat.nextChat": () => stepThroughChats(1),
    "chat.prevChat": () => stepThroughChats(-1),
    "chat.copyLast": () => {
      const reply = [...messages].reverse().find((message) => message.role === "assistant");
      if (!reply?.content) return false;
      copyText(reply.content);
      return true;
    },
    "chat.editLast": () => {
      const mine = [...messages].reverse().find((message) => message.role === "user");
      if (!mine) return false;
      handleEditMessage(mine);
      return true;
    },
    "chat.regenerate": () => {
      const mine = [...messages].reverse().find((message) => message.role === "user");
      if (!mine?.content || sending) return false;
      if (mine.unanswered) answerAgain(mine);
      else sendPrompt(mine.content);
      return true;
    },
    "chat.compact": () => {
      if (!activeChat?.id || compacting) return false;
      handleCompactConversation();
      return true;
    },
    "chat.attach": () => composerRef.current?.openAttach() ?? false,
    "chat.toggleAgentMode": () => {
      setChatMode((mode) => (mode === "agent" ? "chatbot" : "agent"));
    },
    "chat.deleteCurrent": () => {
      if (!activeChat) return false;
      handleDeleteChat(activeChat);
      return true;
    },
    "chat.openFolder": () => { handleOpenFolder(); },
  });

  // Saved messages do not change as the composer or pending answer updates.
  // Stable event wrappers keep the memo boundary effective without stale actions.
  // Panel code fetched ahead of the open: on intent, and in idle time for the
  // destinations this profile's sidebar shows (see panelPreload.js).
  usePanelPreloading(PANEL_PRELOADS, [...visibleSystemNav(hiddenSystemItems).map((item) => item.id), "settings"]);

  // The composer's handlers, the same arrangement as the sidebar's below.
  const composerActions = useStableActions({
    onSubmitNow: (event) => handleSendMessage(event, true),
    onAheadChange: changeAheadWords,
    onAheadRemove: (id) => changeAhead((chatId) => api.removeWaiting(chatId, id)),
    onAheadNow: (id) => changeAhead((chatId) => api.waitingNow(chatId, id)),
    onAheadFirst: (id) => changeAhead((chatId) => api.orderWaiting(chatId, [id])),
    onAheadGo: () => changeAhead((chatId) => api.waitingGo(chatId)),
    onCarryOn: (now) => changeAhead((chatId) => withFolderChoice((choice) => api.carryOn(chatId, now, choice, chatCopy), activeChat)),
    onCombined: (chatId) => {
      if (streamChatIdRef.current === chatId) {
        loadChat(chatId, { history: "none", intent: "refresh" }).catch((error) => setStatusError(errorMessage(error)));
      }
    },
    onDictate: () => { stopReading(); if (talk.on) talk.end(); else dictation.toggle(); },
    onOpenVoiceSettings: () => openSettings("voice"),
    onStop: handleStopGeneration,
    onAttachFiles: handleAttachFiles,
    onRemoveAttachment: handleRemoveAttachment,
    onSubmit: handleSendMessage,
    onLlmChange: (id) => setSwitching(llms.find((llm) => llm.id === id)),
    onRepoChange: (repoId) => updateChatAgentSettings({ repo_id: repoId }),
    onAgentDefinitionChange: (id) => updateChatAgentSettings({ agent_definition_id: id }),
    onAgentModeChange: (nextMode) => updateChatAgentSettings({ agent_mode: nextMode }),
    onExecutorChange: handleEngineSelected,
    onOpenEngineSettings: () => openSettings("engines"),
    // The whole map is sent, with this engine's entry set or removed -- an
    // empty choice is spelled by *absence*, so "use whatever the CLI is already
    // set to" has one representation rather than two.
    onExternalModelChange: (model) => updateChatAgentSettings({
      external_models: withEngineSetting(activeChat?.external_models, chatExecutor, model),
    }),
    onExternalEffortChange: (level) => updateChatAgentSettings({
      external_efforts: withEngineSetting(activeChat?.external_efforts, chatExecutor, level),
    }),
    onEffortChange: (next) => updateChatAgentSettings({ effort: next }),
    onOpenFolder: handleOpenFolder,
    onOpenToolsPanel: handleOpenToolsPanel,
    onOpenSkillsPanel: () => setShowSkills(true),
    onOpenPrompts: () => setShowPrompts(""),
    onAside: openAside,
    onPromptUsed: (prompt) => api.promptUsed(prompt.id).then(loadPrompts).catch(() => { /* only the order */ }),
    onOpenUsagePanel: () => setShowUsage(true),
    onOpenLocalSetup: openLocalSetup,
    onOpenAiSettings: () => openSettings("ai"),
    onOpenDisclosurePicker: openDisclosurePicker,
    onOpenDisclosureGrants: openDisclosureGrants,
    onClearDisclosure: () => setSharedChatMessage(null),
    onCompactConversation: handleCompactConversation,
  });
  const selectedModel = llms.find((llm) => llm.id === selectedLlmId)?.model || "";
  const effortAlwaysReasons = useMemo(
    () => modelAlwaysReasons(messages, selectedModel),
    [messages, selectedModel],
  );
  const usageWarnings = useMemo(
    () => (externalUsage[chatExecutor]?.windows || []).filter((limit) => limit.severity !== "normal"),
    [externalUsage, chatExecutor],
  );

  // The sidebar's handlers as stable wrappers, the same arrangement as the
  // transcript's below: each always calls the latest committed handler, and
  // none changes identity, so the memoized sidebar skips unrelated renders.
  const narrowShell = useNarrowShell();
  const openPalette = useCallback(() => setShowCommandPalette(true), []);
  // Where you are, in the tab and for screen readers, in every layout.
  const screenTitle = shellTitle(activeView, activeChat?.title);
  useEffect(() => {
    // By its name the program with the icon finds the small window (app/desk/windows.py).
    if (SMALL) document.title = "Ask Neo";
    else document.title = screenTitle === "Neo" ? "Neo" : `${screenTitle} \u00b7 Neo`;
  }, [screenTitle]);
  const navDrawer = useNavDrawer(narrowShell);
  const sidebarActions = useStableActions({
    onToggleProjectForm: () => setShowNewProjectForm((visible) => !visible),
    onCreateProject: handleCreateProject,
    onNewChat: handleNewChat,
    onOpenChat: handleOpenChat,
    onDeleteChat: handleDeleteChat,
    onRenameChat: handleRenameChat,
    onPinChat: handlePinChat,
    onArchiveChat: handleArchiveChat,
    onDeleteProject: handleDeleteProject,
    onOpenSettings: openSettings,
    onOpenChatHome: openChatHome,
    onOpenMemory: openMemory,
    onOpenResearch: openResearch,
    onOpenNotes: openNotes,
    onOpenTasks: openTasks,
    onOpenCalendar: openCalendar,
    onOpenWorkflows: openWorkflows,
    onOpenRunning: () => setShowRunning(true),
    onOpenGallery: openGallery,
    onOpenLocalModels: openLocalModels,
    onOpenLocalSetup: openLocalSetup,
    onOpenCompareModels: openCompareModels,
    onSwitchProfile: () => setConfirmingSignOut(true),
    onToggleCollapsed: toggleSidebar,
  });
  // In the phone drawer, going anywhere closes it first. Actions that act in
  // place (renaming, pinning, the project form) leave it open.
  const closeDrawer = navDrawer.close;
  const drawerActions = useMemo(() => {
    if (!narrowShell) return sidebarActions;
    return Object.fromEntries(Object.entries(sidebarActions).map(([name, action]) => [
      name,
      /^onOpen|^onNewChat$|^onSwitchProfile$/.test(name) && typeof action === "function"
        ? (...args) => {
            closeDrawer();
            return action(...args);
          }
        : action,
    ]));
  }, [narrowShell, sidebarActions, closeDrawer]);

  const transcriptActions = useStableActions({
    onCancelEdit: () => { setEditingMessageId(null); setEditingValue(""); },
    onCopy: copyText,
    onEdit: handleEditMessage,
    onOpenGalleryItem: (itemId) => { setInitialGalleryItemId(itemId); setShowGallery(true); },
    onOpenSettings: openSettings,
    onRerun: (prompt) => sendPrompt(prompt),
    onAnswer: answerAgain,
    onSaveEdit: (message) => handleSaveEditedMessage(message),
    onSetEditingValue: setEditingValue,
    onToggleThinking: (messageId) => setOpenThinkingMessageId((current) => current === messageId ? null : messageId),
    onOpenCalendar: () => {
      setInitialCalendarEventId(null);
      setShowResearch(false); setShowNotes(false); setShowProjects(false); setShowTasks(false); setShowFiles(false); setShowRepos(false);
      setShowCalendar(true);
    },
    onOpenOwn: (what, id) => {
      if (what === "note") { openNotes(); setInitialNoteId(id); }
      else if (what === "project") { openProjects(); setInitialProjectId(id); updatePermalink(projectPermalink(id)); }
      else { openTasks(); setInitialTaskId(id); }
    },
    onProposalResolved: handleProposalResolved,
    onAgentDecide: handleAgentDecide,
    onAgentDeliver: handleAgentDeliver,
    onSeePage: (run) => setPage({ chatId: activeChatId, sessionId: run.session.id, files: run.delivery.pages }),
    onAgentReviewScoped: handleAgentReviewScoped,
    onAgentUndo: handleAgentUndo,
    onAgentFork: handleAgentFork,
    onSavePrompt: (text) => setShowPrompts(text),
    onUseComments: (text) => composerRef.current?.append(text) ?? false,
    onCloseAgentPatch: () => { setAgentPatch(""); setAgentPatchSessionId(null); },
  });

  return (
    <div className={`neo-app${sidebarCollapsed && !narrowShell ? " sidebar-collapsed" : ""}${navDrawer.open ? " nav-open" : ""}${SMALL ? " is-small" : ""}`}>
      {SMALL ? (
        <SmallWindowBar title={activeChat?.title && !showEmptyState ? activeChat.title : ""}
          inChat={activeView === "chat"} chatId={showEmptyState ? null : activeChat?.id}
          onBack={closeWorkspaces} onNewChat={() => handleNewChat()} />
      ) : narrowShell && (
        <MobileNavBar
          title={screenTitle}
          open={navDrawer.open}
          onToggle={navDrawer.toggle}
          buttonRef={navDrawer.button}
          onOpenPalette={openPalette}
        />
      )}
      {SMALL ? null : <Sidebar
        sidebar={sidebar}
        activeChatId={pendingChatId ?? activeChat?.id ?? null}
        statusFor={statusFor}
        selectedProjectId={selectedProjectId}
        showNewProjectForm={showNewProjectForm}
        hiddenSystemItems={hiddenSystemItems}
        runningAsks={runningWords.asks}
        runningWorks={runningWords.works}
        localSetupCard={Boolean(localAi?.card) && localCardLoaded && showLocalModels !== "setup"}
        activeView={activeView}
        profile={profile}
        collapsed={sidebarCollapsed}
        drawer={navDrawer.drawer}
        onOpenPalette={openPalette}
        {...drawerActions}
      />}
      {narrowShell && navDrawer.open && (
        <button type="button" className="neo-nav-scrim" aria-label="Close navigation" tabIndex={-1} onClick={navDrawer.close} />
      )}

      {showProjects ? (
        <Projects
          initialProjectId={initialProjectId}
          onProjectChange={(projectId, options = {}) => {
            setInitialProjectId(projectId);
            updatePermalink(projectPermalink(projectId), options);
          }}
          onOpenNote={(noteId) => {
            setInitialNoteId(noteId);
            setShowProjects(false);
            setShowResearch(false);
            setShowNotes(true);
          }}
          onOpenTask={(taskId) => {
            setInitialTaskId(taskId);
            setInitialTaskProjectId(null);
            setShowProjects(false);
            setShowResearch(false);
            setShowNotes(false);
            setShowTasks(true);
          }}
          onOpenFile={openWorkspaceFile}
        />
      ) : showTasks ? (
        <Tasks
          initialTaskId={initialTaskId}
          initialProjectId={initialTaskProjectId}
          onTaskChange={setInitialTaskId}
          onOpenAgentSession={handleOpenAgentSession}
          onOpenNote={(noteId) => {
            setInitialNoteId(noteId); setShowTasks(false); setShowProjects(false); setShowResearch(false); setShowNotes(true);
          }}
          onOpenFile={openWorkspaceFile}
        />
      ) : showLocalModels ? (
        !localAi ? <main className="ws-panel"><p className="view-loading" role="status">Loading…</p></main>
          : !localAi.enabled ? <LocalModels onChat={openChatHome} />
            : showLocalModels === "setup" ? (
              <LocalSetup onLibrary={openLocalModels} onProviders={() => setShowLlmSettings(true)} onClose={openChatHome} />
            ) : (
              <LocalLibrary llms={llms} activeLlmId={selectedLlmId} onSetup={openLocalSetup} onModelChanged={handleLlmConfigChanged} />
            )
      ) : showCompareModels ? (
        <CompareModels />
      ) : showCalendar ? (
        <Calendar initialEventId={initialCalendarEventId} />
      ) : showWorkflows ? (
        <Workflows
          onOpenChat={(chatId) => {
            setShowWorkflows(false);
            loadChat(chatId).catch(() => {});
          }}
        />
      ) : showGallery ? (
        <Gallery
          initialItemId={initialGalleryItemId}
          onOpenAiSettings={() => openSettings("ai")}
          onOpenChat={(chatId) => {
            setShowGallery(false);
            setInitialGalleryItemId(null);
            loadChat(chatId).catch(() => {});
          }}
        />
      ) : showNotes ? (
        <Notes
          profile={profile}
          initialNoteId={initialNoteId}
          onOpenTask={(taskId) => {
            closeWorkspaces(); setInitialTaskId(taskId); setInitialTaskProjectId(null); setShowTasks(true);
          }}
          onOpenFile={openWorkspaceFile}
        />
      ) : showFiles ? (
        <Files initialFileId={initialFileId} />
      ) : showRepos ? (
        <Repos onOpenFile={(fileId) => { setInitialFileId(fileId); setShowRepos(false); setShowFiles(true); }} />
      ) : showResearch ? (
        <Research
          opens={researchToOpen}
          onOpenAiSettings={() => openSettings("ai")}
          memoryEnabled={memoryEnabled}
          memoryIncognito={memoryIncognito}
          onOpenNote={(noteId) => {
            closeWorkspaces(); setInitialNoteId(noteId); setShowNotes(true);
          }}
        />
      ) : (
      <main className={`neo-main ${chatMode === "agent" ? "agent-chat-mode" : ""}${showingPage ? " with-page" : ""}`}>
        {/* First child, so it paints under the transcript. It is fixed to the
            viewport and takes no pointer events, so it is out of the flex flow
            and out of the way of every control above it.

            No view header above it: the chat is the one view with nothing to put
            there that is not already on screen -- the sidebar marks the active
            chat by name, and the mode is a live control in the composer -- so
            the bar was a rule drawn across the field for two labels. The other
            six views keep theirs. */}
        <ChatBackground background={background} intensity={intensity} calm={!showEmptyState} />
        {showingPage && (
          <PagePreview key={page.sessionId} {...page} onClose={closePage}
            latestRun={messages.findLast((m) => TERMINAL.has(m.agent?.session?.status))?.agent.session.id} />
        )}
        {showEmptyState && !SMALL && <SceneSwitch background={background} onChange={onBackgroundChange} />}
        <section className="neo-shell" ref={transcriptRef}>
          {showEmptyState && <h1 className="sr-only">Neo</h1>}

          <ChatLines chat={activeChatId} control={followRef}>
            <ChatTranscript
              messages={messages}
              contextWindowIndex={contextWindowIndex}
              sessionTokensUsed={sessionTokensUsed}
              editingMessageId={editingMessageId}
              editingValue={editingValue}
              openThinkingMessageId={openThinkingMessageId}
              agentRuns={agentRuns}
              agentBusy={agentBusy}
              agentPatch={agentPatch}
              agentPatchSessionId={agentPatchSessionId}
              actions={transcriptActions}
              arrivals={arrivalsRef.current}
            />

            {streamingAssistant && (
              <PendingAssistantMessage
                generation={streamingAssistant}
                startedAt={generationStartedAt}
                arrivals={arrivalsRef.current}
                arrivalKey={generationStartedAt ? replyArrivalKey(activeChatId, generationStartedAt) : null}
              />
            )}

            {sending && activeTurn && !SMALL ? <TellMeWhenDone key={`${activeChatId}`} since={generationStartedAt} /> : null}
            {sending || SMALL || !messages.length ? null : (
              <FasterOffer messages={messages} llm={llms.find((one) => one.id === selectedLlmId)} llms={llms}
                onUse={composerActions.onLlmChange} onLook={openLocalModels} />
            )}
            {statusError && <div className="neo-error">{statusError}</div>}
          </ChatLines>
        </section>

        <ChatComposer
          home={showEmptyState}
          onComposerReady={handleComposerReady}
          onComposerFocus={handleComposerFocus}
          voice={voiceStatus}
          dictation={dictation}
          talk={talk}
          reading={reading}
          asking={Boolean(waitsForYes)}
          /* Stop is offered whenever something is running, full stop -- a run
             being steered is still a run someone may want to cancel outright. */
          generating={sending && Boolean(activeTurn)}
          stopping={stopping}
          ahead={ahead.chatId !== null && ahead.chatId === activeChatId ? ahead : null}
          nowMeans={nowMeans}
          attachments={chatAttachments}
          images={chatImages}
          attaching={attachingFiles}
          dropping={dropping}
          attachError={attachError}
          askNote={askNote}
          value={composerValue}
          onChange={setComposerValue}
          /* Never disabled by a missing workspace: an agent turn without one
             runs with the folder tools withheld rather than being refused. */
          llms={llms}
          llmId={switching?.id || selectedLlmId}
          mode={chatMode}
          onModeChange={setChatMode}
          repos={agentRepos}
          selectedRepoId={activeChat?.repo_id || ""}
          chatId={activeChatId}
          guest={profile?.is_guest}
          onCopyShown={setCopyShown}
          onUseComments={transcriptActions.onUseComments}
          agentDefinitions={agentDefinitions}
          selectedAgentDefinitionId={activeChat?.agent_definition_id || "general"}
          agentMode={activeChat?.agent_mode || "normal"}
          executor={activeChat?.executor || "neo"}
          externalAgents={externalAgents}
          engineModels={engineModels[chatExecutor] || null}
          externalModel={(activeChat?.external_models || {})[chatExecutor] || ""}
          externalEffort={(activeChat?.external_efforts || {})[chatExecutor] || ""}
          effort={activeChat?.effort || "low"}
          effortAlwaysReasons={effortAlwaysReasons}
          folderAttaching={false}
          usageWarnings={usageWarnings}
          modelNotice={modelNotice}
          agentMessage={chatAgentMessage}
          disclosureSource={sharedChatMessage?.chatId === activeChat?.id ? sharedChatMessage : null}
          compacting={compacting}
          prompts={prompts}
          {...composerActions}
          onAside={canAside ? composerActions.onAside : null}
          aside={aside && aside.chatId === activeChat?.id ? (
            <SideQuestion chatId={aside.chatId} from={aside} mayWait={asideMayWait} onClose={closeAside} />
          ) : null}
        />
        {switching && (
          <ModelSwitch key={switching.id} entry={switching} name={switching.title || switching.model}
            onDone={handleLlmSwitched}
            onClose={(id, problem) => { endSwitch(id); if (problem) setStatusError(problem); }} />
        )}
        {showDisclosurePicker && (
          <Modal title="Add from Neo" onClose={() => setShowDisclosurePicker(false)}>
            <p>Choose one earlier message or note to share with the selected coding engine on the next turn.</p>
            <div className="set-detail-list">
              {messages.filter((message) => Number.isInteger(message.id)
                && ["user", "assistant"].includes(message.role)).map((message) => (
                <button type="button" className="set-row" key={message.id}
                  onClick={() => {
                    setSharedChatMessage({ chatId: activeChat.id, kind: "chat_message", id: message.id });
                    setShowDisclosurePicker(false);
                  }}>
                  <span className="set-row-text">
                    <strong>{message.role === "user" ? "You" : "Neo"}</strong>
                    <small>{message.content?.slice(0, 180) || "Empty message"}</small>
                  </span>
                </button>
              ))}
              {disclosureNotes.map((note) => (
                <button type="button" className="set-row" key={note.id}
                  onClick={() => {
                    setSharedChatMessage({ chatId: activeChat.id, kind: "note", id: note.id,
                      title: note.title });
                    setShowDisclosurePicker(false);
                  }}>
                  <span className="set-row-text"><strong>Note</strong><small>{note.title}</small></span>
                </button>
              ))}
            </div>
          </Modal>
        )}
        {disclosureGrants && (
          <Modal title="Shared context" onClose={() => setDisclosureGrants(null)}>
            <p>Revocation stops future use. It cannot retract content an engine already received.</p>
            {disclosureGrants.grants.length ? (
              <div>
                {disclosureGrants.grants.map((grant) => (
                  <div className="chat-tools-row" key={grant.id}>
                    <div className="chat-tools-row-info">
                      <div className="chat-tools-row-title"><strong>{grant.engine}</strong></div>
                      <p>{grant.source_kind === "note" ? "Note" : "Message"}
                        {grant.source_kind === "note" ? "" : ` #${grant.source_id}`} · {grant.status}</p>
                    </div>
                    {grant.status !== "revoked" && grant.status !== "expired" ? (
                      <button type="button" className="neo-button" onClick={() => revokeDisclosureGrant(grant.id)}>
                        Revoke
                      </button>
                    ) : null}
                  </div>
                ))}
              </div>
            ) : <p>No shared context in this chat.</p>}
          </Modal>
        )}
        {scopedReview && (
          <Modal title="Review changes from private run" onClose={() => setScopedReview(null)}>
            <p>These files will go into {scopedReview.into_copy ? "this chat’s copy" : "your folder"}.
              Check the changes before applying them.</p>
            <pre className="disclosure-preview">{scopedReview.patch || "No file changes."}</pre>
            <div className="dialog-actions">
              <button type="button" onClick={() => setScopedReview(null)}>Cancel</button>
              <button type="button" onClick={applyScopedReview}
                disabled={!scopedReview.files?.length || agentBusy}>Approve and apply</button>
            </div>
          </Modal>
        )}
        {pendingDisclosure && (
          <Modal key={pendingDisclosure.id} title="Approve private context" onClose={() => finishDisclosureDecision(pendingDisclosure, false)}>
            {pendingDisclosure.chatId === activeChat?.id ? null : <p>This is for the chat “{pendingDisclosure.title}”.</p>}
            <p>This exact prompt will be sent to the selected coding engine. It includes one
              earlier Neo source. The engine will work in a separate copy of the repository.</p>
            <pre className="disclosure-preview">{pendingDisclosure.text}</pre>
            <div className="dialog-actions">
              <button type="button" onClick={() => finishDisclosureDecision(pendingDisclosure, false)}>Cancel</button>
              <button type="button" onClick={approvePendingDisclosure}>Approve and send</button>
            </div>
          </Modal>
        )}
        {showOpenFolder && (
          <OpenFolderDialog
            projectId={null}
            onClose={() => setShowOpenFolder(false)}
            onAttached={handleFolderAttached}
          />
        )}
        {showChatTools && activeChat?.id && (
          <ChatToolsPanel
            key={activeChat.id}
            chatId={activeChat.id}
            mode={activeChat.agent_mode}
            executor={activeChat.executor}
            onClose={() => setShowChatTools(false)}
            onOpenFolder={() => {
              setShowChatTools(false);
              handleOpenFolder();
            }}
          />
        )}
        {/* Opens without a chat, like the skills panel: the question it answers
            is about the account, not about this conversation. */}
        {showUsage && <UsagePanel onClose={() => setShowUsage(false)} />}
        {/* Unlike the tools panel this opens without a chat: the library is
            worth managing before there is a conversation to scope it to, and
            the panel says so rather than the menu entry being dead. */}
        {showPrompts !== null && (
          <SavedPrompts prompts={prompts || []} draft={showPrompts} onChanged={loadPrompts}
            onClose={() => setShowPrompts(null)}
            onUse={(prompt) => {
              setShowPrompts(null);
              composerRef.current?.use(prompt);
            }} />
        )}
        {showSkills && (
          <SkillsPanel chatId={activeChat?.id ?? null} onClose={() => setShowSkills(false)} />
        )}
      </main>
      )}

      {showSettings && (
        <SettingsDialog
          section={settingsSection}
          onSectionChange={setSettingsSection}
          onClose={closeSettings}
          onOpenPage={openSettingsPage}
          profile={profile}
          onProfileUpdated={onProfileUpdated}
          theme={theme}
          onThemeChange={onThemeChange}
          background={background}
          intensity={intensity}
          onBackgroundChange={onBackgroundChange}
          onIntensityChange={onIntensityChange}
          hiddenSystemItems={hiddenSystemItems}
          onHiddenSystemItemsChange={onHiddenSystemItemsChange}
          voiceStatus={voiceStatus}
          onVoiceStatusChange={setVoiceStatus}
          keyboardPlatform={keyboardKeymap.platform}
          onKeyboardConfigChange={setKeyboardConfig}
          /* Signing in to an engine has to reach the composer's picker without
             a reload: its list was fetched when Agent mode was entered, and an
             engine that appears only on the next visit reads as one that did
             not connect. */
          onEnginesChanged={loadAgentContext}
          onChatsChanged={refreshSidebar}
          integrationReturn={integrationReturn}
        />
      )}

      {showLlmSettings && (
        <LLMSettingsDialog
          {...fromSettings(setShowLlmSettings)}
          onChanged={handleLlmConfigChanged}
        />
      )}
      {showProviderRuntime && <Modal title="Provider Runtime" {...fromSettings(setShowProviderRuntime)} wide><ProviderRuntime /></Modal>}
      {showEvaluationHarness && <Modal title="Evaluation Harness" {...fromSettings(setShowEvaluationHarness)} wide><EvaluationHarness /></Modal>}
      {showWorkspaceOrchestration && <Modal title="Workspace Orchestration" {...fromSettings(setShowWorkspaceOrchestration)} wide><WorkspaceOrchestration /></Modal>}
      {showContinuity && <Modal title="Continuity" {...fromSettings(setShowContinuity)} wide><Continuity /></Modal>}
      {showRulesSettings && <RulesProfiles {...fromSettings(setShowRulesSettings)} />}
      {showAgentSettings && <AgentSettings {...fromSettings(setShowAgentSettings)} />}
      {showBundles && <Modal title="Bundles" {...fromSettings(setShowBundles)} wide><Bundles /></Modal>}
      {showGitHub && <Modal title="GitHub" {...fromSettings(setShowGitHub)} wide><GitHub onClose={() => setShowGitHub(false)} /></Modal>}
      {showContextMemory && <Modal title="Context Memory" {...fromSettings(setShowContextMemory)} wide><ContextMemory /></Modal>}
      {showMemoryRetrieval && <Modal title="Workspace Retrieval" {...fromSettings(setShowMemoryRetrieval)} wide><MemoryRetrieval /></Modal>}
      {showEngine && <Modal title="Built-in engine" {...fromSettings(setShowEngine)} className="la-dialog"><EngineSettings /></Modal>}
      {showCommandSandbox && <Modal title="Command Sandbox" {...fromSettings(setShowCommandSandbox)} wide><CommandSandbox /></Modal>}
      {showLsp && <Modal title="Language Server Protocol" {...fromSettings(setShowLsp)} wide><LspPanel /></Modal>}
      {showReliableWebSearch && <Modal title="Reliable Web Search" {...fromSettings(setShowReliableWebSearch)} wide><WebSearch /></Modal>}

      {showMemory && (
        <MemoryDialog
          only={showMemory.only}
          memoryEnabled={memoryEnabled}
          memoryIncognito={memoryIncognito}
          onMemoryEnabledChange={setMemoryEnabled}
          onMemoryIncognitoChange={setMemoryIncognito}
          onClose={() => {
            setShowMemory(false);
          }}
        />
      )}

      {folderChoices.length > 0 && (
        <FolderChoice chat={folderChoices[0].chatId === activeChat?.id ? "" : folderChoices[0].title}
          decide={(choice) => {
            setFolderChoices((current) => current.slice(1));
            folderChoices[0].resolve(choice);
          }} />
      )}
      {showRunning && (
        <Running list={running} onLook={lookAtRunning} onOpen={openRunningItem} onClose={() => setShowRunning(false)} />
      )}
      <ConfirmDeleteDialog
        pendingDelete={pendingDelete}
        onCancel={() => setPendingDelete(null)}
        onConfirm={confirmDeletion}
      />
      {confirmingSignOut && (
        <ConfirmSignOutDialog
          profile={profile}
          workingCount={workingChatCount}
          onCancel={() => setConfirmingSignOut(false)}
          onConfirm={onSwitchProfile}
        />
      )}
      {showCommandPalette && (
        <CommandPalette
          keymap={keyboardKeymap}
          scopes={keyboardScopes}
          platform={keyboardKeymap.platform}
          onClose={() => setShowCommandPalette(false)}
        />
      )}
      {/* What is news belongs to Neo's own page. Over another app it would only be in the way. */}
      {SMALL ? null : (
        <>
          <BackgroundTurnToast
            notices={turnNotices}
            chatTitles={chatTitlesById}
            onOpen={(chatId, outcome) => {
              if (outcome === "workflow.waiting") openWorkflows();
              else if (outcome.startsWith("research.")) openResearch();
              else handleOpenChat(chatId);
            }}
            onDismiss={dismissTurnNotice}
          />
          <ReminderToast />
        </>
      )}
    </div>
  );
}

// Every key here holds state that belongs to one profile. They live in
// localStorage, which is scoped to the origin rather than to the profile, so a
// profile transition has to drop them explicitly, otherwise the next profile
// boots pointing at rows that only exist in the previous profile's store.
// An agent run is a turn of a chat, so the chat id is the only thing worth
// remembering: reopening it reattaches to a run still executing on the server.
// The last Notes view can name a folder or tags of this profile
// (LAST_VIEW_KEY in notes/notesController.js, not imported to keep Notes lazy).
export const PROFILE_SCOPED_STORAGE_KEYS = ["neo-active-chat-id", "neo-chat-begun", "neo-notes-last-view"];

export function clearProfileScopedState() {
  // Rendered message text is the previous profile's; it must not linger.
  clearMessageHtmlCache();
  try {
    for (const key of PROFILE_SCOPED_STORAGE_KEYS) localStorage.removeItem(key);
  } catch {
    /* storage is unavailable in private mode; nothing was persisted to clear */
  }
}

export default function App() {
  const [profile, showProfile] = useState(null);
  const setProfile = useCallback((next) => { pageOf(next); showProfile(next); }, []);
  // Another tab has opened another profile: nothing here can be read or saved any more.
  // ("another"), or nobody is logged in any more ("nobody").
  const [elsewhere, setElsewhere] = useState("");
  useEffect(() => {
    let told = false;
    whenAnotherProfile((why) => {
      if (!told) setElsewhere(why);
      told = true;
    });
    return () => whenAnotherProfile(null);
  }, []);
  const [checkingSession, setCheckingSession] = useState(true);
  const [theme, setTheme] = useState(DEFAULT_THEME_ID);
  const [background, setBackground] = useState(DEFAULT_BACKGROUND_ID);
  const [intensity, setIntensity] = useState(DEFAULT_INTENSITY_ID);
  const [hiddenSystemItems, setHiddenSystemItems] = useState([]);

  //: The one place a configuration response becomes what is on the screen, so
  //: the first-paint gate and signing in cannot drift apart in what they apply.
  //: A null response is a profile that could not be reached, which wears the
  //: defaults rather than nothing.
  //:
  //: The sidebar is in here with the palette rather than being fetched further
  //: down, and for the same reason. Both are things a profile decided once and
  //: expects to find the way it left them, and an entry that is pinned for a
  //: frame and then disappears is the flash-of-the-wrong-theme defect wearing a
  //: worse coat: a palette that corrects itself looks like a load, a menu that
  //: corrects itself looks like the setting did not save.
  function applyProfileConfig(appearance, sidebar, performancePreference) {
    // Auto, Light or Full: Light and Full also fix how much the page draws.
    setPerformanceMode(performancePreference?.mode);
    const nextTheme = appearance?.theme || DEFAULT_THEME_ID;
    const nextBackground = appearance?.background || DEFAULT_BACKGROUND_ID;
    setTheme(nextTheme);
    applyTheme(nextTheme);
    setBackground(nextBackground);
    applyBackground(nextBackground);
    setIntensity(appearance?.intensity || DEFAULT_INTENSITY_ID);
    setHiddenSystemItems(sidebar?.hidden || []);
  }

  // The appearance is fetched inside the gate that already holds back the first
  // paint of the real interface, rather than after it. A palette that arrives a
  // frame late is a visible flash of the wrong colours on every load, and this
  // costs nothing: the request goes out alongside the session check, not after
  // it, so the wait is the slower of the two rather than their sum.
  //
  // A profile that cannot be reached, or has never chosen, stays on the default
  // -- which is also what the loading line and the profile picker render in,
  // since there is no profile yet whose preference could apply.
  useEffect(() => {
    Promise.all([
      api.currentAccountProfile().then((data) => data.profile).catch(() => null),
      api.appearanceConfig().catch(() => null),
      api.sidebarNavConfig().catch(() => null),
      api.performance().catch(() => null),
    ])
      .then(([nextProfile, appearance, sidebar, performancePreference]) => {
        setProfile(nextProfile);
        applyProfileConfig(appearance, sidebar, performancePreference);
      })
      .finally(() => setCheckingSession(false));
  }, []);

  async function switchProfile() {
    whenAnotherProfile(null); // It is this page that logs out.
    try {
      await api.endAccountProfileSession();
    } catch {
      // Refused when another tab has opened another profile since. The page then shows that one.
    } finally {
      clearProfileScopedState();
      window.location.assign("/");
    }
  }

  if (checkingSession) {
    return <main className="profile-picker"><p className="profile-loading">Loading profiles…</p></main>;
  }
  if (!profile) {
    return (
      <ProfilePicker
        onSignedIn={(next) => {
          clearProfileScopedState();
          setProfile(next);
          // Signing in here does not reload the page, so everything fetched
          // before there was a profile is the default rather than this
          // profile's. Ask again now that there is a session to ask about --
          // both of them, or the half that is left out is the half that appears
          // to forget itself every time somebody logs back in.
          Promise.all([
            api.appearanceConfig().catch(() => null),
            api.sidebarNavConfig().catch(() => null),
            api.performance().catch(() => null),
          ])
            .then(([appearance, sidebar, performancePreference]) => (
              applyProfileConfig(appearance, sidebar, performancePreference)
            ))
            .catch(() => { /* stay on the defaults; the next load will try again */ });
        }}
      />
    );
  }
  return (
    <>
    <NeoApp
      profile={profile}
      onProfileUpdated={setProfile}
      onSwitchProfile={switchProfile}
      theme={theme}
      onThemeChange={setTheme}
      background={background}
      intensity={intensity}
      onBackgroundChange={setBackground}
      onIntensityChange={setIntensity}
      hiddenSystemItems={hiddenSystemItems}
      onHiddenSystemItemsChange={setHiddenSystemItems}
    />
    {elsewhere ? (
      <AnotherProfileDialog
        profile={profile}
        why={elsewhere}
        onClose={() => setElsewhere("")}
        onReload={() => { clearProfileScopedState(); window.location.assign("/"); }}
      />
    ) : null}
    </>
  );
}
