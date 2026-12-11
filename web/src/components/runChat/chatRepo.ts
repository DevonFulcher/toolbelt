// The repo last picked for a task's chat, remembered between visits (a convenience only).
const KEY = "tt-ui-chat-repo";

export function lastChatRepo(): number | null {
  try {
    const value = Number(window.localStorage.getItem(KEY));
    return Number.isInteger(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

export function rememberChatRepo(repoId: number): void {
  try {
    window.localStorage.setItem(KEY, String(repoId));
  } catch {
    // not remembered
  }
}
