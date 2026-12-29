import {
  Children,
  cloneElement,
  isValidElement,
  useContext,
  useState,
  type ComponentProps,
  type ReactNode,
} from "react";
import * as Popover from "@radix-ui/react-popover";
import { motion, useReducedMotion } from "motion/react";
import { ArrowUpRight } from "lucide-react";
import { liveRef, lineRangeLabel, type RefTarget, type RefChip } from "./refs";
import { citationFocus } from "./citationFocus";
import styles from "./InlineSources.module.css";

import { JumpToSource, AnswerSources } from "./sourceContext";
type SpanProps = ComponentProps<"span"> & { "data-evidence"?: string };
export function EvidenceSpan(props: SpanProps) {
  const mark = props["data-evidence"];
  const sources = useContext(AnswerSources);
  const scope = useContext(JumpToSource);
  if (!mark || !scope || !sources.length)
    return (
      <span className={props.className}>
        {props.children}
        {mark}
      </span>
    );
  const ids = mark.toUpperCase().match(/E\d+/g) ?? [];
  const matches = [
    ...new Set(ids.flatMap((id) => sources.filter((item) => item.evidenceIds?.includes(id)))),
  ].map((chip) => liveRef(chip, scope.files, ids));
  const missing = ids.filter((id) => !matches.some((item) => item.evidenceIds?.includes(id)));
  const available = matches.filter((c) => !c.disabled && c.target);
  // 同一短章节经常同时返回标题和正文，默认点击优先落在该证据的正文。
  const first = available[0];
  const primary = first?.target?.paragraph
    ? (available.find(
        (c) =>
          c.target?.fileId === first.target?.fileId &&
          c.evidenceIds?.some((id) => first.evidenceIds?.includes(id)) &&
          !/^#{1,6}\s/.test(c.target?.snippet ?? ""),
      ) ?? first)
    : first;
  const unknown =
    missing.length > 0
      ? missing.map((id) => (
          <span className={styles.unavailable} key={id} title="本次未确认该编号">
            [{id}]
          </span>
        ))
      : matches.length === 0 && (
          <span className={styles.unavailable} title="本次未确认该编号">
            {mark}
          </span>
        );
  if (primary?.target) {
    return (
      <>
        <CitedText items={matches} main={primary.target} onJump={scope.jump}>
          {props.children}
        </CitedText>
        {unknown}
      </>
    );
  }
  const reasons = [...new Set(matches.map((m) => m.unavailableReason).filter(Boolean))];
  const reason = reasons.join("；") || "来源不可用或版本已变化";
  const status = reason.includes("删除")
    ? "原文已删除"
    : /版本|旧版|更新/.test(reason)
      ? "原文已更新"
      : reason.includes("未就绪")
        ? "原文未就绪"
        : "原文不可用";
  const files = [...new Set(matches.map((m) => m.fileName).filter(Boolean))].join("、");
  const staleTitle = [files, reason].filter(Boolean).join(" · ");
  return (
    <span>
      {props.children}
      {matches.length > 0 && (
        <span className={styles.unavailable} title={staleTitle}>
          {status}
        </span>
      )}
      {unknown}
    </span>
  );
}

function extractText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractText(node.props.children);
  }
  const items: ReactNode = node;
  return Array.isArray(node) ? Children.toArray(items).map(extractText).join("") : "";
}

function positionOf(item?: RefChip, target?: RefTarget): string {
  if (item?.position) return item.position;
  const t = item?.target ?? target;
  return t?.paragraph ? `第 ${t.paragraph} 段` : t && t.page > 0 ? `第 ${t.page} 页` : "";
}

function shortPlace(item?: RefChip, target?: RefTarget): string {
  return positionOf(item, target) || "查看原文";
}

function placeOf(item?: RefChip, target?: RefTarget): string {
  const t = item?.target ?? target;
  return [positionOf(item, target), t ? lineRangeLabel(t.lineStart, t.lineEnd) : ""]
    .filter(Boolean)
    .join(" · ");
}

function titleOf(item?: RefChip, target?: RefTarget): string {
  return [item?.fileName, placeOf(item, target)].filter(Boolean).join(" · ");
}

function CitedText({
  items,
  main,
  onJump,
  children,
}: {
  items: RefChip[];
  main: RefTarget;
  onJump: (target: RefTarget) => void;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const reduced = useReducedMotion();
  const available = items.filter(
    (c): c is RefChip & { target: RefTarget } => !c.disabled && !!c.target,
  );
  const first = available.find((c) => c.target === main) ?? available[0] ?? items[0];
  const place = shortPlace(first, main);
  const mainDesc = titleOf(first, main) || place;
  const jump = () => onJump(main);
  const plain = extractText(children);
  const hasBody = Boolean(plain.trim());
  const hits = hasBody
    ? citationFocus(
        plain,
        available.map((c) => c.target.snippet),
      )
    : [];

  let body: ReactNode = children;
  if (hasBody && hits.length > 0) {
    let offset = 0;
    const renderLeaf = (str: string, leafStart: number): ReactNode => {
      const leafEnd = leafStart + str.length;
      const parts: ReactNode[] = [];
      let local = 0;
      for (const hit of hits) {
        if (hit.end <= leafStart) continue;
        if (hit.start >= leafEnd) break;
        const s = Math.max(0, hit.start - leafStart);
        const e = Math.min(str.length, hit.end - leafStart);
        if (s > local) parts.push(str.slice(local, s));
        const item = available[hit.source];
        const desc = titleOf(item) || shortPlace(item);
        parts.push(
          <span
            key={`hit-${leafStart + s}`}
            role="link"
            tabIndex={0}
            data-inline-source={item.evidenceIds?.join(" ")}
            className={styles.quote}
            title={desc}
            aria-label={str.slice(s, e)}
            aria-description={`查看原文 · ${desc}`}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                onJump(item.target);
              }
            }}
            onClick={() => {
              if (!window.getSelection()?.toString()) onJump(item.target);
            }}
          >
            {str.slice(s, e)}
          </span>,
        );
        local = e;
      }
      if (parts.length === 0) return str;
      if (local < str.length) parts.push(str.slice(local));
      return parts;
    };
    const walk = (node: ReactNode): ReactNode => {
      if (typeof node === "string" || typeof node === "number") {
        const str = String(node);
        const leafStart = offset;
        offset += str.length;
        return renderLeaf(str, leafStart);
      }
      if (isValidElement<{ children?: ReactNode }>(node) && node.props.children !== undefined) {
        return cloneElement(node, undefined, Children.map(node.props.children, walk));
      }
      if (Array.isArray(node)) return Children.map(node, walk);
      return node;
    };
    body = Children.map(children, walk);
  }

  return (
    <span className={styles.wrapper}>
      {hasBody ? body : null}
      {items.length > 1 ? (
        <Popover.Root open={open} onOpenChange={setOpen}>
          <Popover.Trigger asChild>
            <button
              type="button"
              className={styles.badge}
              title={`${mainDesc} 等 ${items.length} 处原文`}
              aria-label={`查看 ${items.length} 处原文，首处为 ${mainDesc}`}
            >
              {place} +{items.length - 1}
            </button>
          </Popover.Trigger>
          <Popover.Portal>
            <Popover.Content
              asChild
              side="bottom"
              align="start"
              sideOffset={7}
              collisionPadding={12}
            >
              <motion.div
                className={styles.sources}
                aria-label="对应原文"
                initial={reduced ? false : { opacity: 0, y: -4, scale: 0.98 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                transition={{ type: "spring", stiffness: 520, damping: 36 }}
              >
                <strong>对应原文 · {items.length} 处</strong>
                {items.map((item) => {
                  const target = item.disabled ? undefined : item.target;
                  const place = placeOf(item);
                  const reason = item.unavailableReason || "来源已不可用";
                  const head = item.fileName || place || reason;
                  const sub = item.fileName ? place : "";
                  const detail = target
                    ? sub
                    : [sub, head !== reason ? reason : ""].filter(Boolean).join(" · ");
                  const snippet = target?.snippet.trim() ?? "";
                  const title = [item.fileName, place, target ? "" : reason]
                    .filter(Boolean)
                    .join(" · ");
                  return (
                    <button
                      type="button"
                      key={item.id}
                      disabled={!target}
                      title={title}
                      aria-label={[title, snippet.slice(0, 72)].filter(Boolean).join(" · ")}
                      onClick={() => {
                        setOpen(false);
                        if (target) onJump(target);
                      }}
                    >
                      <span>
                        {head}
                        {target && <ArrowUpRight size={14} aria-hidden />}
                      </span>
                      {detail && <small>{detail}</small>}
                      {snippet && <small>{snippet}</small>}
                    </button>
                  );
                })}
              </motion.div>
            </Popover.Content>
          </Popover.Portal>
        </Popover.Root>
      ) : (
        <button
          type="button"
          className={styles.badge}
          onClick={jump}
          title={mainDesc}
          aria-label={`跳转到原文 · ${mainDesc}`}
        >
          {place}
        </button>
      )}
    </span>
  );
}
