import type { Content, Snapshot } from "./protocol";

type Phase = "closed" | "loading" | "ready" | "dirty" | "saving" | "conflict" | "error";
export interface State<T extends Content> {
  phase: Phase;
  doc: Snapshot<T> | null;
  error: string;
  sourceUnavailable?: boolean;
  undo: boolean;
  redo: boolean;
}
export interface Storage<T extends Content> {
  read: () => Promise<Snapshot<T>>;
  write: (version: number, body: T) => Promise<Snapshot<T>>;
}
const cap = 32;

/** 每个文件、每个图层只有一个写队列。手速快于网络时，保存回执只能推进版本，不能把文字倒回去。 */
export class Replica<T extends Content> {
  private storage: Storage<T>;
  private state: State<T> = { phase: "closed", doc: null, error: "", undo: false, redo: false };
  private listeners = new Set<() => void>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  private operation: Promise<void> | null = null;
  private dirty = false;
  private past: T[] = [];
  private future: T[] = [];
  private group: { key: string; time: number } | null = null;
  constructor(storage: Storage<T>) {
    this.storage = storage;
  }
  subscribe = (cb: () => void) => {
    this.listeners.add(cb);
    return () => {
      this.listeners.delete(cb);
    };
  };
  get = () => this.state;
  changed = () => this.dirty;
  private publish(phase: Phase, doc = this.state.doc, error = "", sourceUnavailable = false) {
    this.state = {
      phase,
      doc,
      error,
      sourceUnavailable,
      undo: this.past.length > 0,
      redo: this.future.length > 0,
    };
    this.listeners.forEach((cb) => cb());
  }
  private cancel() {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }
  private fail(error: unknown) {
    const conflict =
      !!error && typeof error === "object" && "status" in error && error.status === 409;
    this.publish(
      conflict ? "conflict" : "error",
      this.state.doc,
      error instanceof Error ? error.message : "网络异常，请重试",
      !!error &&
        typeof error === "object" &&
        "code" in error &&
        (error.code === 40914 || error.code === 40404),
    );
  }
  replace = (doc: Snapshot<T>, previous: T[] = []) => {
    this.cancel();
    this.past = previous.slice(-cap);
    this.future = [];
    this.group = null;
    this.dirty = false;
    this.publish("ready", doc);
  };
  open = async (discard = false) => {
    if (this.operation) await this.operation;
    if ((this.dirty && !discard) || this.state.phase === "loading") return;
    this.cancel();
    const run = async () => {
      this.publish("loading");
      try {
        this.replace(await this.storage.read());
      } catch (err) {
        this.fail(err);
      }
    };
    this.operation = run().finally(() => {
      this.operation = null;
    });
    await this.operation;
  };
  private set(content: T) {
    const { doc, phase } = this.state;
    if (!doc) return;
    this.dirty = true;
    this.cancel();
    if (phase === "conflict" || phase === "error") {
      this.publish(phase, { ...doc, content }, this.state.error, this.state.sourceUnavailable);
      return;
    }
    this.publish("dirty", { ...doc, content });
    this.timer = setTimeout(() => void this.flush(), 680);
  }
  update = (change: (current: T) => T, key?: string) => {
    const { doc, phase } = this.state;
    if (!doc || doc.busy || phase === "loading") return;
    const next = change(doc.content);
    if (next === doc.content) return;
    const now = Date.now();
    if (!key || key !== this.group?.key || now - this.group.time > 900) {
      this.past = [...this.past.slice(1 - cap), doc.content];
    }
    this.group = key ? { key, time: now } : null;
    this.future = [];
    this.set(next);
  };
  undo = () => this.step(this.past, this.future);
  redo = () => this.step(this.future, this.past);
  private step(from: T[], to: T[]) {
    const { doc, phase } = this.state;
    if (!doc || doc.busy || phase === "loading") return;
    const next = from.pop();
    if (!next) return;
    this.group = null;
    to.push(doc.content);
    this.set(next);
  }
  private async drain() {
    while (this.dirty && this.state.doc) {
      const writing = this.state.doc;
      this.publish("saving");
      try {
        const saved = await this.storage.write(writing.version, writing.content);
        const latest = this.get().doc;
        if (latest && latest.content !== writing.content) {
          this.publish("dirty", { ...saved, content: latest.content });
        } else {
          this.dirty = false;
          this.publish("ready", saved);
        }
        this.cancel();
      } catch (error) {
        this.cancel();
        this.fail(error);
        return;
      }
    }
  }
  /** 导出、查找与助手操作只能基于已经保存成功的版本。 */
  flush = async (retry = false): Promise<Snapshot<T> | null> => {
    this.cancel();
    if (this.operation) await this.operation;
    if (this.state.phase === "conflict" || (!retry && this.state.phase === "error")) return null;
    if (this.dirty && !this.operation) {
      this.operation = this.drain().finally(() => {
        this.operation = null;
      });
    }
    if (this.operation) await this.operation;
    return this.state.phase === "ready" ? this.state.doc : null;
  };
}
