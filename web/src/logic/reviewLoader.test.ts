import { describe, expect, test } from "vitest";
import type { ReviewFile } from "../api/generated";
import { ReviewDiffLoader } from "./reviewLoader";

const file = (path: string): ReviewFile => ({ path }) as ReviewFile;

/** A fetcher whose requests the test settles by hand. */
function fakeFetch() {
  const started: string[] = [];
  const pending = new Map<string, { resolve: (f: ReviewFile) => void; reject: (e: Error) => void; signal: AbortSignal }>();
  const fetchFile = (path: string, signal: AbortSignal) =>
    new Promise<ReviewFile>((resolve, reject) => {
      started.push(path);
      pending.set(path, { resolve, reject, signal });
      signal.addEventListener("abort", () => reject(new Error("aborted")));
    });
  return { started, pending, fetchFile };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("ReviewDiffLoader", () => {
  test("starts at most `limit` files and queues the rest, newest first", async () => {
    const fake = fakeFetch();
    const loader = new ReviewDiffLoader(fake.fetchFile, 2);
    for (const path of ["a", "b", "c", "d"]) loader.want(path);

    expect(fake.started).toEqual(["a", "b"]);
    expect(loader.get("d")).toEqual({ state: "loading" });

    fake.pending.get("a")?.resolve(file("a"));
    await settle();
    expect(fake.started).toEqual(["a", "b", "d"]);
    expect(loader.get("a")).toEqual({ state: "ready", data: file("a") });
  });

  test("a file that is no longer wanted before its turn is never fetched", async () => {
    const fake = fakeFetch();
    const loader = new ReviewDiffLoader(fake.fetchFile, 1);
    loader.want("a");
    loader.want("b");
    loader.unwant("b");

    fake.pending.get("a")?.resolve(file("a"));
    await settle();

    expect(fake.started).toEqual(["a"]);
    expect(loader.get("b")).toEqual({ state: "idle" });
  });

  test("a file in flight that is no longer wanted is cancelled and can be wanted again", async () => {
    const fake = fakeFetch();
    const loader = new ReviewDiffLoader(fake.fetchFile, 1);
    loader.want("a");
    const first = fake.pending.get("a");
    loader.unwant("a");
    expect(first?.signal.aborted).toBe(true);
    loader.want("a");
    await settle();

    expect(loader.get("a")).toEqual({ state: "loading" });
    expect(fake.started).toEqual(["a", "a"]);
  });

  test("a failure is kept on the file and retry asks again", async () => {
    const fake = fakeFetch();
    const loader = new ReviewDiffLoader(fake.fetchFile, 1);
    loader.want("a");
    fake.pending.get("a")?.reject(new Error("boom"));
    await settle();
    expect(loader.get("a")).toEqual({ state: "error", message: "boom" });

    loader.want("a");
    expect(fake.started).toEqual(["a"]);
    loader.retry("a");
    expect(fake.started).toEqual(["a", "a"]);
  });

  test("a loaded file is not fetched again", async () => {
    const fake = fakeFetch();
    const loader = new ReviewDiffLoader(fake.fetchFile, 1);
    loader.want("a");
    fake.pending.get("a")?.resolve(file("a"));
    await settle();
    loader.want("a");

    expect(fake.started).toEqual(["a"]);
  });
});
