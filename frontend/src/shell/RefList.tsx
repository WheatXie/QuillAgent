/** 回答下方的引用条目：同文件同页共用一个页码，组内各块单独可点；指尖先有回应，连续改点时上一条立即让位 */
import { useContext, useEffect, useRef, useState } from "react";
import { motion, useReducedMotion, useTransform } from "motion/react";
import type { ChatRef } from "@/components/arc/ai-chat/ai-chat";
import { liveRef, type RefChip, type RefTarget } from "./refs";
import { JumpToSource } from "./sourceContext";
import { useTactilePress } from "./useTactilePress";
import styles from "./RefList.module.css";

export interface RefListProps {
  chips: ChatRef[];
  /** 点条目回到原文；外层负责拉最新快照、核对文件与块 */
  onSelect: (target: RefTarget) => void;
}

interface ChipGroup {
  key: string;
  label: string;
  chips: RefChip[];
}

const PRESS_SPRING = { type: "spring", stiffness: 640, damping: 34, mass: 0.7 } as const;
const RELEASE_SPRING = { type: "spring", stiffness: 480, damping: 28, mass: 0.75 } as const;
const CHIP_PRESS_OPTIONS = {
  minHoldMs: 65,
  pressSpring: PRESS_SPRING,
  releaseSpring: RELEASE_SPRING,
} as const;
/** 与阅读器页内高亮保持同步的余韵时长（ms），改点下一条时立刻让位 */
const RECENT_TTL_MS = 2600;

/** 相邻的同组条目并成一段；refChips 已按文件与页排好序 */
function groupOf(chips: ChatRef[]): ChipGroup[] {
  const groups: ChipGroup[] = [];
  for (const raw of chips) {
    const chip = raw as RefChip;
    const key = chip.group ?? chip.id;
    const last = groups[groups.length - 1];
    if (last && last.key === key) last.chips.push(chip);
    else groups.push({ key, label: chip.groupLabel ?? chip.label, chips: [chip] });
  }
  return groups;
}

function SingleRefChip({
  chip,
  recent,
  reduced,
  onPick,
}: {
  chip: RefChip;
  recent: boolean;
  reduced: boolean;
  onPick: (chip: RefChip) => void;
}) {
  const {
    pressed,
    progress: pressP,
    begin,
    end,
  } = useTactilePress({
    reduced,
    disabled: Boolean(chip.disabled || !chip.target),
    ...CHIP_PRESS_OPTIONS,
  });
  const scale = useTransform(() => 1 - pressP.get() * 0.045);

  if (chip.disabled || !chip.target) {
    return (
      <span className={styles.chipDisabled} data-disabled="true" title={chip.hint}>
        <span className={styles.tickDisabled} aria-hidden="true" />
        <span className={styles.chipLabel}>{chip.label}</span>
      </span>
    );
  }

  return (
    <motion.button
      type="button"
      className={styles.chip}
      data-recent={recent || undefined}
      data-pressed={pressed || undefined}
      style={{ scale }}
      aria-label={chip.location ?? chip.label}
      title={chip.hint}
      onPointerDown={(event) => {
        if (event.button === 0) begin();
      }}
      onPointerUp={() => end(false)}
      onPointerLeave={() => end(true)}
      onPointerCancel={() => end(true)}
      onBlur={() => end(true)}
      onKeyDown={(event) => {
        if (event.key === " " || event.key === "Enter") begin();
      }}
      onKeyUp={() => end(false)}
      onClick={() => onPick(chip)}
    >
      <span className={styles.tick} aria-hidden="true" />
      <span className={styles.chipLabel}>{chip.label}</span>
    </motion.button>
  );
}

function GroupIndexButton({
  chip,
  index,
  groupLabel,
  isLast,
  recent,
  reduced,
  onPick,
}: {
  chip: RefChip;
  index: number;
  groupLabel: string;
  isLast: boolean;
  recent: boolean;
  reduced: boolean;
  onPick: (chip: RefChip) => void;
}) {
  const disabled = Boolean(chip.disabled || !chip.target);
  const {
    pressed,
    progress: pressP,
    begin,
    end,
  } = useTactilePress({
    reduced,
    disabled,
    ...CHIP_PRESS_OPTIONS,
  });
  const scale = useTransform(() => 1 - pressP.get() * 0.06);

  return (
    <motion.button
      type="button"
      className={styles.indexBtn}
      data-recent={recent || undefined}
      data-last={isLast || undefined}
      data-pressed={pressed || undefined}
      style={disabled ? undefined : { scale }}
      aria-label={`${chip.location ?? groupLabel}，组内第 ${index + 1} 处`}
      title={chip.hint}
      disabled={disabled}
      onPointerDown={(event) => {
        if (!disabled && event.button === 0) begin();
      }}
      onPointerUp={() => end(false)}
      onPointerLeave={() => end(true)}
      onPointerCancel={() => end(true)}
      onBlur={() => end(true)}
      onKeyDown={(event) => {
        if (!disabled && (event.key === " " || event.key === "Enter")) begin();
      }}
      onKeyUp={() => end(false)}
      onClick={() => {
        if (!disabled) onPick(chip);
      }}
    >
      {index + 1}
    </motion.button>
  );
}

/** 单块：整枚就是一个带书签刻度的引用按钮；组内多块：页码一次，连排序号各自可点 */
export function RefList({ chips, onSelect }: RefListProps) {
  const reduced = useReducedMotion() ?? false;
  const [recentId, setRecentId] = useState<string | null>(null);
  const timerRef = useRef<number | null>(null);
  const scope = useContext(JumpToSource);
  const groups = groupOf(scope ? chips.map((chip) => liveRef(chip, scope.files)) : chips);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    };
  }, []);

  function handlePick(chip: RefChip) {
    if (!chip.target || chip.disabled) return;
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    setRecentId(chip.id);
    timerRef.current = window.setTimeout(() => {
      setRecentId((current) => (current === chip.id ? null : current));
      timerRef.current = null;
    }, RECENT_TTL_MS);
    onSelect(chip.target);
  }

  return (
    <div className={styles.list} aria-label="引用来源">
      {groups.map(({ key, label, chips: items }) => {
        if (items.length === 1) {
          const chip = items[0];
          return (
            <SingleRefChip
              key={key}
              chip={chip}
              recent={recentId === chip.id}
              reduced={reduced}
              onPick={handlePick}
            />
          );
        }
        const groupActive = items.some((item) => item.id === recentId);
        return (
          <span
            key={key}
            className={styles.group}
            data-active={groupActive || undefined}
            role="group"
            aria-label={label}
          >
            <span className={styles.groupLead}>
              <span className={styles.tick} aria-hidden="true" />
              <span className={styles.groupLabel}>{label}</span>
            </span>
            <span className={styles.groupIndices}>
              {items.map((chip, index) => (
                <GroupIndexButton
                  key={chip.id}
                  chip={chip}
                  index={index}
                  groupLabel={label}
                  isLast={index === items.length - 1}
                  recent={recentId === chip.id}
                  reduced={reduced}
                  onPick={handlePick}
                />
              ))}
            </span>
          </span>
        );
      })}
    </div>
  );
}
