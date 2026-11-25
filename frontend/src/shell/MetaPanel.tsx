/** 信息栏面板：文件元信息、目录与文字块的切换、以及文件级操作菜单 */
import { useMemo, useRef, type PointerEvent as ReactPointerEvent } from "react";
import {
  AlignLeft,
  BookOpen,
  Ellipsis,
  HardDrive,
  Layers,
  ListTree,
  Pencil,
  Trash2,
} from "lucide-react";
import { pageMeta, type BlockOut, type BlockType, type BlocksPayload, type FileNode } from "@/api";
import { Badge } from "@/components/arc/badge/badge";
import { DropdownMenu } from "@/components/arc/dropdown-menu/dropdown-menu";
import { ScrollArea } from "@/components/arc/scroll-area/scroll-area";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import { formatSize } from "./model";
import { STATUS } from "./status";

/** 分类色取自共享 tone 家族，只有六种，十二种块类型按语义合并 */
type BlockTone = "sky" | "violet" | "teal" | "orchid" | "amber" | "rose";

/** 文字块类型 → 颜色。只做分类，不表意，十二种都要给到 */
const TYPE_TONE: Record<BlockType, BlockTone> = {
  title: "violet",
  text: "sky",
  formula: "rose",
  table: "teal",
  figure: "amber",
  caption: "orchid",
  reference: "teal",
  list: "sky",
  aside: "violet",
  footnote: "amber",
  header: "orchid",
  page_number: "rose",
};

/** 页签提示带上该页尺寸：每页尺寸可能不同，只能按页码去 pages 里查 */
function pageHint(doc: BlocksPayload, page: number): string {
  const meta = pageMeta(doc, page);
  if (!meta) return `第 ${page} 页`;
  const width = Math.round(meta.width);
  const height = Math.round(meta.height);
  return `第 ${page} 页 · ${width}×${height}pt`;
}

export interface MetaPanelProps {
  reading: FileNode | null;
  blocks: BlocksPayload | null;
  /** 当前显示目录还是文字块 */
  view: string;
  onViewChange: (value: string) => void;
  onRename: (file: FileNode) => void;
  onRemove: (file: FileNode) => void;
  /** 点目录条目跳到对应页，阅读器自己滚过去 */
  onJumpPage: (page: number) => void;
}

/** 信息栏本体，改名和删除都收在标题栏的菜单里，不再占正面的位置 */
export function MetaPanel({
  reading,
  blocks,
  view,
  onViewChange,
  onRename,
  onRemove,
  onJumpPage,
}: MetaPanelProps) {
  const nameRef = useRef<HTMLDivElement>(null);

  // reading_order 是合并后重算的顺序，source_order 只是解析器给的原始顺序，列表一律按前者排
  const ordered = useMemo<BlockOut[]>(
    () => (blocks ? [...blocks.blocks].sort((a, b) => a.reading_order - b.reading_order) : []),
    [blocks],
  );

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
          <div className="metaSwitch" role="group" aria-label="文献信息视图">
            <Tooltip content="目录">
              <button
                type="button"
                className="metaSwitchButton"
                aria-pressed={view === "outline"}
                aria-label="目录"
                onClick={() => onViewChange("outline")}
              >
                <ListTree size={15} strokeWidth={1.8} />
              </button>
            </Tooltip>
            <Tooltip content="文字块">
              <button
                type="button"
                className="metaSwitchButton"
                aria-pressed={view === "blocks"}
                aria-label="文字块"
                onClick={() => onViewChange("blocks")}
              >
                <AlignLeft size={15} strokeWidth={1.8} />
              </button>
            </Tooltip>
          </div>
        )}
        {reading && (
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
              {blocks && (
                <span className="metaFact" title="目录条目">
                  <ListTree
                    className="metaFactIcon"
                    size={13}
                    strokeWidth={1.7}
                    aria-hidden="true"
                  />
                  <span className="metaFactValue">{blocks.outline.length} 章</span>
                </span>
              )}
              {blocks && (
                <span className="metaFact" title="文字块">
                  <Layers className="metaFactIcon" size={13} strokeWidth={1.7} aria-hidden="true" />
                  <span className="metaFactValue">{blocks.blocks.length} 块</span>
                </span>
              )}
            </div>
          </div>

          <ScrollArea
            className="cardBody cardBodyTight metaList"
            label="文献信息分区内容"
            fade={20}
          >
            {view === "outline" ? (
              blocks && blocks.outline.length > 0 ? (
                <ol className="outlineList">
                  {blocks.outline.map((item, index) => (
                    <li key={`${item.page}-${index}`}>
                      <button
                        type="button"
                        className="outlineRow"
                        style={{ paddingLeft: 8 + (item.level - 1) * 12 }}
                        title={`跳到第 ${item.page} 页`}
                        onClick={() => onJumpPage(item.page)}
                      >
                        <span className="outlineTitle">{item.title}</span>
                        <span className="outlinePage">{item.page}</span>
                      </button>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="placeholderNote">这篇 PDF 没有自带目录。章节树等解析器接入后再补。</p>
              )
            ) : blocks ? (
              <div className="blockList">
                {ordered.slice(0, 200).map((item) => (
                  <div key={item.id} className="blockRow">
                    <div className="blockMeta">
                      <span className="blockPage" title={pageHint(blocks, item.page)}>
                        p{item.page}
                      </span>
                      {/* 类型用共享 tone 家族上色，扫一眼就能分出正文、标题、图表 */}
                      <span className="blockType" data-tone={TYPE_TONE[item.type]}>
                        {item.type}
                      </span>
                    </div>
                    <span className="blockText">{item.text || `(${item.type})`}</span>
                    {/* 章节路径从一级排到当前节，压成一行展示，层级信息留给 tooltip */}
                    {item.section_path.length > 0 && (
                      <span className="blockSection" title={item.section_path.join(" / ")}>
                        {item.section_path.join(" / ")}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <p className="placeholderNote">解析完成后这里列出文字块和坐标。</p>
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
