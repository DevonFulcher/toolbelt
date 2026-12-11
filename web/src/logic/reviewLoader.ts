// Loads each file's diff when its card is near the screen, not before, a few at
// a time. The newest wish goes first (the user is looking at it now), and a card
// that leaves before its turn is dropped, so scrolling fast through a long
// review asks the server only for the files that were stopped at.
import type { ReviewFile } from "../api/generated";

export type FileLoad =
  | { state: "idle" }
  | { state: "loading" }
  | { state: "ready"; data: ReviewFile }
  | { state: "error"; message: string };

const IDLE: FileLoad = { state: "idle" };

export class ReviewDiffLoader {
  private readonly loads = new Map<string, FileLoad>();
  private readonly waiting: string[] = [];
  private readonly running = new Map<string, AbortController>();
  private readonly listeners = new Set<() => void>();
  private disposed = false;

  constructor(
    private readonly fetchFile: (path: string, signal: AbortSignal) => Promise<ReviewFile>,
    private readonly limit: number,
  ) {}

  /** For `useSyncExternalStore`. */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  get(path: string): FileLoad {
    return this.loads.get(path) ?? IDLE;
  }

  /** The file's diff is wanted: start it, or queue it behind the running ones. */
  want(path: string): void {
    const load = this.get(path);
    if (this.disposed || load.state === "ready" || load.state === "error") return;
    if (this.running.get(path)?.signal.aborted === false) return;
    const queued = this.waiting.indexOf(path);
    if (queued !== -1) this.waiting.splice(queued, 1);
    this.waiting.push(path);
    this.set(path, { state: "loading" });
    this.pump();
  }

  /** The file is no longer wanted: a diff still waiting is dropped, one in flight is cancelled. */
  unwant(path: string): void {
    const queued = this.waiting.indexOf(path);
    if (queued !== -1) {
      this.waiting.splice(queued, 1);
      this.set(path, IDLE);
      return;
    }
    this.running.get(path)?.abort();
  }

  /** Forget the failure, so the next `want` tries again. */
  retry(path: string): void {
    if (this.get(path).state === "error") this.loads.delete(path);
    this.want(path);
  }

  dispose(): void {
    this.disposed = true;
    this.waiting.length = 0;
    for (const controller of this.running.values()) controller.abort();
  }

  private pump(): void {
    while (this.running.size < this.limit) {
      // The newest wish that is not still being cancelled (it is tried again once that ends).
      const index = this.waiting.findLastIndex((path) => !this.running.has(path));
      if (index === -1) return;
      const path = this.waiting.splice(index, 1)[0];
      const controller = new AbortController();
      this.running.set(path, controller);
      this.fetchFile(path, controller.signal)
        .then((data) => this.finish(path, controller, { state: "ready", data }))
        .catch((failure: unknown) =>
          this.finish(
            path,
            controller,
            controller.signal.aborted
              ? IDLE
              : { state: "error", message: failure instanceof Error ? failure.message : String(failure) },
          ),
        );
    }
  }

  private finish(path: string, controller: AbortController, load: FileLoad): void {
    this.running.delete(path);
    if (!this.disposed) {
      // A cancelled file may have been wanted again since: it is then queued, and not loading twice.
      this.set(path, controller.signal.aborted && this.waiting.includes(path) ? { state: "loading" } : load);
      this.pump();
    }
  }

  private set(path: string, load: FileLoad): void {
    if (load.state === "idle") this.loads.delete(path);
    else this.loads.set(path, load);
    for (const listener of this.listeners) listener();
  }
}
