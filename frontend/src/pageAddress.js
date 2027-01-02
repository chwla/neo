/** Where Neo's pages live in the address bar, so that Back and a reload stay with them. */
const ADDRESSES = {
  research: "/research",
  notes: "/notes",
  tasks: "/tasks",
  calendar: "/calendar",
  workflows: "/workflows",
  files: "/files",
  gallery: "/gallery",
  repos: "/repositories",
  localModels: "/local-models",
  compareModels: "/compare-models",
};

/** Chats and projects have addresses of their own, so they answer null here. */
export const pageAddress = (view) => (Object.hasOwn(ADDRESSES, view) ? ADDRESSES[view] : null);

export function pageAt(pathname) {
  const path = pathname.replace(/\/+$/, "");
  return Object.keys(ADDRESSES).find((view) => ADDRESSES[view] === path) ?? null;
}
