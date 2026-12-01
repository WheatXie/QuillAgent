/** 回答下方的引用条目：同文件同页共用一个页码，组内各块单独可点 */
import { Button } from "@/components/arc/button/button";
import type { ChatRef } from "@/components/arc/ai-chat/ai-chat";
import type { RefChip, RefTarget } from "./refs";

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

/** 单块：整枚就是一个按钮；组内多块：页码一次，序号各自可点 */
export function RefList({ chips, onSelect }: RefListProps) {
  const groups = groupOf(chips);
  return (
    <div className="refList" aria-label="引用来源">
      {groups.map(({ key, label, chips: items }) => {
        if (items.length === 1) {
          const chip = items[0];
          if (chip.disabled || !chip.target) {
            return (
              <span key={key} className="refChip" data-disabled="true">
                {chip.label}
              </span>
            );
          }
          return (
            <Button
              key={key}
              type="button"
              variant="secondary"
              size="sm"
              className="refChip"
              aria-label={chip.label}
              title={chip.hint}
              onClick={() => onSelect(chip.target as RefTarget)}
            >
              {chip.label}
            </Button>
          );
        }
        return (
          <span key={key} className="refGroup" role="group" aria-label={label}>
            <span className="refGroupLabel">{label}</span>
            {items.map((chip, index) => (
              <Button
                key={chip.id}
                type="button"
                variant="ghost"
                size="sm"
                className="refIndex"
                aria-label={`${label}，第 ${index + 1} 块`}
                title={chip.hint}
                disabled={chip.disabled || !chip.target}
                onClick={() => chip.target && onSelect(chip.target)}
              >
                {index + 1}
              </Button>
            ))}
          </span>
        );
      })}
    </div>
  );
}
