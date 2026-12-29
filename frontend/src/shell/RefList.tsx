import { useContext, type ComponentProps } from "react";
import { liveRef, lineRangeLabel, type RefTarget } from "./refs";
import { AnswerSources, JumpToSource } from "./sourceContext";
import styles from "./RefList.module.css";

export type RefListProps = ComponentProps<"section"> & { "data-cited"?: string };

function placeOf(t?: RefTarget): string {
  if (!t) return "";
  const pos = t.paragraph ? `第 ${t.paragraph} 段` : t.page > 0 ? `第 ${t.page} 页` : "";
  const line = lineRangeLabel(t.lineStart, t.lineEnd);
  return [pos, line].filter(Boolean).join(" · ");
}

export function RefList({ "data-cited": dataCited, children, className, id }: RefListProps) {
  const refs = useContext(AnswerSources);
  const scope = useContext(JumpToSource);
  if (typeof dataCited !== "string")
    return (
      <section className={className} id={id}>
        {children}
      </section>
    );
  if (!scope) return null;
  const cited = new Set(
    dataCited
      .split(/\s+/)
      .filter(Boolean)
      .map((s) => s.toUpperCase()),
  );
  const rest = refs
    .filter((chip) => !chip.evidenceIds?.some((s) => cited.has(s.trim().toUpperCase())))
    .map((chip) => liveRef(chip, scope.files));
  if (rest.length === 0) return null;
  const heading = `${cited.size > 0 ? "其他来源" : "参考来源"} · ${rest.length} 处`;
  return (
    <details className={styles.details}>
      <summary className={styles.summary}>{heading}</summary>
      <div className={styles.list}>
        {rest.map((chip) => {
          const target = chip.target;
          const file = target ? scope.files.find((item) => item.id === target.fileId) : undefined;
          const disabled = Boolean(chip.disabled || !target);
          const name = file?.name ?? "";
          const cut = name.length > 12 ? name.length - 5 : name.length;
          const place = placeOf(target);
          const status = !target
            ? "无法定位"
            : !file
              ? "原文已删除"
              : chip.label.endsWith("旧版")
                ? "旧版，需重新核对"
                : chip.label.endsWith("原文未就绪")
                  ? "原文未就绪"
                  : "无法定位";
          const note = !disabled ? target?.snippet.trim() : file ? status : "";
          return (
            <button
              key={chip.id}
              type="button"
              className={styles.item}
              disabled={disabled}
              title={chip.location ?? chip.label}
              onClick={() => target && !disabled && scope.jump(target)}
            >
              <span className={styles.meta}>
                <svg className={styles.icon} viewBox="0 0 12 12" aria-hidden="true">
                  <path
                    d="M2.5 1.5h5l2 2v7h-7zM7.5 1.5v2h2"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.1"
                    strokeLinejoin="round"
                  />
                </svg>
                <span className={styles.file}>
                  <span className={styles.fileHead}>{name ? name.slice(0, cut) : status}</span>
                  {cut < name.length && <span className={styles.fileTail}>{name.slice(cut)}</span>}
                </span>
                {place && <span className={styles.place}>{place}</span>}
              </span>
              {note && <span className={disabled ? styles.status : styles.snippet}>{note}</span>}
            </button>
          );
        })}
      </div>
    </details>
  );
}
