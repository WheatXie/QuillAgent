import { useState, useEffect, useRef } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  ArrowLeft,
  BookOpenCheck,
  Check,
  ChevronRight,
  Download,
  FileUp,
  Plus,
  Trash2,
} from "lucide-react";
import { send, ApiFailure } from "@/api";
import { SettingsSaveButton } from "./SettingsSaveButton";
import {
  scenes,
  blankSkill,
  examples,
  fromMarkdown,
  exportSkill,
  cleanSkill,
  checkSkill,
  type Library,
  type Skill,
  type Scene,
} from "./skillFile";
import s from "./ProjectSkills.module.css";

interface Editor {
  current: Skill;
  name?: string;
  keywords: string;
  version: number;
}
const unfinished = new Map<string, Editor>();
const sceneKeys = Object.keys(scenes) as Scene[];

function Toggle({
  active,
  disabled,
  label,
  onClick,
}: {
  active: boolean;
  disabled: boolean;
  label: string;
  onClick: () => void;
}) {
  const reduce = useReducedMotion();
  return (
    <button
      type="button"
      className={s.toggle}
      aria-label={label}
      role="switch"
      aria-checked={active}
      disabled={disabled}
      onClick={onClick}
    >
      <motion.span
        initial={false}
        animate={{ x: active ? 15 : 0 }}
        transition={reduce ? { duration: 0 } : { type: "spring", stiffness: 530, damping: 30 }}
      />
    </button>
  );
}
function download(skill: Skill) {
  const url = URL.createObjectURL(
    new Blob([exportSkill(skill)], { type: "text/markdown;charset=utf-8" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = "SKILL.md";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function ProjectSkills({ project }: { project: { id: string; name: string } }) {
  const url = "/api/projects/" + project.id + "/skills";
  const [library, setLibrary] = useState<Library | null>(null);
  const [edit, setEdit] = useState<Editor | null>(() => unfinished.get(project.id) ?? null);
  const [savedSeq, setSavedSeq] = useState(0);
  const [clean, setClean] = useState(false);
  const [working, setWorking] = useState(false);
  const [retry, setRetry] = useState(0);
  const [notice, setNotice] = useState("");
  const [remove, setRemove] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();
  const current = edit?.current;
  const outdated = !!(edit && library && edit.version !== library.version);
  const count = library?.items.length ?? 0;
  useEffect(() => {
    const controller = new AbortController();
    send<Library>("GET", url, undefined, controller.signal)
      .then(setLibrary)
      .catch((err) => {
        if (!controller.signal.aborted)
          setNotice(err instanceof Error ? err.message : "无法读取项目指引");
      });
    return () => controller.abort();
  }, [url, retry]);
  function update(next: Editor | null) {
    setClean(false);
    setEdit(next);
    if (next) unfinished.set(project.id, next);
    else unfinished.delete(project.id);
    setRemove(false);
    setNotice("");
  }
  function open(item: Skill, existing = false) {
    update({
      version: library?.version ?? 0,
      current: item,
      name: existing ? item.name : undefined,
      keywords: item.triggers.join("，"),
    });
    scroller.current?.scrollTo({ top: 0 });
  }
  function patch(change: Partial<Skill>) {
    if (edit) update({ ...edit, current: { ...edit.current, ...change } });
  }
  async function readFile(item: File) {
    try {
      if (item.size > 65536) throw Error("文件较长，请整理成短指引后导入");
      const text = new TextDecoder("utf-8", { fatal: true }).decode(await item.arrayBuffer());
      open(fromMarkdown(text));
      setNotice("请检查名称、简介和正文。导入时默认关闭，外部引用与脚本不会载入。");
    } catch (err) {
      setNotice(
        err instanceof TypeError ? "请选择 UTF-8 文本文件" : String((err as Error).message),
      );
    }
  }
  async function save(items: Skill[], submitted?: Skill) {
    if (!library || working || outdated) return;
    setWorking(true);
    try {
      const data = await send<Library>("PUT", url, { version: library.version, items });
      setLibrary(data);
      const saved = submitted && data.items.find((item) => item.name === submitted.name);
      if (saved) {
        unfinished.delete(project.id);
        setEdit({
          version: data.version,
          current: saved,
          name: saved.name,
          keywords: saved.triggers.join("，"),
        });
        setNotice("");
        setRemove(false);
        setClean(true);
        setSavedSeq((seq) => seq + 1);
      } else {
        update(null);
        if (edit) scroller.current?.scrollTo({ top: 0 });
      }
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "保存失败，请稍后再试");
      if (err instanceof ApiFailure && err.status === 409) setRetry((n) => n + 1);
    } finally {
      setWorking(false);
    }
  }
  function commit() {
    if (!edit || !library) return;
    if (clean) {
      update(null);
      return;
    }
    const next = cleanSkill(edit.current, edit.keywords);
    const other = library.items.filter((x) => x.name !== edit.name);
    const message = checkSkill(next, other);
    if (message) {
      setNotice(message);
      return;
    }
    const items = edit.name
      ? library.items.map((x) => (x.name === edit.name ? next : x))
      : [...other, next];
    void save(items, next);
  }
  const tip = outdated ? "项目指引已在别处更改。请先导出这份草稿，再返回查看新版本。" : notice;
  return (
    <div className={"settingsSection " + s.space}>
      <div className={"settingsBody " + s.body} ref={scroller}>
        <AnimatePresence initial={false} mode="wait">
          <motion.div
            key={edit ? "edit" : "browse"}
            initial={reduced ? false : { opacity: 0, x: edit ? 10 : -8 }}
            animate={{ x: 0, opacity: 1 }}
            exit={reduced ? { opacity: 1 } : { x: edit ? 6 : -6, opacity: 0 }}
            transition={{ duration: reduced ? 0 : 0.16 }}
          >
            {!library ? (
              <div className={s.heading}>
                {notice ? (
                  <button onClick={() => setRetry((n) => n + 1)}>重新载入</button>
                ) : (
                  "正在读取项目指引…"
                )}
              </div>
            ) : current && edit ? (
              <>
                <div className={s.heading}>
                  <button
                    type="button"
                    aria-label={clean ? "返回列表" : "放弃草稿并返回"}
                    title={clean ? "返回列表" : "放弃草稿并返回"}
                    disabled={working}
                    onClick={() => update(null)}
                  >
                    <ArrowLeft />
                  </button>
                  <strong>{edit.name ? "修改 Skill" : "添加 Skill"}</strong>
                  <button
                    type="button"
                    title="导出名称、简介与正文"
                    onClick={() => download(current)}
                  >
                    <Download />
                    导出
                  </button>
                </div>
                <fieldset className={s.form} disabled={working || outdated}>
                  <label>
                    名称
                    <input
                      placeholder="compare-papers"
                      value={current.name}
                      onChange={(e) => patch({ name: e.target.value })}
                      spellCheck={false}
                    />
                  </label>
                  <label>
                    简介
                    <input
                      value={current.description}
                      placeholder="适合什么时候用"
                      onChange={(e) => patch({ description: e.target.value })}
                    />
                  </label>
                  <div className={s.choice} role="group" aria-label="使用场景">
                    {sceneKeys.map((key) => (
                      <button
                        type="button"
                        key={key}
                        aria-pressed={current.scenes.includes(key)}
                        onClick={() =>
                          patch({
                            scenes: current.scenes.includes(key)
                              ? current.scenes.filter((scene) => scene !== key)
                              : [...current.scenes, key],
                          })
                        }
                      >
                        {current.scenes.includes(key) && <Check />}
                        {scenes[key]}
                      </button>
                    ))}
                  </div>
                  <label>
                    指引正文 <small>{current.instructions.length} / 6000</small>
                    <textarea
                      rows={6}
                      value={current.instructions}
                      onChange={(e) => patch({ instructions: e.target.value })}
                      placeholder="写下希望助手遵循的方法…"
                    />
                  </label>
                  <div className={s.row}>
                    <span>在所选场景中每次使用</span>
                    <Toggle
                      active={current.always}
                      disabled={working || outdated}
                      label="每次使用"
                      onClick={() => patch({ always: !current.always })}
                    />
                  </div>
                  {!current.always && (
                    <label>
                      触发词（可选）
                      <input
                        placeholder="例如 复核结果，对比论文"
                        value={edit.keywords}
                        onChange={(e) => update({ ...edit, keywords: e.target.value })}
                      />
                      <small>用逗号分隔。留空时，输入 @{current.name || "名称"} 即可调用。</small>
                    </label>
                  )}
                  <div className={s.row}>
                    <span>在当前项目启用</span>
                    <Toggle
                      active={current.enabled}
                      disabled={working || outdated}
                      label="在当前项目启用"
                      onClick={() => patch({ enabled: !current.enabled })}
                    />
                  </div>
                </fieldset>
              </>
            ) : (
              <>
                <div className={s.heading}>
                  <strong title={project.name}>{project.name}</strong>
                  <input
                    ref={file}
                    type="file"
                    hidden
                    accept=".md,.markdown,.txt"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      e.target.value = "";
                      if (f) void readFile(f);
                    }}
                  />
                  <button
                    type="button"
                    onClick={() => file.current?.click()}
                    disabled={working || count >= 32}
                  >
                    <FileUp />
                    导入
                  </button>
                  <button
                    type="button"
                    className={s.primary}
                    onClick={() => open(blankSkill())}
                    disabled={working || count >= 32}
                  >
                    <Plus />
                    新建
                  </button>
                </div>
                <p>
                  在提问或改稿要求中输入 <b>@名称</b>，也能用触发词或设为常驻。快速问答不加载
                  Skill。
                </p>
                {library.items.length > 0 && (
                  <div className={s.list}>
                    {library.items.map((item) => (
                      <div className={s.entry} key={item.name}>
                        <button type="button" disabled={working} onClick={() => open(item, true)}>
                          <span>
                            <b>@{item.name}</b>
                            <span>{item.description}</span>
                            <small>
                              {item.scenes.map((scene) => scenes[scene]).join(" · ")} ·
                              {item.always
                                ? "常驻"
                                : item.triggers.length
                                  ? "触发词或点名"
                                  : "点名使用"}
                            </small>
                          </span>
                          <ChevronRight />
                        </button>
                        <Toggle
                          active={item.enabled}
                          disabled={working}
                          label={"启用 " + item.name}
                          onClick={() =>
                            void save(
                              library.items.map((t) =>
                                t === item ? { ...t, enabled: !t.enabled } : t,
                              ),
                            )
                          }
                        />
                      </div>
                    ))}
                  </div>
                )}
                {count < 32 &&
                  examples.some(
                    (sample) => !library.items.some((item) => item.name === sample.name),
                  ) && (
                    <div className={s.examples}>
                      <h3>从示例开始</h3>
                      {examples
                        .filter(
                          (sample) => !library.items.some((item) => item.name === sample.name),
                        )
                        .map((item) => (
                          <button
                            type="button"
                            key={item.name}
                            onClick={() => open({ ...item, enabled: true })}
                            disabled={working}
                          >
                            <BookOpenCheck />
                            <span>
                              <b>{scenes[item.scenes[0]]}</b>
                              {item.description}
                            </span>
                            <ChevronRight />
                          </button>
                        ))}
                    </div>
                  )}
                <p className={s.hint}>
                  可导入 SKILL.md 的文字内容。每轮最多 4 份，合计约 8,000
                  字符。研究记录会显示实际使用的指引。
                </p>
              </>
            )}
          </motion.div>
        </AnimatePresence>
      </div>
      {tip && (
        <div className={s.notice} role="status">
          {tip}
        </div>
      )}
      {current && library && (
        <div className={s.bar}>
          {edit?.name &&
            !outdated &&
            (remove ? (
              <>
                <button
                  className={s.remove}
                  onClick={() => void save(library.items.filter((x) => x.name !== edit.name))}
                  disabled={working}
                >
                  确认移除
                </button>
                <button onClick={() => setRemove(false)}>取消</button>
              </>
            ) : (
              <button
                aria-label="删除指引"
                className={s.remove}
                onClick={() => setRemove(true)}
                disabled={working}
              >
                <Trash2 />
              </button>
            ))}
          <span />
          {!clean && (
            <button disabled={working} onClick={() => update(null)}>
              {outdated ? "返回" : "放弃"}
            </button>
          )}
          {!outdated && (
            <SettingsSaveButton
              label={clean ? "完成" : "保存指引"}
              disabled={working}
              savedSeq={clean ? savedSeq : 0}
              loading={working}
              onClick={commit}
            />
          )}
        </div>
      )}
    </div>
  );
}
