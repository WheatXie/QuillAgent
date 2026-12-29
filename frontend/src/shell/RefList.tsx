import { useContext, type ComponentProps } from "react";
import { FileText } from "lucide-react";
import { liveRef, lineRangeLabel } from "./refs";
import { AnswerSources, JumpToSource } from "./sourceContext";
import styles from "./RefList.module.css";

export type RefListProps = ComponentProps<"section"> & { "data-cited"?: string };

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
          const disabled = Boolean(chip.disabled || !target);
          const name = chip.fileName ?? "";
          const reason = chip.unavailableReason || "无法定位";
          const line = target ? lineRangeLabel(target.lineStart, target.lineEnd) : "";
          const place = [chip.position, line].filter(Boolean).join(" · ");
          const cut = name.length > 12 ? name.length - 5 : name.length;
          const head = name || (disabled ? reason : place);
          const showPlace = Boolean(place && (name || disabled));
          const note = disabled ? (name ? reason : "") : (target?.snippet.trim() ?? "");
          const title = [name, place, disabled ? reason : ""].filter(Boolean).join(" · ");
          return (
            <button
              key={chip.id}
              type="button"
              className={styles.item}
              disabled={disabled}
              title={title}
              onClick={() => target && !disabled && scope.jump(target)}
            >
              <span className={styles.meta}>
                <FileText className={styles.icon} size={12} aria-hidden="true" />
                <span className={styles.file}>
                  <span className={styles.fileHead}>{name ? name.slice(0, cut) : head}</span>
                  {name && cut < name.length && (
                    <span className={styles.fileTail}>{name.slice(cut)}</span>
                  )}
                </span>
              </span>
              {showPlace && <span className={styles.place}>{place}</span>}
              {note && <span className={disabled ? styles.status : styles.snippet}>{note}</span>}
            </button>
          );
        })}
      </div>
    </details>
  );
}
