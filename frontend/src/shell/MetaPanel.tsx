/** 信息栏面板：文件元信息、目录、以及文件级操作菜单 */
import { useEffect, useRef, type PointerEvent as ReactPointerEvent } from "react";
import {
  BookOpen,
  Cpu,
  Ellipsis,
  HardDrive,
  Layers,
  ListTree,
  Pencil,
  Quote,
  Trash2,
} from "lucide-react";
import type { BlocksPayload, FileNode } from "@/api";
import { Badge } from "@/components/arc/badge/badge";
import { Button } from "@/components/arc/button/button";
import { DropdownMenu } from "@/components/arc/dropdown-menu/dropdown-menu";
import { ScrollArea } from "@/components/arc/scroll-area/scroll-area";
import { EVIDENCE, type EvidenceHit } from "./evidence";
import { formatSize } from "./model";
import type { OutlineEntry, OutlineRow } from "./outline";
import { engineInfo, STATUS } from "./status";

export interface MetaPanelProps {
  reading: FileNode | null;
  blocks: BlocksPayload | null;
  /** 目录树拍平后的行，带缩进层级 */
  rows: readonly OutlineRow[];
  /** 目录里当前所在章节的 key */
  activeKey: string | null;
  /** 样本证据核验通过时才有值，普通文件为 null，入口随之隐藏 */
  evidence: EvidenceHit | null;
  /** 「看原文」的高亮是否正显示着 */
  evidenceActive: boolean;
  /** 阅读器文档已挂上、滚动容器可用；未就绪时入口禁用并说明原因 */
  readerReady: boolean;
  onRename: (file: FileNode) => void;
  onRemove: (file: FileNode) => void;
  /** 点目录条目跳到该章节所在位置，书签条目没有坐标时退到页顶 */
  onJumpOutline: (entry: OutlineEntry) => void;
  /** 跳到证据行并画高亮 */
  onShowEvidence: () => void;
}

/** 信息栏本体，改名和删除都收在标题栏的菜单里，不再占正面的位置 */
export function MetaPanel({
  reading,
  blocks,
  rows,
  activeKey,
  evidence,
  evidenceActive,
  readerReady,
  onRename,
  onRemove,
  onJumpOutline,
  onShowEvidence,
}: MetaPanelProps) {
  const nameRef = useRef<HTMLDivElement>(null);
  const outlineRef = useRef<HTMLOListElement>(null);

  // 读到第 28 页时选中行可能落在列表视口外，看不见就不知道自己读到哪。
  // 用 nearest 而不是 center：只在真的看不见时挪最小的一段，别跟用户翻目录的动作抢
  useEffect(() => {
    if (!activeKey) return;
    const row = outlineRef.current?.querySelector('[data-active="true"]');
    row?.scrollIntoView({ block: "nearest" });
  }, [activeKey]);

  const engine = blocks ? engineInfo(blocks.engine) : null;

  /** 名字放不下时可以直接按住左右拖，触控板横向滑也行 */
  function panName(event: ReactPointerEvent<HTMLDivElement>) {
    const element = nameRef.current;
    if (!element || element.scrollWidth <= element.clientWidth) return;
    const startX = event.clientX;
    const startLeft = element.scrollLeft;
    element.setPointerCapture(event.pointerId);
    element.dataset.panning = "true";

    const move = (moveEvent: PointerEvent) => {
      element.scrollLeft = startLeft - (moveEvent.clientX - startX);
    };
    const stop = () => {
      element.removeEventListener("pointermove", move);
      element.removeEventListener("pointerup", stop);
      element.removeEventListener("pointercancel", stop);
      delete element.dataset.panning;
    };
    element.addEventListener("pointermove", move);
    element.addEventListener("pointerup", stop);
    element.addEventListener("pointercancel", stop);
  }

  return (
    <aside className="card" aria-label="文献信息">
      <header className="cardHead">
        <span className="cardTitle">文献信息</span>
        {reading && (
          <div className="headActions">
            <DropdownMenu
              appearance="icon"
              label="当前文献操作"
              icon={<Ellipsis size={15} strokeWidth={1.9} />}
              items={[
                { label: "改名", icon: <Pencil size={14} />, onSelect: () => onRename(reading) },
                {
                  label: "删除",
                  icon: <Trash2 size={14} />,
                  destructive: true,
                  separatorBefore: true,
                  onSelect: () => onRemove(reading),
                },
              ]}
            />
          </div>
        )}
      </header>

      {reading ? (
        <>
          <div className="metaHead">
            <div className="metaNameRow">
              <div className="metaName" ref={nameRef} title={reading.name} onPointerDown={panName}>
                {reading.name}
              </div>
              <Badge size="sm" tone={STATUS[reading.status].tone} dot>
                {STATUS[reading.status].label}
              </Badge>
            </div>
            <div className="metaFacts">
              <span className="metaFact" title="文件大小">
                <HardDrive
                  className="metaFactIcon"
                  size={13}
                  strokeWidth={1.7}
                  aria-hidden="true"
                />
                <span className="metaFactValue">{formatSize(reading.size_bytes)}</span>
              </span>
              {blocks && (
                <span className="metaFact" title="页数">
                  <BookOpen
                    className="metaFactIcon"
                    size={13}
                    strokeWidth={1.7}
                    aria-hidden="true"
                  />
                  <span className="metaFactValue">{blocks.page_count} 页</span>
                </span>
              )}
              {rows.length > 0 && (
                <span className="metaFact" title="目录条目">
                  <ListTree
                    className="metaFactIcon"
                    size={13}
                    strokeWidth={1.7}
                    aria-hidden="true"
                  />
                  <span className="metaFactValue">{rows.length} 章</span>
                </span>
              )}
              {blocks && (
                <span className="metaFact" title="文字块数">
                  <Layers className="metaFactIcon" size={13} strokeWidth={1.7} aria-hidden="true" />
                  <span className="metaFactValue">{blocks.blocks.length} 块</span>
                </span>
              )}
              {engine && (
                <span className="metaFact" title="解析器">
                  <Cpu className="metaFactIcon" size={13} strokeWidth={1.7} aria-hidden="true" />
                  <span className="metaFactValue">{engine.label}</span>
                </span>
              )}
            </div>
            {/* 混合产物两路各管一段，光写「混合」看不出谁做了什么，这句话得能读到而不是只在 tooltip 里 */}
            {engine && <p className="metaNote">{engine.hint}</p>}
          </div>

          {/* 证据入口只服务这一篇样本：文件名与行文字都对上、阅读器也能跳了才出现 */}
          {evidence && readerReady && (
            <div className="evidenceEntry" data-active={evidenceActive ? "true" : undefined}>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="evidenceTrigger"
                aria-label={`看原文：第 ${evidence.page} 页的证据行`}
                onClick={onShowEvidence}
              >
                <Quote
                  className="evidenceTriggerIcon"
                  size={13}
                  strokeWidth={1.75}
                  aria-hidden="true"
                />
                看原文
                <span className="evidenceEntryPage">第 {evidence.page} 页</span>
              </Button>
              <p className="evidenceQuote">“{EVIDENCE.quote}”</p>
            </div>
          )}

          <ScrollArea
            className="cardBody cardBodyTight metaList"
            label="文献信息分区内容"
            fade={20}
          >
            {rows.length > 0 ? (
              <ol className="outlineList" ref={outlineRef}>
                {rows.map(({ entry, depth }) => (
                  <li key={entry.key}>
                    <button
                      type="button"
                      className="outlineRow"
                      data-active={entry.key === activeKey}
                      aria-current={entry.key === activeKey ? "true" : undefined}
                      style={{ paddingLeft: 8 + depth * 12 }}
                      title={`跳到第 ${entry.page} 页`}
                      onClick={() => onJumpOutline(entry)}
                    >
                      <span className="outlineTitle">{entry.title}</span>
                      <span className="outlinePage">{entry.page}</span>
                    </button>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="placeholderNote">
                {blocks
                  ? "这篇 PDF 没有书签，解析产物里也没找到标题块。"
                  : "解析完成后这里列出目录。"}
              </p>
            )}
          </ScrollArea>
        </>
      ) : (
        <div className="cardBody cardBodyCentered">
          <p className="placeholderNote">选一篇论文后，这里显示它的大小、页数与目录。</p>
        </div>
      )}
    </aside>
  );
}
